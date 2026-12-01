"""
collector.py
値動きの予測を後で検証するための「材料」を、取得した時刻つきで記録する。

記録するもの (公開情報だけ。APIキー不要・料金なし・注文は一切しない):
  market     価格・資金調達率・未決済建玉 (Bitget)        5分ごと
  news       ニュースとトレーダーの発信の見出し            15分ごと (新しい記事だけ)
  calendar   米国の経済指標の予定・予想・前回              1時間ごと (内容が変わった分だけ)
  sentiment  恐怖と強欲の指数                              1時間ごと (変わった分だけ)
  macro      金利・物価・雇用・株・為替など (FRED)         6時間ごと (変わった分だけ)

保存先: data/materials/<種類>-<年月>.csv (追記のみ)
observed_at はこのプログラムが取得できた時刻 (UTC)。
過去検証では、この時刻より前にその情報を使ってはいけない。
取得に失敗した分は、推測で埋めずに空ける。

実行方法: py collector.py          (停止: Ctrl+C)
         py collector.py --once   (1回だけ記録して終了)
"""
import csv
import json
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import single_instance
from analysis import market_info as mi
from analysis.economic_calendar import fetch_ff_calendar

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data" / "materials"
LOG_DIR = BASE_DIR / "logs"
LOCK_PORT = 47213

SYMBOLS = mi.FUNDING_SYMBOLS

FIELDS = {
    "market": ["observed_at", "symbol", "exchange_ts", "last", "mark", "index",
               "funding_rate", "open_interest", "volume_24h_usdt"],
    "news": ["observed_at", "source", "category", "published_at", "title", "url"],
    "calendar": ["observed_at", "event_datetime", "name", "impact", "forecast", "previous"],
    "sentiment": ["observed_at", "data_ts", "value", "label"],
    "macro": ["observed_at", "series_id", "data_date", "value"],
}

logger = logging.getLogger("collector")


def now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ==================== 保存 ====================
def append_rows(kind: str, rows: list[dict]) -> int:
    """月ごとのファイルに追記する。既存の行は書き換えない。"""
    if not rows:
        return 0
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    stamp = now_utc()
    path = DATA_DIR / f"{kind}-{stamp[:7]}.csv"
    is_new = not path.exists() or path.stat().st_size == 0
    with open(path, "a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS[kind])
        if is_new:
            writer.writeheader()
        writer.writerows({"observed_at": stamp, **row} for row in rows)
    return len(rows)


def last_values(kind: str, keys: list[str], values: list[str]) -> dict[tuple, tuple]:
    """保存済みの行から、キーごとの最後の値を読む (再起動しても重複させないため)。"""
    result: dict[tuple, tuple] = {}
    for path in sorted(DATA_DIR.glob(f"{kind}-*.csv")):
        with open(path, newline="", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                result[tuple(row[k] for k in keys)] = tuple(row[v] for v in values)
    return result


def append_changes(kind: str, rows: list[dict], keys: list[str], values: list[str]) -> int:
    """前に記録した内容から変わった行だけを追記する。"""
    seen = last_values(kind, keys, values)
    changed = []
    for row in rows:
        key = tuple(str(row[k]) for k in keys)
        value = tuple(str(row[v]) for v in values)
        if seen.get(key) != value:
            changed.append(row)
            seen[key] = value
    return append_rows(kind, changed)


def _gather(items: list, load, label) -> tuple[list, int]:
    """1件が失敗しても残りは取る。全部失敗した場合はエラーにする。"""
    rows, failed = [], 0
    for item in items:
        try:
            rows.extend(load(item))
        except Exception as e:
            failed += 1
            logger.warning("取得失敗 %s: %s", label(item), e)
    if items and failed == len(items):
        raise RuntimeError("すべて取得に失敗しました")
    return rows, failed


def _excel_safe(text: str) -> str:
    """表計算ソフトが数式として実行しないようにする"""
    return f"'{text}" if text.startswith(("=", "+", "-", "@")) else text


# ==================== 各材料 ====================
def _load_ticker(symbol: str) -> list[dict]:
    payload = json.loads(mi._get(
        "https://api.bitget.com/api/v2/mix/market/ticker",
        {"symbol": f"{symbol}USDT", "productType": "USDT-FUTURES"},
    ))
    if payload.get("code") != "00000" or not payload.get("data"):
        raise ValueError(f"Bitget: {payload.get('code')} {payload.get('msg', '')}")
    d = payload["data"][0]
    return [{
        "symbol": symbol,
        "exchange_ts": d.get("ts", ""),
        "last": d["lastPr"],
        "mark": d.get("markPrice", ""),
        "index": d.get("indexPrice", ""),
        "funding_rate": d.get("fundingRate", ""),
        "open_interest": d.get("holdingAmount", ""),
        "volume_24h_usdt": d.get("usdtVolume", ""),
    }]


def collect_market() -> tuple[int, int]:
    rows, failed = _gather(SYMBOLS, _load_ticker, str)
    return append_rows("market", rows), failed


def _news_sources() -> list[tuple]:
    """(情報源の名前, 分類, 記事を返す関数)"""
    sources = [
        (feed["name"], feed["cat"], lambda url=feed["url"]: mi.parse_feed(mi._get(url), 60))
        for feed in mi.NEWS_FEEDS
        if feed["cat"] != "ai"  # 相場の材料ではない
    ]
    sources.append(("Arthur Hayes", "trader", mi._load_hayes))
    sources.append(("マネックス 暗号資産チャート分析", "trader",
                    lambda: mi.parse_monex(mi._get(mi.MONEX_URL))))
    return sources


def _load_articles(source: tuple) -> list[dict]:
    name, category, load = source
    rows = []
    for item in load():
        ts = item.get("ts")
        published = (datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                     if ts else item.get("time", ""))
        rows.append({
            "source": name, "category": category, "published_at": published,
            "title": _excel_safe(item["title"]), "url": item["url"],
        })
    return rows


def collect_news() -> tuple[int, int]:
    rows, failed = _gather(_news_sources(), _load_articles, lambda s: s[0])
    seen = set(last_values("news", ["url"], []))
    fresh = []
    for row in rows:
        if (row["url"],) not in seen:
            seen.add((row["url"],))
            fresh.append(row)
    return append_rows("news", fresh), failed


def collect_calendar() -> tuple[int, int]:
    events = fetch_ff_calendar()
    if not events:
        raise RuntimeError("経済指標を取得できません")
    rows = [{
        "event_datetime": e.get("datetime") or e.get("date", ""),
        "name": e["name"], "impact": e["impact"],
        "forecast": e["forecast"], "previous": e["previous"],
    } for e in events]
    return append_changes("calendar", rows, ["event_datetime", "name"],
                          ["impact", "forecast", "previous"]), 0


def collect_sentiment() -> tuple[int, int]:
    now = json.loads(mi._get("https://api.alternative.me/fng/?limit=1"))["data"][0]
    row = {"data_ts": now["timestamp"], "value": now["value"],
           "label": now.get("value_classification", "")}
    return append_changes("sentiment", [row], ["data_ts"], ["value"]), 0


def _load_macro(series: dict) -> list[dict]:
    start = datetime.fromtimestamp(time.time() - 150 * 86_400, timezone.utc).strftime("%Y-%m-%d")
    body = mi._get("https://fred.stlouisfed.org/graph/fredgraph.csv",
                   {"id": series["id"], "cosd": start})
    day, value = mi.parse_fred(body, series["id"])[-1]
    return [{"series_id": series["id"], "data_date": day, "value": value}]


def collect_macro() -> tuple[int, int]:
    series = [s for group in mi.FRED_GROUPS for s in group["series"]]
    rows, failed = _gather(series, _load_macro, lambda s: s["id"])
    return append_changes("macro", rows, ["series_id", "data_date"], ["value"]), failed


# (名前, 間隔(秒), 処理)
JOBS = [
    ("market", 5 * 60, collect_market),
    ("news", 15 * 60, collect_news),
    ("calendar", 60 * 60, collect_calendar),
    ("sentiment", 60 * 60, collect_sentiment),
    ("macro", 6 * 60 * 60, collect_macro),
]
LABELS = {"market": "価格", "news": "ニュース", "calendar": "経済指標",
          "sentiment": "心理指数", "macro": "金利・株など"}
RETRY_SECONDS = 5 * 60  # 全部失敗したときに、次に試すまでの時間


def run_due(due: dict[str, float], now: float) -> None:
    """時間が来た処理を実行する。1つの失敗で他は止めない。"""
    summary = []
    for name, interval, job in JOBS:
        if now < due.get(name, 0):
            continue
        try:
            added, failed = job()
            due[name] = now + interval
            note = f" (取得失敗{failed}件)" if failed else ""
            summary.append(f"{LABELS[name]}+{added}{note}")
        except Exception as e:
            due[name] = now + min(interval, RETRY_SECONDS)
            summary.append(f"{LABELS[name]}=失敗")
            logger.warning("%s の記録に失敗: %s", LABELS[name], e)
    if summary:
        logger.info("記録: %s", " / ".join(summary))


def main(argv: list[str]) -> int:
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            stream.reconfigure(encoding="utf-8", errors="replace")
    LOG_DIR.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[
            logging.FileHandler(LOG_DIR / "collector.log", encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )
    logging.getLogger("analysis").setLevel(logging.WARNING)

    lock = single_instance.acquire(LOCK_PORT)
    if lock is None:
        logger.error("すでに起動しています。この画面は閉じてください。")
        return 1

    logger.info("材料の記録を開始します。保存先: %s  (停止: Ctrl+C)", DATA_DIR)
    due: dict[str, float] = {}
    try:
        while True:
            run_due(due, time.time())
            if "--once" in argv:
                return 0
            time.sleep(30)
    except KeyboardInterrupt:
        logger.info("記録を停止しました。")
        return 0
    finally:
        lock.close()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

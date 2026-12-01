"""
相場情報ハブ
暗号資産の値動きに関係する公開情報を集める (APIキー不要・料金なし)。

- 取得先はこのファイルに書いた固定URLだけ (利用者の入力でURLは変わらない)
- 外部の内容は信用しない: サイズ上限・タイムアウト・DTD拒否・http(s)リンクのみ
- 取得に失敗したら推測で埋めず、失敗または前回値 (時刻つき) として返す
"""
import html
import json
import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, NamedTuple
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

from . import translator
from .economic_calendar import fetch_ff_calendar

logger = logging.getLogger("analysis")

JST = timezone(timedelta(hours=9))
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; crypto-bot-info/1.0)"}
TIMEOUT = 8
MAX_BYTES = 3_000_000
FAIL_TTL = 120  # 失敗した直後は再取得しない (秒)


# ==================== 取得とキャッシュ ====================
def _get(url: str, params: dict | None = None, max_bytes: int = MAX_BYTES) -> bytes:
    deadline = time.monotonic() + TIMEOUT * 2
    with requests.get(url, params=params, headers=HEADERS,
                      timeout=TIMEOUT, stream=True) as resp:
        resp.raise_for_status()
        body = bytearray()
        for chunk in resp.iter_content(65536):
            body += chunk
            if len(body) > max_bytes:
                raise ValueError("応答が大きすぎます")
            if time.monotonic() > deadline:
                raise TimeoutError("取得に時間がかかりすぎています")
    return bytes(body)


class Result(NamedTuple):
    data: Any           # 取得できていなければ None
    fetched: str        # 取得した時刻 (日本時間)
    stale: bool = False  # True なら今回は失敗し、前回の値を表示


_cache: dict[str, tuple[float, Result]] = {}
_locks: dict[str, threading.Lock] = {}


def _now_label() -> str:
    return datetime.now(JST).strftime("%m/%d %H:%M")


def cached(key: str, ttl: int, loader: Callable[[], Any]) -> Result:
    with _locks.setdefault(key, threading.Lock()):
        entry = _cache.get(key)
        if entry and time.time() < entry[0]:
            return entry[1]
        try:
            result, wait = Result(loader(), _now_label()), ttl
        except Exception as e:
            logger.warning("情報取得に失敗 (%s): %s", key, e)
            previous = entry[1] if entry else None
            if previous and previous.data is not None:
                result = Result(previous.data, previous.fetched, True)
            else:
                result = Result(None, _now_label())
            wait = FAIL_TTL
        _cache[key] = (time.time() + wait, result)
        return result


def _parallel(func: Callable, items: list) -> list:
    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(func, items))


# ==================== RSS ====================
class _NoDTD(ET.TreeBuilder):
    def doctype(self, name, pubid, system):
        raise ValueError("DTDを含むXMLは読み込みません")


def _safe_url(url: str) -> str:
    url = (url or "").strip()
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    return url if parts.scheme in ("http", "https") and parts.netloc else ""


def _plain(text: str, limit: int) -> str:
    """HTMLタグを除いた短い文章にする"""
    text = re.sub(r"<[^>]*>", " ", html.unescape(text or ""))
    text = " ".join(html.unescape(text).split())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _parse_date(text: str) -> datetime | None:
    text = (text or "").strip()
    if not text:
        return None
    for parse in (parsedate_to_datetime,
                  lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))):
        try:
            value = parse(text)
        except (ValueError, TypeError, IndexError):
            continue
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return None


def parse_feed(body: bytes, limit: int) -> list[dict]:
    """RSS 2.0 / RSS 1.0 / Atom を読み、新しい順に返す"""
    parser = ET.XMLParser(target=_NoDTD())
    parser.feed(body.lstrip(b"\xef\xbb\xbf \t\r\n"))
    root = parser.close()

    items = []
    for node in root.iter():
        if node.tag.rsplit("}", 1)[-1] not in ("item", "entry"):
            continue
        fields: dict[str, str] = {}
        for child in node:
            name = child.tag.rsplit("}", 1)[-1]
            if name == "link" and child.get("href"):
                if child.get("rel", "alternate") == "alternate":
                    fields.setdefault("link", child.get("href"))
            else:
                fields.setdefault(name, "".join(child.itertext()))
        title = _plain(fields.get("title", ""), 200)
        link = _safe_url(fields.get("link", ""))
        if not title or not link:
            continue
        when = _parse_date(fields.get("pubDate") or fields.get("published")
                           or fields.get("updated") or fields.get("date", ""))
        items.append({
            "title": title,
            "url": link,
            "summary": _plain(fields.get("description") or fields.get("summary", ""), 110),
            "ts": when.timestamp() if when else 0,
            "time": when.astimezone(JST).strftime("%m/%d %H:%M") if when else "",
        })
    if not items:
        raise ValueError("記事が見つかりません")
    items.sort(key=lambda x: x["ts"], reverse=True)
    return items[:limit]


# ==================== ニュース ====================
NEWS_FEEDS = [
    {"key": "coinpost", "name": "CoinPost", "cat": "crypto", "en": False,
     "url": "https://coinpost.jp/?feed=rss2"},
    {"key": "cointelegraph", "name": "Cointelegraph", "cat": "crypto", "en": True,
     "url": "https://cointelegraph.com/rss"},
    {"key": "boj", "name": "日本銀行", "cat": "policy", "en": False,
     "url": "https://www.boj.or.jp/rss/whatsnew.xml"},
    {"key": "frb", "name": "FRB (米連邦準備制度)", "cat": "policy", "en": True,
     "url": "https://www.federalreserve.gov/feeds/press_all.xml"},
    {"key": "aljazeera", "name": "Al Jazeera", "cat": "world", "en": True,
     "url": "https://www.aljazeera.com/xml/rss/all.xml"},
    # インプレスは無断転載を認めていないため、見出しとリンクだけを使い、記録もしない
    {"key": "aiwatch", "name": "AI Watch", "cat": "ai", "en": False, "headlines_only": True,
     "url": "https://ai.watch.impress.co.jp/data/rss/1.0/aiw/feed.rdf"},
]
NEWS_PER_SOURCE = 12
CATEGORY_NAMES = {"crypto": "暗号資産", "policy": "金融政策", "world": "世界情勢", "ai": "AI"}


# AI・半導体の話題。見出しの言葉で判定し、上から順に最初に合ったものにする
_AI_WORD = r"(?:(?<![A-Za-z])AI(?![A-Za-z])|人工知能|OpenAI|Anthropic)"
_MONEY_WORD = (r"(?:投資|出資|資金調達|決算|時価総額|バブル|規制|輸出|"
               r"(?i:invest|funding|earnings|valuation|bubble|regulat|export))")
AI_TOPICS = [
    ("エヌビディア", r"エヌビディア|ジェンスン|(?i:nvidia|jensen huang)"),
    ("半導体", r"半導体|ファウンドリ|ラピダス|キオクシア|東京エレクトロン|ブロードコム|マイクロン|インテル|"
              r"(?<![A-Za-z])(?:TSMC|ASML|AMD|Intel|GPU|HBM|Broadcom|Micron)s?(?![A-Za-z])|"
              r"(?i:semiconductor|chipmak|chip[ -](?:maker|stock|export)|\bai chips?\b)"),
    ("データセンター", r"データ ?センター|AIインフラ|(?i:data[ -]?cent(?:er|re))"),
    ("AIへの投資と規制", rf"{_AI_WORD}.*{_MONEY_WORD}|{_MONEY_WORD}.*{_AI_WORD}"),
]


def ai_topic(title: str) -> str | None:
    return next((name for name, pattern in AI_TOPICS if re.search(pattern, title)), None)


def _load_feed(feed: dict) -> Result:
    return cached(f"news:{feed['key']}", 300,
                  lambda: parse_feed(_get(feed["url"]), 60))


def _group_by_day(items: list[dict]) -> list[dict]:
    """新しい順の記事を、日本時間の日付ごとにまとめる"""
    today = datetime.now(JST).date()
    days: list[dict] = []
    for item in items:
        if item["ts"]:
            when = datetime.fromtimestamp(item["ts"], JST)
            day = when.date()
            label = f"{day.month}/{day.day} ({'月火水木金土日'[day.weekday()]})"
            if day == today:
                label = f"今日 {label}"
            elif day == today - timedelta(days=1):
                label = f"昨日 {label}"
            item["clock"] = when.strftime("%H:%M")
        else:
            label, item["clock"] = "日時不明", ""
        if not days or days[-1]["label"] != label:
            days.append({"label": label, "items": []})
        days[-1]["items"].append(item)
    return days


def get_news(translate: bool = False) -> dict:
    items, failed, stale = [], [], []
    for feed, result in zip(NEWS_FEEDS, _parallel(_load_feed, NEWS_FEEDS)):
        if result.data is None:
            failed.append(feed["name"])
            continue
        if result.stale:
            stale.append(f"{feed['name']} ({result.fetched}時点)")
        rows = [r for r in result.data if "/sports/" not in r["url"]]
        # AI・半導体の記事は、件数の上限より古くても残す
        rows = rows[:NEWS_PER_SOURCE] + [r for r in rows[NEWS_PER_SOURCE:] if ai_topic(r["title"])]
        items += [{**r, "source": feed["name"], "cat": feed["cat"], "en": feed["en"],
                   "cat_name": CATEGORY_NAMES[feed["cat"]], "topic": ai_topic(r["title"]),
                   **({"summary": ""} if feed.get("headlines_only") else {})}
                  for r in rows]
    items.sort(key=lambda x: x["ts"], reverse=True)
    translation = translator.apply(items, translate)
    return {"days": _group_by_day(items), "translation": translation,
            "failed": failed, "stale": stale, "fetched": _now_label()}


# ==================== 市況: FRED (公式統計) ====================
# kind: pct=利回り等 (差をポイントで表示) / price=指数・価格 (変化率) / yoy=前年同月比に変換
FRED_GROUPS = [
    {"title": "米国の金利", "hint": "一般に、金利の上昇は暗号資産などのリスク資産の逆風とされます。", "series": [
        {"id": "DFEDTARU", "name": "政策金利 (誘導目標の上限)", "kind": "pct"},
        {"id": "DGS2", "name": "2年国債利回り", "kind": "pct"},
        {"id": "DGS10", "name": "10年国債利回り", "kind": "pct"},
        {"id": "T10Y2Y", "name": "10年と2年の利回り差", "kind": "pct"},
    ]},
    {"title": "米国の経済", "hint": "物価と雇用は、中央銀行の利上げ・利下げの判断材料になります。", "series": [
        {"id": "CPIAUCSL", "name": "消費者物価 (前年同月比)", "kind": "yoy"},
        {"id": "UNRATE", "name": "失業率", "kind": "pct", "monthly": True},
    ]},
    {"title": "為替", "hint": "一般に、ドル高の局面は暗号資産の重しになりやすいとされます。", "series": [
        {"id": "DEXJPUS", "name": "ドル円", "kind": "price"},
        {"id": "DTWEXBGS", "name": "ドル指数 (広義)", "kind": "price"},
    ]},
    {"title": "株・原油", "hint": "株安やVIXの急上昇は、リスクを避ける動きの目安になります。", "series": [
        {"id": "SP500", "name": "S&P500", "kind": "price"},
        {"id": "NASDAQCOM", "name": "ナスダック総合", "kind": "price"},
        {"id": "NASDAQSOX", "name": "SOX (半導体株指数)", "kind": "price"},
        {"id": "NIKKEI225", "name": "日経平均", "kind": "price"},
        {"id": "VIXCLS", "name": "VIX (恐怖指数)", "kind": "price"},
        {"id": "DCOILWTICO", "name": "WTI原油 (ドル)", "kind": "price"},
    ]},
]


def parse_fred(body: bytes, series_id: str) -> list[tuple[str, float]]:
    lines = body.decode("utf-8-sig").strip().splitlines()
    if not lines or lines[0].split(",")[-1].strip() != series_id:
        raise ValueError("想定外の形式です")
    rows = []
    for line in lines[1:]:
        day, _, value = line.partition(",")
        try:
            datetime.strptime(day, "%Y-%m-%d")
            rows.append((day, float(value)))
        except ValueError:
            continue  # 欠損値 "." など
    if not rows:
        raise ValueError("データがありません")
    return rows


def summarize_series(rows: list[tuple[str, float]], series: dict) -> dict:
    kind = series["kind"]
    if kind == "yoy":
        values = dict(rows)
        yoy = []
        for day, value in rows:
            base = values.get(f"{int(day[:4]) - 1}{day[4:]}")
            if base:
                yoy.append((day, (value / base - 1) * 100))
        if not yoy:
            raise ValueError("前年の値がありません")
        rows = yoy

    day, value = rows[-1]
    prev = rows[-2][1] if len(rows) > 1 else None
    if kind == "price":
        text = f"{value:,.2f}"
        diff = (value / prev - 1) * 100 if prev else None
        change = f"{diff:+.2f}%" if diff is not None else ""
    else:
        text = f"{value:.2f}%"
        diff = value - prev if prev is not None else None
        change = f"{diff:+.2f}pt" if diff is not None else ""
    monthly = kind == "yoy" or series.get("monthly")
    as_of = f"{int(day[:4])}年{int(day[5:7])}月分" if monthly else f"{int(day[5:7])}/{int(day[8:])}"
    direction = "flat" if diff is None or abs(diff) < 0.005 else ("up" if diff > 0 else "down")
    return {"value": text, "change": change, "direction": direction, "as_of": as_of,
            # 以下は音声ニュース用の数値 (priceのdiffは%、それ以外はポイント)
            "number": value, "diff": diff, "date": day,
            "unit": "price" if kind == "price" else "percent"}


def _load_series(series: dict) -> dict:
    def load():
        days = 800 if series["kind"] == "yoy" or series.get("monthly") else 45
        start = (datetime.now(JST) - timedelta(days=days)).strftime("%Y-%m-%d")
        body = _get("https://fred.stlouisfed.org/graph/fredgraph.csv",
                    {"id": series["id"], "cosd": start})
        return summarize_series(parse_fred(body, series["id"]), series)

    result = cached(f"fred:{series['id']}", 3600, load)
    return {"id": series["id"], "name": series["name"],
            "data": result.data, "stale": result.stale}


# ==================== 市況: 暗号資産 ====================
FNG_LABELS = {
    "Extreme Fear": "極度の恐怖", "Fear": "恐怖", "Neutral": "中立",
    "Greed": "強欲", "Extreme Greed": "極度の強欲",
}
FUNDING_SYMBOLS = ["BTC", "ETH", "DOGE", "XRP"]


def _load_fear_greed() -> dict:
    rows = json.loads(_get("https://api.alternative.me/fng/?limit=2"))["data"]
    now = rows[0]
    label = str(now.get("value_classification", ""))
    return {
        "value": int(now["value"]),
        "label": FNG_LABELS.get(label, label),
        "previous": int(rows[1]["value"]) if len(rows) > 1 else None,
    }


def _load_funding(symbol: str) -> dict:
    def load():
        payload = json.loads(_get(
            "https://api.bitget.com/api/v2/mix/market/current-fund-rate",
            {"symbol": f"{symbol}USDT", "productType": "usdt-futures"},
        ))
        if payload.get("code") != "00000":
            raise ValueError(f"Bitget: {payload.get('code')}")
        data = payload["data"]
        row = data[0] if isinstance(data, list) else data
        rate = float(row["fundingRate"]) * 100
        return {"rate": f"{rate:+.4f}%",
                "direction": "up" if rate > 0 else "down" if rate < 0 else "flat"}

    result = cached(f"funding:{symbol}", 300, load)
    return {"symbol": symbol, "data": result.data, "stale": result.stale}


def get_market() -> dict:
    flat = [s for g in FRED_GROUPS for s in g["series"]]
    with ThreadPoolExecutor(max_workers=3) as pool:
        fred_job = pool.submit(_parallel, _load_series, flat)
        funding_job = pool.submit(_parallel, _load_funding, FUNDING_SYMBOLS)
        fng_job = pool.submit(cached, "fng", 600, _load_fear_greed)
        by_id = {r["id"]: r for r in fred_job.result()}
        funding, fng = funding_job.result(), fng_job.result()
    return {
        "groups": [{**g, "rows": [by_id[s["id"]] for s in g["series"]]} for g in FRED_GROUPS],
        "funding": funding,
        "fng": fng,
        "fetched": _now_label(),
    }


# ==================== 経済指標 ====================
def _load_calendar() -> list[dict]:
    events = fetch_ff_calendar()
    if not events:
        raise ValueError("経済指標を取得できません")
    return events


def get_calendar() -> dict:
    """今週の米国指標を、日本時間の日付ごとにまとめる"""
    result = cached("calendar", 600, _load_calendar)
    now = datetime.now(JST)
    days: dict[str, dict] = {}
    today_names = []
    for event in result.data or []:
        when = _parse_date(event["datetime"]) if event.get("datetime") else None
        if when:
            local = when.astimezone(JST)
            key = local.strftime("%Y-%m-%d")
            label = f"{local.month}/{local.day} ({'月火水木金土日'[local.weekday()]})"
            row = {**event, "time": local.strftime("%H:%M"), "past": local < now,
                   "sort": local.timestamp()}
        else:
            key, label = "9999", "日時未確認 (提供元の表記)"
            row = {**event, "time": event.get("date", ""), "past": False, "sort": 0}
        today = key == now.strftime("%Y-%m-%d")
        if today and row.get("impact") == "high":
            today_names.append(row["name"])
        days.setdefault(key, {"label": label, "today": today, "events": []})["events"].append(row)
    for day in days.values():
        day["events"].sort(key=lambda x: x["sort"])
    return {
        "days": [days[k] for k in sorted(days)],
        "today_names": today_names,
        "available": result.data is not None,
        "stale": result.stale,
        "fetched": result.fetched,
    }


# ==================== トレーダー ====================
# 紹介文は事実の説明だけにする。相場の目線は書き込まない (本人の発信か利用者のメモで確認する)。
TRADERS = [
    {"key": "hayes", "name": "Arthur Hayes", "tag": "マクロ・ドル流動性",
     "about": "暗号資産取引所BitMEXの共同創業者。金融政策やお金の流れから相場を論じる長文を公開しています (英語)。",
     "links": [("Substack", "https://cryptohayes.substack.com"),
               ("X", "https://x.com/CryptoHayes")]},
    {"key": "hiropi", "name": "加藤宏幸 (ひろぴー)", "tag": "FX・BTCのテクニカル",
     "about": "FXと暗号資産のチャート分析を日本語で発信しています。",
     "links": [("マネックスの連載", "https://media.monex.co.jp/category/crypto-chartanalysis?page=1"),
               ("X", "https://x.com/hiropi_fx")]},
    {"key": "brandt", "name": "Peter Brandt", "tag": "古典的チャートパターン",
     "about": "1970年代から商品先物などを取引してきたトレーダー。チャートの形から判断するのが特徴です (英語)。",
     "links": [("X", "https://x.com/PeterLBrandt")],
     "keywords": ["peter brandt", "ピーター・ブラント", "ピーターブラント"]},
    {"key": "cowen", "name": "Benjamin Cowen", "tag": "データ・サイクル分析",
     "about": "Into The Cryptoverseの創設者。過去のデータや市場サイクルをもとに解説しています (英語)。",
     "links": [("YouTube", "https://www.youtube.com/channel/UCRvqjQPSeaWn-uEx-w0XOIg"),
               ("X", "https://x.com/intocryptoverse")],
     "keywords": ["benjamin cowen", "ベンジャミン・コーウェン", "ベンジャミン・コーエン"],
     "video": "https://www.youtube.com/embed/videoseries?list=UURvqjQPSeaWn-uEx-w0XOIg"},
]

MONEX_URL = "https://media.monex.co.jp/category/crypto-chartanalysis?page=1"


def _load_hayes() -> list[dict]:
    return parse_feed(_get("https://cryptohayes.substack.com/feed", max_bytes=8_000_000), 5)


def parse_monex(body: bytes, limit: int = 5) -> list[dict]:
    soup = BeautifulSoup(body, "html.parser")
    items, seen = [], set()
    for a in soup.find_all("a", href=True):
        url = _safe_url(urljoin(MONEX_URL, a["href"]))
        parts = urlsplit(url)
        if parts.netloc != "media.monex.co.jp" or not parts.path.startswith("/articles/-/"):
            continue
        heading = a.find(["h2", "h3", "h4"])
        text = " ".join((heading or a).get_text(" ", strip=True).split())
        if "【暗号資産】" not in text or url in seen:
            continue
        title = text[text.index("【暗号資産】"):]
        title = re.split(r"\s*20\d\d[/年.]\d{1,2}[/月.]\d{1,2}", title)[0]
        found = re.search(r"20\d\d/\d{1,2}/\d{1,2}", a.get_text(" ", strip=True))
        seen.add(url)
        items.append({"title": _plain(title, 120), "url": url, "summary": "",
                      "time": found.group(0) if found else ""})
        if len(items) >= limit:
            break
    if not items:
        raise ValueError("連載の記事が見つかりません")
    return items


def get_traders(translate: bool = False) -> dict:
    with ThreadPoolExecutor(max_workers=3) as pool:
        hayes_job = pool.submit(cached, "trader:hayes", 3600, _load_hayes)
        monex_job = pool.submit(cached, "trader:hiropi", 10800,
                                lambda: parse_monex(_get(MONEX_URL)))
        news_job = pool.submit(_parallel, _load_feed, NEWS_FEEDS)
        feeds = {"hayes": hayes_job.result(), "hiropi": monex_job.result()}
        news_results = news_job.result()

    pool_items = [
        {**row, "source": feed["name"], "en": feed["en"]}
        for feed, result in zip(NEWS_FEEDS, news_results)
        if feed["cat"] != "ai"
        for row in (result.data or [])
    ]
    news_ok = any(r.data is not None for r in news_results)

    traders = []
    for trader in TRADERS:
        card = {**trader, "posts": [], "status": "none", "fetched": ""}
        if trader["key"] in feeds:
            result = feeds[trader["key"]]
            english = trader["key"] == "hayes"
            card["posts"] = [{**post, "en": english} for post in (result.data or [])[:3]]
            card["status"] = "failed" if result.data is None else "stale" if result.stale else "ok"
            card["fetched"] = result.fetched
            card["posts_title"] = ("最新の投稿" if trader["key"] == "hayes"
                                   else "マネックス「暗号資産チャート分析」の最新記事")
        elif trader.get("keywords"):
            matches = [
                row for row in pool_items
                if any(k in f"{row['title']} {row['summary']}".lower() for k in trader["keywords"])
            ]
            matches.sort(key=lambda x: x["ts"], reverse=True)
            card["posts"] = matches[:3]
            card["status"] = "ok" if news_ok else "failed"
            card["posts_title"] = "この人が登場するニュース"
        traders.append(card)
    translation = translator.apply([p for t in traders for p in t["posts"]], translate)
    return {"traders": traders, "translation": translation}

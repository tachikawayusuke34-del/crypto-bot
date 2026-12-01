"""
音声ニュースの原稿を作る (定型文・AI不使用・料金なし)。

予想は作らず、値動きの原因も断定しない。「お金の流れと背景」(flows.py) では、
一般的な仕組みと関連しそうな見出しを、原因とは区別して伝える。
取得できなかった項目は、取得できなかったと読み上げる。
"""
import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from . import flows
from . import market_info as mi
from . import translator

logger = logging.getLogger("analysis")

COINS = [("BTC", "ビットコイン"), ("ETH", "イーサリアム"),
         ("DOGE", "ドージコイン"), ("XRP", "リップル")]
NEWS_LIMITS = [("crypto", "暗号資産", 5), ("policy", "金融政策", 3), ("world", "世界情勢", 3)]
TRADER_NAMES = {"hayes": "アーサー・ヘイズ", "hiropi": "加藤宏幸",
                "brandt": "ピーター・ブラント", "cowen": "ベンジャミン・コーウェン"}
MARKET_SPEECH = {
    "DFEDTARU": "アメリカの政策金利の上限", "DGS2": "アメリカの2年国債利回り",
    "DGS10": "アメリカの10年国債利回り", "DEXJPUS": "ドル円", "SP500": "S&P500",
    "NASDAQCOM": "ナスダック総合指数", "NIKKEI225": "日経平均",
    "VIXCLS": "恐怖指数と呼ばれるVIX", "DCOILWTICO": "WTI原油",
}
# 指標名の日本語 (長いものから順に置き換える)
INDICATORS = [
    ("ADP Non-Farm Employment Change", "ADP雇用者数"),
    ("Non-Farm Employment Change", "非農業部門の雇用者数"),
    ("Core PCE Price Index", "コアPCE物価指数"), ("PCE Price Index", "PCE物価指数"),
    ("Core CPI", "コア消費者物価指数"), ("CPI", "消費者物価指数"),
    ("Core PPI", "コア生産者物価指数"), ("PPI", "生産者物価指数"),
    ("Core Retail Sales", "コア小売売上高"), ("Retail Sales", "小売売上高"),
    ("ISM Manufacturing PMI", "ISM製造業景況指数"), ("ISM Services PMI", "ISMサービス業景況指数"),
    ("Flash Manufacturing PMI", "製造業PMIの速報値"), ("Flash Services PMI", "サービス業PMIの速報値"),
    ("Unemployment Claims", "新規失業保険申請件数"), ("Unemployment Rate", "失業率"),
    ("Average Hourly Earnings", "平均時給"), ("JOLTS Job Openings", "求人件数"),
    ("CB Consumer Confidence", "消費者信頼感指数"), ("FOMC Meeting Minutes", "FOMCの議事録"),
    ("FOMC Press Conference", "FOMCの記者会見"), ("FOMC Statement", "FOMCの声明"),
    ("Federal Funds Rate", "政策金利の発表"), ("Durable Goods Orders", "耐久財受注"),
    ("Advance GDP", "GDP速報値"), ("Prelim GDP", "GDP改定値"), ("Final GDP", "GDP確定値"),
    ("Building Permits", "住宅着工許可件数"), ("Housing Starts", "住宅着工件数"),
    ("Industrial Production", "鉱工業生産"), ("Trade Balance", "貿易収支"),
    ("m/m", "の前月比"), ("y/y", "の前年比"), ("q/q", "の前期比"),
]


# ==================== 読み上げ用の整形 ====================
def _clean(text: str) -> str:
    text = re.sub(r"https?://\S+", "", text or "")
    text = re.sub(r"[【】｜|\[\]<>≪≫《》■◆▼▶]", "、", text)
    text = re.sub(r"\s*、[、\s]*", "、", text)
    return " ".join(text.split()).strip("、。 ")


def _split(line: str, limit: int = 100) -> list[str]:
    """iPhoneで途中で切れにくいように、長い文は区切りで分ける"""
    parts = []
    while len(line) > limit:
        cut = max(line.rfind(mark, 20, limit) for mark in "。、 ")
        cut = cut + 1 if cut > 0 else limit
        parts.append(line[:cut].strip())
        line = line[cut:]
    parts.append(line.strip())
    return [p for p in parts if p]


def _date(day: str) -> str:
    return f"{int(day[5:7])}月{int(day[8:10])}日"


def _price(value: float) -> str:
    if value >= 1000:
        return f"{value:,.0f}"
    return f"{value:.2f}" if value >= 1 else f"{value:.4f}"


def _percent_move(change: float) -> str:
    if abs(change) < 0.5:
        sign = "プラス" if change > 0 else "マイナス" if change < 0 else ""
        return f"ほぼ横ばいで、{sign}{abs(change):.1f}パーセントです"
    word = "大きく" if abs(change) >= 5 else ""
    return f"{abs(change):.1f}パーセントの{word}{'上昇' if change > 0 else '下落'}です"


def _amount(text: str) -> str:
    """指標の 215K などを読みやすくする"""
    found = re.fullmatch(r"(-?[\d.]+)([KMBT])", text or "")
    if not found:
        return text
    number, unit = float(found.group(1)), found.group(2)
    if unit == "K":
        return f"{number / 10:g}万" if abs(number) >= 10 else f"{number * 1000:,.0f}"
    if unit == "M":
        return f"{number * 100:g}万"
    if unit == "B":
        return f"{number * 10:g}億"
    return f"{number:g}兆"


def _indicator(name: str) -> str:
    speaker = re.fullmatch(r"(?:Fed Chair|FOMC Member) (\w+) Speaks", name)
    if speaker:
        return "FRB関係者の発言"
    for english, japanese in INDICATORS:
        name = re.sub(rf"(?<![A-Za-z]){re.escape(english)}(?![A-Za-z])", japanese, name)
    return name.replace(" の", "の")


# ==================== 暗号資産 ====================
def _load_ticker(symbol: str) -> dict:
    def load():
        payload = json.loads(mi._get(
            "https://api.bitget.com/api/v2/mix/market/ticker",
            {"symbol": f"{symbol}USDT", "productType": "usdt-futures"},
        ))
        if payload.get("code") != "00000":
            raise ValueError(f"Bitget: {payload.get('code')}")
        row = payload["data"][0]
        return {"price": float(row["lastPr"]), "change": float(row["change24h"]) * 100}

    return mi.cached(f"ticker:{symbol}", 60, load)


def crypto_lines(market: dict) -> list[str]:
    lines, moves, missing = [], [], []
    for symbol, name in COINS:
        result = _load_ticker(symbol)
        if result.data is None:
            missing.append(name)
            continue
        price, change = result.data["price"], result.data["change"]
        old = f"これは{result.fetched}に取得した値です。" if result.stale else ""
        moves.append(change)
        lines.append(f"{name}は{_price(price)}ドル。24時間で{_percent_move(change)}。{old}")
    if moves:
        up = sum(1 for m in moves if m >= 0.5)
        down = sum(1 for m in moves if m <= -0.5)
        lines.insert(0, f"主な{len(moves)}銘柄のうち、上昇が{up}、下落が{down}、"
                        f"横ばいが{len(moves) - up - down}です。")
    if missing:
        lines.append(f"{'、'.join(missing)}の価格は取得できませんでした。")

    fng = market.get("fng")
    if fng and fng.data:
        previous = fng.data.get("previous")
        before = f"前の日は{previous}でした。" if previous is not None else ""
        lines.append(f"市場の過熱感を示す恐怖と強欲の指数は{fng.data['value']}で、"
                     f"{fng.data['label']}です。{before}")
    btc = next((f for f in market.get("funding", []) if f["symbol"] == "BTC"), None)
    if btc and btc["data"]:
        who = {"up": "買い方が支払う側です", "down": "売り方が支払う側です", "flat": "ゼロです"}
        rate = btc["data"]["rate"].replace("+", "プラス").replace("-", "マイナス").replace("%", "パーセント")
        lines.append(f"ビットコインの資金調達率は{rate}。{who[btc['data']['direction']]}。")
    return lines


# ==================== 株・為替・金利 ====================
def market_lines(market: dict) -> list[str]:
    rows = {r["id"]: r for g in market.get("groups", []) for r in g["rows"]}
    lines = ["ここからは公表されている直近の値です。今の値ではありません。"]
    missing = []
    for key in ("SP500", "NASDAQCOM", "NIKKEI225", "VIXCLS", "DEXJPUS",
                "DGS10", "DGS2", "DFEDTARU", "DCOILWTICO"):
        row, name = rows.get(key), MARKET_SPEECH[key]
        if not row or not row["data"]:
            missing.append(name)
            continue
        data = row["data"]
        diff = data["diff"]
        if data["unit"] == "percent":
            value = f"{data['number']:.2f}パーセント"
            if diff is None:
                move = ""
            elif abs(diff) < 0.005:
                move = "前回から変わっていません。"
            else:
                move = f"前回から{abs(diff):.2f}ポイント{'上がり' if diff > 0 else '下がり'}ました。"
        else:
            unit = {"DEXJPUS": "円", "DCOILWTICO": "ドル"}.get(key, "")
            number = data["number"]
            value = (f"{number:,.0f}" if number >= 1000 else f"{number:.2f}") + unit
            move = "" if diff is None else f"前回より{_percent_move(diff)}。"
            if key == "DEXJPUS" and diff is not None and abs(diff) >= 0.005:
                move += "円安の方向です。" if diff > 0 else "円高の方向です。"
        lines.append(f"{name}は、{_date(data['date'])}時点で{value}。{move}")
    if missing:
        lines.append(f"{'、'.join(missing)}は取得できませんでした。")
    return lines


# ==================== 経済指標 ====================
def calendar_lines(calendar: dict, now: datetime) -> list[str]:
    if not calendar.get("available"):
        return ["経済指標の予定は取得できませんでした。"]
    events = [e for day in calendar["days"] for e in day["events"] if e.get("sort")]
    lines = []
    for offset, word in ((0, "今日"), (1, "明日")):
        target = (now + timedelta(days=offset)).date()
        rows = [e for e in events if datetime.fromtimestamp(e["sort"], mi.JST).date() == target]
        important = [e for e in rows if e.get("impact") == "high"][:6]
        if not important:
            lines.append(f"{word}は、アメリカの重要な指標の予定は見当たりません。")
            continue
        lines.append(f"{word}のアメリカの重要な指標です。時刻は日本時間です。")
        for e in important:
            when = datetime.fromtimestamp(e["sort"], mi.JST)
            clock = f"{when.hour}時" + (f"{when.minute}分" if when.minute else "")
            text = f"{clock}、{_indicator(e['name'])}。"
            if e.get("actual"):
                text += f"結果は{_amount(e['actual'])}。"
            if e.get("forecast"):
                text += f"予想は{_amount(e['forecast'])}。"
            if e.get("previous"):
                text += f"前回は{_amount(e['previous'])}。"
            if offset == 0 and e.get("past") and not e.get("actual"):
                text += "発表時刻は過ぎています。"
            lines.append(text)
    return lines


# ==================== ニュース ====================
def news_lines(news: dict, now: datetime, read: set[str] = frozenset()) -> list[str]:
    items = [i for day in news["days"] for i in day["items"]]
    since = (now - timedelta(hours=24)).timestamp()
    lines, skipped = [], 0
    for category, label, limit in NEWS_LIMITS:
        titles, per_source = [], {}
        for item in items:
            if item["cat"] != category or item["ts"] < since or len(titles) >= limit:
                continue
            if item.get("url") in read:
                continue  # 「お金の流れと背景」で読んだ記事は繰り返さない
            if re.search(r"(^|[【\[(（])\s*PR\b", item["title"]):
                continue  # 広告記事は読まない
            title = item.get("ja_title") if item["en"] else item["title"]
            if not title:
                skipped += 1
                continue
            if per_source.get(item["source"], 0) >= 3:
                continue
            per_source[item["source"]] = per_source.get(item["source"], 0) + 1
            titles.append(f"{_clean(title)}。")
        if titles:
            lines.append(f"{label}のニュースです。")
            lines += titles
        else:
            lines.append(f"{label}の新しいニュースは、読み上げられるものがありません。")
    if skipped:
        reason = ("翻訳が未設定のため" if news["translation"] == "off" else "翻訳できなかったため")
        lines.append(f"英語の記事の一部は、{reason}省いています。")
    if news.get("failed"):
        lines.append(f"{len(news['failed'])}つの情報源は取得できませんでした。")
    return lines


# ==================== トレーダー ====================
def trader_lines(traders: dict, now: datetime) -> list[str]:
    since = now - timedelta(days=7)
    lines = []
    for card in traders["traders"]:
        if not card["posts"]:
            continue
        post = card["posts"][0]
        if post.get("ts"):
            when = datetime.fromtimestamp(post["ts"], mi.JST)
        else:
            try:
                when = datetime.strptime(post.get("time", ""), "%Y/%m/%d").replace(tzinfo=mi.JST)
            except ValueError:
                continue
        title = post.get("ja_title") if post.get("en") else post["title"]
        if when < since or not title:
            continue
        name = TRADER_NAMES[card["key"]]
        kind = ("さんが登場するニュースです" if card.get("keywords") else "さんの新しい記事です")
        lines.append(f"{name}{kind}。{when.month}月{when.day}日、{_clean(title)}。")
    return lines or ["トレーダーの新しい記事は、読み上げられるものがありません。"]


# ==================== 全体 ====================
def build() -> dict:
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {
            "market": pool.submit(mi.get_market),
            "calendar": pool.submit(mi.get_calendar),
            "news": pool.submit(mi.get_news, True),
            "traders": pool.submit(mi.get_traders, True),
        }
    data = {}
    for key, job in jobs.items():
        try:
            data[key] = job.result()
        except Exception:
            logger.exception("音声ニュースの材料を取得できません: %s", key)
            data[key] = None

    now = datetime.now(mi.JST)
    clock = f"{now.hour}時{now.minute}分"
    sections = [{"title": "はじめに", "lines": [
        f"{now.month}月{now.day}日、{'月火水木金土日'[now.weekday()]}曜日。{clock}時点の経済ニュースです。"]}]
    read: set[str] = set()
    try:
        bitcoin = _load_ticker("BTC").data
        lines, read = flows.flow_lines(data["market"], data["news"], bitcoin, now, _clean)
    except Exception:
        logger.exception("音声ニュースの原稿を作れません: お金の流れ")
        lines = ["お金の流れと背景は、取得できませんでした。"]
    sections.append({"title": "お金の流れと背景", "lines": lines})
    parts = [
        ("暗号資産の値動き", "market", lambda d: crypto_lines(d)),
        ("株・為替・金利", "market", market_lines),
        ("経済指標の予定", "calendar", lambda d: calendar_lines(d, now)),
        ("主なニュース", "news", lambda d: news_lines(d, now, read)),
        ("トレーダーの発信", "traders", lambda d: trader_lines(d, now)),
    ]
    for title, key, make in parts:
        try:
            if data[key] is None and title != "暗号資産の値動き":
                raise ValueError("材料がありません")
            lines = make(data[key] or {})
        except Exception:
            logger.exception("音声ニュースの原稿を作れません: %s", title)
            lines = [f"{title}は、取得できませんでした。"]
        sections.append({"title": title, "lines": lines})
    sections.append({"title": "おわりに", "lines": [
        "以上です。投資の判断はご自身で行ってください。今日も安全運転で。"]})

    for section in sections:
        section["lines"] = [p for line in section["lines"] for p in _split(line)]
    characters = sum(len(line) for s in sections for line in s["lines"])
    return {
        "generated": f"{now.month}/{now.day} {now:%H:%M}",
        "minutes": max(1, round(characters / 330)),  # 等速で読んだ場合の目安
        "translation": (data["news"] or {}).get("translation", "failed"),
        "sections": sections,
    }

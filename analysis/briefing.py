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
# (分類, 名前, 件数, 話題の切り出し)
NEWS_LIMITS = [
    ("crypto", "暗号資産", 5, "まず、暗号資産の分野からです。"),
    ("policy", "金融政策", 3, "続いて、金融政策の話題です。"),
    ("world", "世界情勢", 3, "ここで、世界の情勢に目を向けます。"),
]
# 見出しのつなぎ方。2件目から順に使う ({s}=情報源, {t}=見出し)
PHRASES = [
    "続いて、{t}、というニュースです。",
    "また、{s}は、{t}、と伝えています。",
    "さらに、{t}。",
    "こんな話題もあります。{t}。",
    "{t}。",
]
AI_PER_TOPIC = 3
AI_HOURS = 48  # 週末は記事が少ないので、2日分から選ぶ
AI_OTHER = "そのほかのAI"
AI_OPENINGS = {
    "エヌビディア": "まず、エヌビディアに関する話題です。",
    "半導体": "半導体の話題です。",
    "データセンター": "データセンターの話題です。",
    "AIへの投資と規制": "AIへの投資や規制の話題です。",
    AI_OTHER: "このほかの、AIの話題です。",
}
TRADER_NAMES = {"hayes": "アーサー・ヘイズ", "hiropi": "加藤宏幸",
                "brandt": "ピーター・ブラント", "cowen": "ベンジャミン・コーウェン"}
MARKET_SPEECH = {
    "DFEDTARU": "アメリカの政策金利の上限", "DGS2": "アメリカの2年国債利回り",
    "DGS10": "アメリカの10年国債利回り", "DEXJPUS": "ドル円", "SP500": "S&P500",
    "NASDAQCOM": "ナスダック総合指数", "NIKKEI225": "日経平均",
    "VIXCLS": "恐怖指数と呼ばれるVIX", "DCOILWTICO": "WTI原油",
    "NASDAQSOX": "半導体株の指数、SOX",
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
def _latin(word: str) -> str:
    """英単語の一部には当てはめない"""
    return rf"(?<![A-Za-z]){word}(?![A-Za-z])"


# 読み間違えやすい表記 (上から順に置き換える)
READINGS = [
    (r"S&P ?500", "エスアンドピー500"), (r"[%％]", "パーセント"), (r"[&＆]", "アンド"),
    (_latin("VIX"), "ビックス"), (_latin("SOX"), "ソックス"),
    (_latin("BTC"), "ビットコイン"), (_latin("ETH"), "イーサリアム"),
    (r"(?i:nvidia)", "エヌビディア"), ("Cointelegraph", "コインテレグラフ"),
    ("CoinPost", "コインポスト"), ("Al Jazeera", "アルジャジーラ"),
]
DOLLARS = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)(?:\s?(thousand|million|billion|trillion|bn|[KMBT])(?![A-Za-z]))?")
DOLLAR_UNITS = {"thousand": 1e3, "K": 1e3, "million": 1e6, "M": 1e6,
                "billion": 1e9, "bn": 1e9, "B": 1e9, "trillion": 1e12, "T": 1e12}


def _dollars(found: re.Match) -> str:
    """$1.2B のような表記を「12億ドル」にする"""
    number, unit = found.groups()
    if not unit:
        return f"{number}ドル"
    value = float(number.replace(",", "")) * DOLLAR_UNITS[unit]
    for size, name in ((1e12, "兆"), (1e8, "億"), (1e4, "万")):
        if value >= size:
            return f"{round(value / size, 4):g}{name}ドル"
    return f"{value:g}ドル"


def speakable(text: str) -> str:
    text = DOLLARS.sub(_dollars, text)
    for pattern, reading in READINGS:
        text = re.sub(pattern, reading, text)
    return text


def _clean(text: str) -> str:
    text = re.sub(r"https?://\S+", "", text or "")
    text = re.sub(r"…+|‥+|\.{3,}|[―—─]{2,}", "、", text)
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


def _pack(lines: list[str], limit: int = 100) -> list[str]:
    """文をまとめて読み上げの単位にする。単位の切れ目は間が空くので、少なくする。

    iPhoneで途中で切れないように、1つの単位は limit 文字までにする。
    """
    text = "".join(line if line.endswith("。") else f"{line}。" for line in lines if line)
    chunks: list[str] = []
    for sentence in re.findall(r"[^。]*。", text):
        if chunks and len(chunks[-1]) + len(sentence) <= limit:
            chunks[-1] += sentence
        else:
            chunks += _split(sentence, limit)
    return chunks


def _greeting(hour: int) -> str:
    if 4 <= hour < 11:
        return "おはようございます。"
    return "こんにちは。" if 11 <= hour < 18 else "こんばんは。"


def _date(day: str) -> str:
    return f"{int(day[5:7])}月{int(day[8:10])}日"


def _price(value: float) -> str:
    if value >= 10000:  # 大きな値段は、100ドル単位で伝える
        man, rest = divmod(int(round(value, -2)), 10000)
        return f"およそ{man}万{rest or ''}"
    if value >= 1000:
        return f"{value:,.0f}"
    return f"{value:.2f}" if value >= 1 else f"{value:.4f}"


def _direction(change: float) -> int:
    """上昇=1 / 下落=-1 / ほぼ横ばい=0"""
    return 0 if abs(change) < 0.5 else (1 if change > 0 else -1)


def _moved(change: float) -> str:
    if not _direction(change):
        sign = "プラス" if change > 0 else "マイナス" if change < 0 else ""
        return f"{sign}{abs(change):.1f}パーセントと、ほぼ横ばいです"
    word = "大きく" if abs(change) >= 5 else ""
    return f"{abs(change):.1f}パーセント{word}{'上昇' if change > 0 else '下落'}しています"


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
    coins, missing = [], []
    for symbol, name in COINS:
        result = _load_ticker(symbol)
        if result.data is None:
            missing.append(name)
        else:
            coins.append((name, result))
    lines = []
    if coins:
        moves = [_direction(r.data["change"]) for _, r in coins]
        parts = [f"{word}が{moves.count(d)}つ"
                 for d, word in ((1, "上昇"), (-1, "下落"), (0, "横ばい")) if d in moves]
        lines.append(f"主な{len(coins)}銘柄を24時間前と比べると、{'、'.join(parts)}となっています。")
    previous, contrasted = None, False
    for name, result in coins:
        price, change = result.data["price"], result.data["change"]
        direction = _direction(change)
        if previous is None:
            lead = f"{name}は"
        elif direction == previous:
            lead = f"{name}も同様に、"
        else:
            lead = f"{'そして' if contrasted else '一方、'}{name}は"
            contrasted = True
        old = f"これは{result.fetched}に取得した値です。" if result.stale else ""
        lines.append(f"{lead}{_price(price)}ドルで、{_moved(change)}。{old}")
        previous = direction
    if missing:
        lines.append(f"なお、{'、'.join(missing)}の価格は取得できませんでした。")

    fng = market.get("fng")
    if fng and fng.data:
        value, previous = fng.data["value"], fng.data.get("previous")
        text = (f"市場の心理に目を向けますと、恐怖と強欲の指数は{value}で、"
                f"{fng.data['label']}の水準です。")
        if previous is not None:
            if value == previous:
                text += "前の日から変わっていません。"
            else:
                text += f"前の日の{previous}から{'上がりました' if value > previous else '下がりました'}。"
        lines.append(text)
    btc = next((f for f in market.get("funding", []) if f["symbol"] == "BTC"), None)
    if btc and btc["data"]:
        who = {"up": "で、買い方が支払う状態です", "down": "で、売り方が支払う状態です", "flat": "で、支払いはありません"}
        number = float(btc["data"]["rate"].rstrip("%"))
        sign = "プラス" if number > 0 else "マイナス" if number < 0 else ""
        rate = f"{sign}{f'{abs(number):.4f}'.rstrip('0').rstrip('.')}パーセント"
        lines.append(f"また、ビットコインの資金調達率は{rate}{who[btc['data']['direction']]}。")
    return lines


# ==================== 株・為替・金利 ====================
MARKET_GROUPS = [
    ("まず株式市場です。", ("SP500", "NASDAQCOM", "NIKKEI225", "VIXCLS")),
    ("続いて為替です。", ("DEXJPUS",)),
    ("金利はこのようになっています。", ("DGS10", "DGS2", "DFEDTARU")),
    ("最後に原油です。", ("DCOILWTICO",)),
]


def _yen(number: float) -> str:
    yen, sen = divmod(round(number * 100), 100)
    return f"1ドル{yen}円" + (f"{sen}銭" if sen else "")


def _market_sentence(key: str, data: dict) -> str:
    name, diff = MARKET_SPEECH[key], data["diff"]
    if data["unit"] == "percent":
        value = f"{data['number']:.2f}パーセント"
        if diff is None:
            return f"{name}は{value}です。"
        if abs(diff) < 0.005:
            return f"{name}は{value}で、前回から変わっていません。"
        return f"{name}は{value}で、前回から{abs(diff):.2f}ポイント{'上がりました' if diff > 0 else '下がりました'}。"
    number = data["number"]
    if key == "DEXJPUS":
        value = f"円相場は{_yen(number)}"
        if diff is None:
            return f"{value}です。"
        if abs(diff) < 0.05:
            return f"{value}で、前回とほぼ同じ水準です。"
        return f"{value}。前回より{abs(diff):.1f}パーセントの{'円安' if diff > 0 else '円高'}です。"
    value = f"{number:,.0f}" if number >= 1000 else f"{number:.2f}"
    if key == "DCOILWTICO":
        value = f"1バレル{value}ドル"
    if diff is None:
        return f"{name}は{value}です。"
    if abs(diff) < 0.05:
        return f"{name}は{value}で、ほぼ横ばいです。"
    word = "大きく" if abs(diff) >= 5 else ""
    return f"{name}は、{abs(diff):.1f}パーセント{word}{'上昇' if diff > 0 else '下落'}して、{value}でした。"


def market_lines(market: dict) -> list[str]:
    rows = {r["id"]: r for g in market.get("groups", []) for r in g["rows"]}
    lines = ["公表されている直近の値を、前回との比較でお伝えします。今の値ではありません。"]
    missing, said = [], None
    for lead, keys in MARKET_GROUPS:
        for key in keys:
            row = rows.get(key)
            if not row or not row["data"]:
                missing.append(MARKET_SPEECH[key])
                continue
            data = row["data"]
            # 日付は変わったときだけ伝える
            when = "" if data["date"] == said else f"{_date(data['date'])}時点で、"
            said = data["date"]
            lines.append(f"{lead}{when}{_market_sentence(key, data)}")
            lead = ""
    if missing:
        lines.append(f"なお、{'、'.join(missing)}は取得できませんでした。")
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
        lines.append(f"{word}は、アメリカで重要な指標が予定されています。時刻は日本時間です。")
        for number, e in enumerate(important):
            when = datetime.fromtimestamp(e["sort"], mi.JST)
            clock = f"{when.hour}時" + (f"{when.minute}分" if when.minute else "")
            lead = "続いて" if number else "まず"
            text = f"{lead}{clock}には、{_indicator(e['name'])}。"
            if e.get("actual"):
                text += f"結果は{_amount(e['actual'])}でした。"
            numbers = [f"{label}は{_amount(e[key])}"
                       for key, label in (("forecast", "予想"), ("previous", "前回")) if e.get(key)]
            if numbers:
                text += f"{'、'.join(numbers)}です。"
            if offset == 0 and e.get("past") and not e.get("actual"):
                text += "発表時刻は過ぎています。"
            lines.append(text)
    return lines


# ==================== ニュース ====================
def _is_ad(title: str) -> bool:
    return bool(re.search(r"(^|[【\[［(（])\s*PR\b", title))


def _ai_sources() -> list[str]:
    return [f["name"] for f in mi.NEWS_FEEDS if f["cat"] == "ai"]


def _narrate(items: list[dict]) -> list[str]:
    """見出しを、番組で読むようにつなぐ。見出しの言葉は変えない"""
    lines = []
    for number, item in enumerate(items):
        # 英語の記事は日本語訳、日本語の記事は元の見出しを読む
        title = _clean(item.get("ja_title") or item["title"])
        source = item["source"]
        if number == 0:
            lines.append(f"{source}の見出しです。{title}。")
        elif title.endswith(("?", "？", "!", "！")):
            lines.append(f"続いて、{title}")
        else:
            lines.append(PHRASES[(number - 1) % len(PHRASES)].format(s=source, t=title))
    return lines


def news_lines(news: dict, now: datetime, read: set[str] = frozenset()) -> list[str]:
    items = [i for day in news["days"] for i in day["items"]]
    since = (now - timedelta(hours=24)).timestamp()
    lines, empty, skipped = [], [], 0
    for category, label, limit, opening in NEWS_LIMITS:
        chosen, per_source = [], {}
        for item in items:
            if item["cat"] != category or item["ts"] < since or len(chosen) >= limit:
                continue
            if item.get("url") in read:
                continue  # 「お金の流れと背景」で読んだ記事は繰り返さない
            if _is_ad(item["title"]):
                continue  # 広告記事は読まない
            if item["en"] and not item.get("ja_title"):
                skipped += 1
                continue
            if per_source.get(item["source"], 0) >= 3:
                continue
            per_source[item["source"]] = per_source.get(item["source"], 0) + 1
            chosen.append(item)
        if chosen:
            lines.append(opening)
            lines += _narrate(chosen)
        else:
            empty.append(label)
    if empty:
        lines.append(f"なお、{'、'.join(empty)}には、読み上げられる新しいニュースがありません。")
    if skipped:
        reason = ("翻訳が未設定のため" if news["translation"] == "off" else "翻訳できなかったため")
        lines.append(f"英語の記事の一部は、{reason}省いています。")
    failed = [name for name in news.get("failed", []) if name not in _ai_sources()]
    if failed:
        lines.append(f"このほか、{len(failed)}つの情報源は取得できませんでした。")
    return lines


# ==================== AIのニュース ====================
def _ai_pick(news: dict, now: datetime) -> tuple[dict[str, list], int]:
    """(話題ごとの記事, 翻訳がなくて省いた数)。AI以外の分類からも、関係する見出しを集める"""
    since = (now - timedelta(hours=AI_HOURS)).timestamp()
    picked: dict[str, list] = {topic: [] for topic in AI_OPENINGS}
    skipped = 0
    for item in (i for day in news["days"] for i in day["items"]):
        topic = item.get("topic") or (AI_OTHER if item["cat"] == "ai" else None)
        if not topic or item["ts"] < since or _is_ad(item["title"]):
            continue
        if item["en"] and not item.get("ja_title"):
            skipped += 1
        elif len(picked[topic]) < AI_PER_TOPIC:
            picked[topic].append(item)
    return picked, skipped


def _ai_urls(news: dict, now: datetime) -> set[str]:
    return {item["url"] for items in _ai_pick(news, now)[0].values() for item in items}


def _semiconductor_line(market: dict | None, now: datetime) -> str | None:
    rows = {r["id"]: r for g in (market or {}).get("groups", []) for r in g["rows"]}
    data = (rows.get("NASDAQSOX") or {}).get("data")
    oldest = (now - timedelta(days=flows.MAX_AGE_DAYS)).strftime("%Y-%m-%d")
    if not data or data["date"] < oldest:
        return None
    return f"{_date(data['date'])}時点で、{_market_sentence('NASDAQSOX', data)}"


def ai_lines(news: dict, market: dict | None, now: datetime) -> list[str]:
    lines = [_semiconductor_line(market, now)
             or "半導体株の指数、SOXは、新しい値を取得できませんでした。"]
    picked, skipped = _ai_pick(news, now)
    chosen = [item for items in picked.values() for item in items]
    if chosen:
        sources = "、".join(dict.fromkeys(item["source"] for item in chosen))
        lines.append(f"続いて、{sources}の、この2日間の見出しから、{len(chosen)}件をお伝えします。")
        for topic, items in picked.items():
            if items:
                lines.append(AI_OPENINGS[topic])
                lines += _narrate(items)
        empty = [topic for topic, items in picked.items() if not items and topic != AI_OTHER]
        if empty:
            lines.append(f"なお、{'、'.join(empty)}に関する見出しは、見当たりませんでした。")
    else:
        lines.append("AIや半導体の新しい見出しは、読み上げられるものがありません。")
    if skipped:
        lines.append("英語の記事の一部は、翻訳がないため省いています。")
    missing = [name for name in news.get("failed", []) if name in _ai_sources()]
    if missing:
        lines.append(f"なお、{'、'.join(missing)}は取得できませんでした。")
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
        also = "また、" if lines else ""
        day = f"{when.month}月{when.day}日"
        intro = (f"{day}には、{name}さんが登場するニュースがありました。" if card.get("keywords")
                 else f"{name}さんは、{day}に新しい記事を出しています。")
        lines.append(f"{also}{intro}{_clean(title)}。")
    return lines or ["トレーダーの新しい記事は、読み上げられるものがありません。"]


# ==================== 冒頭の要点 ====================
def _change_word(diff: float) -> str:
    if abs(diff) < 0.05:
        return "ほぼ横ばい"
    return f"{abs(diff):.1f}パーセントの{'上昇' if diff > 0 else '下落'}"


def digest_lines(market: dict | None, news: dict | None, bitcoin: dict | None,
                 now: datetime) -> list[str]:
    """番組の最初に伝える要点。材料がある項目だけを、最大3つ"""
    points = []
    rows = {r["id"]: r for g in (market or {}).get("groups", []) for r in g["rows"]}
    sp = (rows.get("SP500") or {}).get("data")
    oldest = (now - timedelta(days=flows.MAX_AGE_DAYS)).strftime("%Y-%m-%d")
    if sp and sp["diff"] is not None and sp["date"] >= oldest:
        points.append(f"{_date(sp['date'])}のアメリカ市場で、S&P500は{_change_word(sp['diff'])}でした")
    if bitcoin:
        points.append(f"ビットコインは{_price(bitcoin['price'])}ドル。"
                      f"24時間では{_change_word(bitcoin['change'])}です")
    if news:
        top = next((items[0] for items in _ai_pick(news, now)[0].values() if items), None)
        if top:
            points.append(f"AIの分野では、{_clean(top.get('ja_title') or top['title'])}")
    if not points:
        return []
    leads = ["まず、", "次に、", "そして、"]
    if len(points) == 2:
        leads = ["まず、", "そして、"]
    elif len(points) == 1:
        leads = [""]
    return ["今日の主なポイントです。",
            *[f"{lead}{point}。" for lead, point in zip(leads, points)],
            "それでは、詳しくお伝えします。"]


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
        f"{_greeting(now.hour)}{now.month}月{now.day}日、{'月火水木金土日'[now.weekday()]}曜日、"
        f"{clock}現在の経済ニュースをお伝えします。"]}]
    bitcoin = None
    try:
        bitcoin = _load_ticker("BTC").data
        sections[0]["lines"] += digest_lines(data["market"], data["news"], bitcoin, now)
    except Exception:
        logger.exception("音声ニュースの原稿を作れません: 要点")
    read: set[str] = set()
    try:
        lines, read = flows.flow_lines(data["market"], data["news"], bitcoin, now, _clean)
    except Exception:
        logger.exception("音声ニュースの原稿を作れません: お金の流れ")
        lines = ["お金の流れと背景は、取得できませんでした。"]
    sections.append({"title": "お金の流れと背景", "lines": ["はじめは、お金の流れと、その背景です。", *lines]})
    parts = [
        ("暗号資産の値動き", "market", "ここからは、暗号資産の値動きです。", lambda d: crypto_lines(d)),
        ("株・為替・金利", "market", "次は、株、為替、金利の動きです。", market_lines),
        ("経済指標の予定", "calendar", "ここで、経済指標の予定をお知らせします。",
         lambda d: calendar_lines(d, now)),
        ("主なニュース", "news", "それでは、主なニュースをお伝えします。",
         lambda d: news_lines(d, now, read | _ai_urls(d, now))),
        ("AIのニュース", "news", "続いては、AIと半導体の動きを、まとめてお伝えします。",
         lambda d: ai_lines(d, data["market"], now)),
        ("トレーダーの発信", "traders", "最後は、トレーダーの発信です。", lambda d: trader_lines(d, now)),
    ]
    for title, key, bridge, make in parts:
        try:
            if data[key] is None and title != "暗号資産の値動き":
                raise ValueError("材料がありません")
            lines = make(data[key] or {})
        except Exception:
            logger.exception("音声ニュースの原稿を作れません: %s", title)
            lines = [f"{title}は、取得できませんでした。"]
        sections.append({"title": title, "lines": [bridge, *lines]})
    sections.append({"title": "おわりに", "lines": [
        "以上、経済ニュースをお伝えしました。投資の判断はご自身でなさってください。どうぞ安全運転で。"]})

    for section in sections:
        section["lines"] = _pack([speakable(line) for line in section["lines"]])
    characters = sum(len(line) for s in sections for line in s["lines"])
    return {
        "generated": f"{now.month}/{now.day} {now:%H:%M}",
        "minutes": max(1, round(characters / 330)),  # 等速で読んだ場合の目安
        "translation": (data["news"] or {}).get("translation", "failed"),
        "sections": sections,
    }

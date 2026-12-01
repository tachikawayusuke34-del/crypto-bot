"""
音声ニュースの「お金の流れと背景」の原稿 (定型文・AI不使用・料金なし)。

伝えるのは次の3つ。
  1. 何が買われ、何が売られた形か (公表値の上げ下げ)
  2. 一般にそう言われている仕組み (今回の原因とは限らないと伝える)
  3. 要因に関係しそうな見出し (言葉で選ぶだけで、因果関係は判断しない)
値段の上げ下げは移動した金額ではないので、金額として伝えるのは
発行残高が分かるステーブルコインだけにする。
"""
import json
import re
from datetime import date, datetime, timedelta

from . import market_info as mi

STABLE_URL = "https://stablecoins.llama.fi/stablecoincharts/all"
MAX_AGE_DAYS = 7        # これより古い公表値は、流れの判断に使わない
BTC_BIG = 2.0           # ビットコインの24時間の動きを「大きい」とする目安 (%)
HEADLINE_HOURS = 48
HEADLINES_PER_FACTOR = 2

STOCK_UP = "一般に、株高の局面では、暗号資産にもお金が向かいやすいとされます。"
STOCK_DOWN = "一般に、株安の局面では、暗号資産も売られやすいとされます。"
# (ID, 読み方, 大きな動きの目安, (上がった形, 下がった形), (上昇時の一般論, 下落時の一般論))
ASSETS = [
    ("SP500", "アメリカ株のS&P500", 0.5,
     ("株が買われた形です。", "株が売られた形です。"), (STOCK_UP, STOCK_DOWN)),
    ("NASDAQCOM", "ハイテク株の多いナスダック", 0.5,
     ("株が買われた形です。", "株が売られた形です。"), (STOCK_UP, STOCK_DOWN)),
    ("NIKKEI225", "日経平均", 0.7,
     ("日本株が買われた形です。", "日本株が売られた形です。"), ("", "")),
    ("DGS10", "アメリカの10年国債利回り", 0.03,
     ("国債が売られた形です。国債は、売られると利回りが上がります。",
      "国債が買われた形です。国債は、買われると利回りが下がります。"),
     ("一般に、金利の上昇は、利息のつかない暗号資産の逆風とされます。",
      "一般に、金利の低下は、暗号資産などの値動きの大きい資産の追い風とされます。")),
    ("DTWEXBGS", "ドルの強さを示すドル指数", 0.3,
     ("ドルが買われた形です。", "ドルが売られた形です。"),
     ("一般に、ドル高は暗号資産の重しになりやすいとされます。",
      "一般に、ドル安は暗号資産の支えになりやすいとされます。")),
    ("DEXJPUS", "ドル円", 0.5,
     ("円が売られ、ドルが買われた円安の形です。", "ドルが売られ、円が買われた円高の形です。"),
     ("", "")),
    ("VIXCLS", "恐怖指数と呼ばれるVIX", 5.0,
     ("株の値下がりへの警戒が強まった形です。", "株の値下がりへの警戒が和らいだ形です。"),
     ("", "")),
    ("DCOILWTICO", "WTI原油", 1.5,
     ("原油が買われた形です。", "原油が売られた形です。"),
     ("一般に、原油高は物価を押し上げ、利下げを遠ざける要因とされます。",
      "一般に、原油安は物価の落ち着きにつながるとされます。")),
]

# (市場の切り出し, そこで読むID)
MARKETS = [
    ("株式市場では、", ("SP500", "NASDAQCOM", "NIKKEI225")),
    ("債券市場に目を移すと、", ("DGS10",)),
    ("為替市場では、", ("DTWEXBGS", "DEXJPUS")),
    ("市場の警戒感を見ると、", ("VIXCLS",)),
    ("商品市場では、", ("DCOILWTICO",)),
]

# (要因, 見出しを選ぶ言葉, 一般論)。上から順に調べ、1つの見出しは1回だけ使う。
FACTORS = [
    ("暗号資産の事件", r"ハッキング|ハッカー|不正流出|経営破綻|詐欺", ""),
    ("資金の流入と流出", r"流入|流出|買い越し|売り越し|清算|ETF", ""),
    ("金融政策と金利", r"利下げ|利上げ|金利|FOMC|FRB|日銀|中央銀行|金融政策",
     "一般に、利下げの観測は追い風、利上げの観測は逆風とされます。"),
    ("物価と景気", r"インフレ|物価|CPI|PCE|雇用|失業|GDP|景気", ""),
    ("規制と政治", r"規制|SEC|法案|大統領|政権|関税|制裁", ""),
    ("国際情勢", r"戦争|攻撃|停戦|軍事|軍隊|ミサイル|紛争",
     "一般に、緊張が高まると、お金が値動きの大きい資産を避けることがあります。"),
]


def _date(day: str) -> str:
    return f"{int(day[5:7])}月{int(day[8:10])}日"


def _fresh_rows(market: dict, today: date) -> tuple[dict, list[str]]:
    """判断に使える新しさの値と、使えなかった項目の名前"""
    rows = {r["id"]: r for g in market.get("groups", []) for r in g["rows"]}
    fresh, unusable = {}, []
    for key, name, *_ in ASSETS:
        data = (rows.get(key) or {}).get("data")
        if (not data or data["diff"] is None
                or (today - date.fromisoformat(data["date"])).days > MAX_AGE_DAYS):
            unusable.append(name)
        else:
            fresh[key] = data
    return fresh, unusable


def overall_line(fresh: dict) -> str:
    stocks = [fresh.get(k) for k in ("SP500", "NASDAQCOM", "VIXCLS")]
    if not all(stocks) or len({s["date"] for s in stocks}) != 1:
        return "全体の流れは、同じ日の株価と恐怖指数がそろわないため、判断を控えます。"
    sp, nasdaq, vix = (s["diff"] for s in stocks)
    when = _date(stocks[0]["date"])
    if sp >= 0.5 and nasdaq >= 0.5 and vix < 0:
        return (f"まず全体を見ますと、{when}のアメリカ市場は、株が買われて警戒感が下がり、"
                "お金がリスクを取る方向に向かった形です。")
    if sp <= -0.5 and nasdaq <= -0.5 and vix > 0:
        return (f"まず全体を見ますと、{when}のアメリカ市場は、株が売られて警戒感が上がり、"
                "お金がリスクを避ける方向に向かった形です。")
    return (f"まず全体を見ますと、{when}のアメリカ市場は、株と恐怖指数の動きから、"
            "はっきりした一方向の流れは読み取れません。")


def _clauses(moves: list[tuple]) -> str:
    """「Aが1%下落し、Bも2%下落しました。」のように1文にまとめる"""
    text, previous, contrasted = "", None, False
    for number, (name, diff, unit) in enumerate(moves):
        up = diff > 0
        word = "上昇" if up else "下落"
        last = number == len(moves) - 1
        particle = "が" if previous is None else "も" if up == previous else "は"
        if previous is not None and up != previous and not contrasted:
            text = text.removesuffix("し、") + "した一方、"  # 「一方」は1文に1回
            contrasted = True
        digits = 1 if unit == "パーセント" else 2  # 利回りの差だけ、小数2けた
        text += f"{name}{particle}{abs(diff):.{digits}f}{unit}{word}" + ("しました。" if last else "し、")
        previous = up
    return text


def asset_lines(fresh: dict, unusable: list[str]) -> list[str]:
    assets = {key: rest for key, *rest in ASSETS}
    lines, small, said_reasons, said_date = [], [], set(), None
    for opening, keys in MARKETS:
        big = []
        for key in keys:
            data = fresh.get(key)
            if not data:
                continue
            name, threshold, shapes, reasons = assets[key]
            if abs(data["diff"]) < threshold:
                small.append(name)
            else:
                big.append((name, data, shapes, reasons))
        if opening == "株式市場では、":
            # 株は、同じ日の値を1文にまとめる
            groups = [[row for row in big if row[1]["date"] == day]
                      for day in dict.fromkeys(row[1]["date"] for row in big)]
        else:
            # ほかは、どの動きの説明か分かるように1つずつ
            groups = [[row] for row in big]
        for number, same in enumerate(groups):
            day = same[0][1]["date"]
            when = "" if day == said_date else f"{_date(day)}の値で、"
            said_date = day
            text = ("また、" if number else opening) + when + _clauses(
                [(name, d["diff"], "パーセント" if d["unit"] == "price" else "ポイント")
                 for name, d, _, _ in same])
            sides = [0 if d["diff"] > 0 else 1 for _, d, _, _ in same]
            if len(set(sides)) > 1:
                lines.append(text + "株はまちまちの動きです。")
                continue
            if len(same) > 1:
                text += "株が買われた形です。" if sides[0] == 0 else "株が売られた形です。"
            else:
                text += same[0][2][sides[0]]
            for (_, _, _, reasons), side in zip(same, sides):
                if reasons[side] and reasons[side] not in said_reasons:
                    said_reasons.add(reasons[side])
                    text += reasons[side]
            lines.append(text)
    if small:
        lines.append(f"このほか、{'、'.join(small)}には、大きな動きがありませんでした。")
    if unusable:
        lines.append(f"なお、{'、'.join(unusable)}は、新しい値がないため、判断の材料から外しています。")
    return lines


def bitcoin_line(ticker: dict | None) -> str:
    if not ticker:
        return "一方、ビットコインの値動きは取得できませんでした。"
    change = ticker["change"]
    if abs(change) < BTC_BIG:
        shape = "と、大きな動きではありません。"
    else:
        shape = f"で、{'買われた' if change > 0 else '売られた'}形です。"
    sign = "プラス" if change > 0 else "マイナス" if change < 0 else ""
    return (f"では、暗号資産はどうでしょうか。ビットコインは直近24時間で{sign}{abs(change):.1f}パーセント{shape}"
            "なお、株などの数値とは時間帯が違います。")


# ==================== ステーブルコイン ====================
def _load_stablecoins() -> dict:
    rows = json.loads(mi._get(STABLE_URL, max_bytes=8_000_000))
    series = sorted((int(r["date"]), float(r["totalCirculatingUSD"]["peggedUSD"])) for r in rows)
    latest, value = series[-1]

    def before(days: int) -> float | None:
        target = latest - days * 86_400
        older = [(t, v) for t, v in series if t <= target]
        if not older or target - older[-1][0] > 2 * 86_400:
            return None
        return older[-1][1]

    return {"ts": latest, "value": value, "week": before(7), "month": before(30)}


def stablecoin_lines(now: datetime) -> list[str]:
    result = mi.cached("stablecoins", 3600, _load_stablecoins)
    data = result.data
    if not data or now.timestamp() - data["ts"] > MAX_AGE_DAYS * 86_400:
        return ["ステーブルコインの発行残高は、新しい値を取得できませんでした。"]
    when = datetime.fromtimestamp(data["ts"], mi.JST)
    lines = [f"続いて、暗号資産の市場に向かいやすいお金の目安です。ドルに連動するステーブルコインの"
             f"発行残高は、{when.month}月{when.day}日時点で{data['value'] / 1e8:,.0f}億ドルとなっています。"]
    changes = []  # (比べる相手, 増減(億ドル))
    for key, label in (("week", "7日前"), ("month", "30日前")):
        if data[key] is not None:
            changes.append((label, (data["value"] - data[key]) / 1e8))
    if changes:
        parts = []
        for number, (label, diff) in enumerate(changes):
            last = number == len(changes) - 1
            if abs(diff) < 0.5:
                word = "ほとんど変わっていません" if last else "ほとんど変わらず"
            elif diff > 0:
                word = f"{abs(diff):,.0f}億ドル" + ("増えています" if last else "増え")
            else:
                word = f"{abs(diff):,.0f}億ドル" + ("減っています" if last else "減り")
            parts.append(f"{label}と比べると{word}")
        lines.append("、".join(parts) + "。")
        lines.append("一般に、増加は市場に入る資金の余力が増えた、減少はお金が出ていった目安とされます。"
                     "ただし、増えた分がすぐ買いに使われるとは限りません。")
    return lines


# ==================== 要因に関係しそうな見出し ====================
def headline_lines(news: dict | None, now: datetime, clean) -> tuple[list[str], set[str]]:
    """(原稿, 読み上げた記事のURL)"""
    if not news:
        return ["要因に関係しそうなニュースは、取得できませんでした。"], set()
    since = (now - timedelta(hours=HEADLINE_HOURS)).timestamp()
    picked: dict[str, list[str]] = {}
    used: set[str] = set()
    for item in (i for day in news["days"] for i in day["items"]):
        if item.get("cat") == "ai":
            continue  # AIのニュースは専用の話題で読む
        title = item.get("ja_title") if item["en"] else item["title"]
        if not title or item["ts"] < since or re.search(r"(^|[【\[(（])\s*PR\b", item["title"]):
            continue
        for factor, pattern, _ in FACTORS:
            if re.search(pattern, title):
                if len(picked.setdefault(factor, [])) < HEADLINES_PER_FACTOR:
                    picked[factor].append(f"{clean(title)}。")
                    used.add(item["url"])
                break
    if not picked:
        return ["要因に関係しそうな見出しは、見つかりませんでした。"], used
    lines = ["では、背景に関係していそうな話題です。値動きの原因だと確認されたものではありません。"]
    chosen = [(factor, reason) for factor, _, reason in FACTORS if factor in picked]
    for number, (factor, reason) in enumerate(chosen):
        lead = "まず" if number == 0 else "そして" if number == len(chosen) - 1 else "次に"
        first, *others = picked[factor]
        said = "に関しては、こんな見出しが出ています。" if number == 0 else "では、次のように伝えられています。"
        lines.append(f"{lead}、{factor}{said}{first}")
        lines += [f"さらに、{title}" for title in others]
        if reason:
            lines.append(reason)
    return lines, used


# ==================== 全体 ====================
def flow_lines(market: dict | None, news: dict | None, bitcoin: dict | None,
               now: datetime, clean) -> tuple[list[str], set[str]]:
    fresh, unusable = _fresh_rows(market or {}, now.date())
    headlines, used = headline_lines(news, now, clean)
    lines = [
        overall_line(fresh),
        "値段の上げ下げは、買いと売りの強さを示すもので、金額の移動ではありません。原因は断定せずにお伝えします。",
        *asset_lines(fresh, unusable),
        bitcoin_line(bitcoin),
        *stablecoin_lines(now),
        *headlines,
    ]
    return lines, used

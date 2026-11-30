"""
米国経済指標カレンダー
ForexFactory JSON API から予想・前回・結果を自動取得
"""
import json
import logging
import re
from datetime import date, datetime, timedelta
from pathlib import Path

import requests

logger = logging.getLogger("analysis")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Accept": "application/json,text/html,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

# キャッシュ設定（APIレート制限対策）
CACHE_DIR = Path(__file__).resolve().parent.parent / "data"
CACHE_DIR.mkdir(exist_ok=True)
CACHE_FILE = CACHE_DIR / "ff_calendar_cache.json"
CACHE_TTL = 3600  # 1時間キャッシュ

# ハードコードのスケジュール（フォールバック用）
# ※ ForexFactory APIが取得できない場合に使用
ECONOMIC_EVENTS = [
    # --- 4月（発表済み） ---
    {"date": "2026-04-04", "name": "NFP (非農業部門雇用者数)", "category": "employment",
     "impact": "high", "description": "4月雇用統計。予想との乖離でBTCが大きく動く。"},
    {"date": "2026-04-10", "name": "CPI (消費者物価指数)", "category": "inflation",
     "impact": "high", "description": "4月CPI。インフレ指標。"},
    {"date": "2026-04-11", "name": "PPI (生産者物価指数)", "category": "inflation",
     "impact": "medium", "description": "CPIの先行指標。企業コスト上昇はインフレ圧力。"},
    # --- 4月（今後） ---
    {"date": "2026-04-15", "name": "NY連銀製造業景気指数", "category": "manufacturing",
     "impact": "medium", "description": "NY地区の製造業景況感。"},
    {"date": "2026-04-16", "name": "小売売上高", "category": "consumption",
     "impact": "high", "description": "消費動向。強ければドル高→暗号資産に下落圧力。"},
    {"date": "2026-04-17", "name": "住宅着工件数", "category": "housing",
     "impact": "medium", "description": "住宅市場の先行指標。"},
    {"date": "2026-04-17", "name": "新規失業保険申請件数", "category": "employment",
     "impact": "medium", "description": "毎週発表。雇用市場の健全性を示す。"},
    {"date": "2026-04-23", "name": "PMI速報値 (製造業/サービス業)", "category": "manufacturing",
     "impact": "high", "description": "景気の先行指標。50を下回ると景気後退懸念。"},
    {"date": "2026-04-24", "name": "新築住宅販売件数", "category": "housing",
     "impact": "medium", "description": "住宅需要の指標。"},
    {"date": "2026-04-25", "name": "ミシガン大学消費者信頼感指数", "category": "sentiment",
     "impact": "medium", "description": "消費者心理の指標。"},
    {"date": "2026-04-29", "name": "JOLTS求人件数", "category": "employment",
     "impact": "medium", "description": "労働市場の需給バランス。"},
    {"date": "2026-04-30", "name": "GDP速報値 (Q1)", "category": "growth",
     "impact": "high", "description": "経済成長率。予想下振れならリセッション懸念。"},
    {"date": "2026-04-30", "name": "コアPCE物価指数", "category": "inflation",
     "impact": "high", "description": "FRB最重視のインフレ指標。"},
    # --- 5月 ---
    {"date": "2026-05-01", "name": "ISM製造業PMI", "category": "manufacturing",
     "impact": "high", "description": "製造業の景況感。50割れは景気後退シグナル。"},
    {"date": "2026-05-02", "name": "NFP (非農業部門雇用者数)", "category": "employment",
     "impact": "high", "description": "5月雇用統計。"},
    {"date": "2026-05-05", "name": "ISMサービス業PMI", "category": "services",
     "impact": "high", "description": "サービス業の景況感。"},
    {"date": "2026-05-07", "name": "FOMC金利決定", "category": "monetary",
     "impact": "high", "description": "政策金利発表。据え置き/利下げ/利上げで市場急変。"},
    {"date": "2026-05-13", "name": "CPI (消費者物価指数)", "category": "inflation",
     "impact": "high", "description": "5月CPI。"},
    {"date": "2026-05-15", "name": "小売売上高", "category": "consumption",
     "impact": "high", "description": "5月小売。"},
    {"date": "2026-05-20", "name": "FOMC議事録公開", "category": "monetary",
     "impact": "high", "description": "金融政策の方向性。ハト派ならリスクオン。"},
    {"date": "2026-05-28", "name": "消費者信頼感指数 (CB)", "category": "sentiment",
     "impact": "medium", "description": "コンファレンスボードの消費者信頼感。"},
    {"date": "2026-05-29", "name": "GDP改定値 (Q1)", "category": "growth",
     "impact": "medium", "description": "Q1 GDP改定値。速報値との乖離に注意。"},
]

# 主要指標のキーワード（ForexFactory表記照合用）
KEY_INDICATORS = [
    "Nonfarm Payrolls", "Non-Farm", "NFP",
    "CPI", "Consumer Price",
    "PPI", "Producer Price",
    "Retail Sales",
    "GDP",
    "FOMC", "Fed Interest Rate", "Federal Funds Rate",
    "Unemployment Rate",
    "Core PCE", "PCE Price",
    "ISM Manufacturing", "ISM Services",
    "Durable Goods",
    "Initial Jobless Claims",
    "ADP", "Employment Change",
    "PMI", "Trade Balance",
    "Consumer Confidence",
    "Housing Starts", "Building Permits",
    "Industrial Production",
]


def _load_cache() -> list[dict] | None:
    """キャッシュからデータを読み込む"""
    if not CACHE_FILE.exists():
        return None
    try:
        cache = json.loads(CACHE_FILE.read_text(encoding="utf-8"))
        ts = cache.get("timestamp", 0)
        if (datetime.now().timestamp() - ts) < CACHE_TTL:
            return cache.get("events", [])
    except Exception:
        pass
    return None


def _save_cache(events: list[dict]):
    """データをキャッシュに保存"""
    try:
        CACHE_FILE.write_text(json.dumps({
            "timestamp": datetime.now().timestamp(),
            "events": events,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def fetch_ff_calendar() -> list[dict]:
    """
    ForexFactory JSON API から今週の米国経済指標を取得
    actual / forecast / previous を含む（1時間キャッシュ付き）
    """
    # キャッシュチェック
    cached = _load_cache()
    if cached is not None:
        logger.info(f"ForexFactory: キャッシュから{len(cached)}件取得")
        return cached

    url = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=10)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        logger.warning(f"ForexFactory API取得失敗: {e}")
        return []

    events = []
    for item in data:
        if item.get("country") != "USD":
            continue

        name = item.get("title", "")
        if not name:
            continue

        # 重要指標フィルタ
        is_key = any(kw.lower() in name.lower() for kw in KEY_INDICATORS)
        impact = item.get("impact", "").lower()
        impact_level = {"high": 3, "medium": 2, "low": 1, "holiday": 0}.get(impact, 0)

        if not is_key and impact_level < 2:
            continue

        actual = str(item.get("actual", "") or "").strip()
        forecast = str(item.get("forecast", "") or "").strip()
        previous = str(item.get("previous", "") or "").strip()

        # 結果判定
        surprise = ""
        if actual and forecast:
            surprise = _judge_surprise(actual, forecast)

        # 日付パース
        event_date = ""
        event_datetime = ""  # 時差つき (画面で日本時間に直すため)
        raw_date = item.get("date", "")
        if raw_date:
            try:
                dt = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                event_date = dt.strftime("%Y-%m-%d %H:%M")
                if dt.tzinfo:
                    event_datetime = dt.isoformat()
            except (ValueError, TypeError):
                event_date = raw_date[:16]

        events.append({
            "date": event_date,
            "datetime": event_datetime,
            "name": name,
            "actual": actual,
            "forecast": forecast,
            "previous": previous,
            "surprise": surprise,
            "impact": "high" if impact_level >= 3 or is_key else "medium",
            "has_result": bool(actual),
        })

    logger.info(f"ForexFactory: {len(events)}件の米国指標取得")
    _save_cache(events)
    return events


def _judge_surprise(actual: str, forecast: str) -> str:
    """結果が予想を上回ったか下回ったか判定"""
    try:
        act_val = float(re.sub(r"[%KMB,]", "", actual))
        fore_val = float(re.sub(r"[%KMB,]", "", forecast))
        diff = act_val - fore_val
        if abs(diff) < 0.001:
            return "inline"
        return "beat" if diff > 0 else "miss"
    except (ValueError, TypeError):
        return ""


def _parse_event_date(event: dict) -> date | None:
    """イベントの日付文字列をdate型に変換"""
    date_str = event.get("date", "")
    if not date_str:
        return None
    try:
        return date.fromisoformat(date_str[:10])
    except (ValueError, TypeError):
        return None


def get_recent_results(days_back: int = 14) -> list[dict]:
    """直近の発表済み指標結果を取得"""
    events = fetch_ff_calendar()
    results = [e for e in events if e.get("has_result")]
    return results


def get_upcoming_events(days_ahead: int = 14) -> list[dict]:
    """今日から指定日数以内の未発表イベントを返す（ライブ + ハードコード併用）"""
    today = date.today()

    # ライブデータ取得 + 日付フィルタ
    live_events = fetch_ff_calendar()
    live_upcoming = []
    for ev in live_events:
        if ev.get("has_result"):
            continue
        ev_date = _parse_event_date(ev)
        if ev_date is None:
            continue
        delta = (ev_date - today).days
        if 0 <= delta <= days_ahead:
            live_upcoming.append({**ev, "days_until": delta})

    if live_upcoming:
        return sorted(live_upcoming, key=lambda x: x.get("date", ""))

    # フォールバック: ハードコードデータ
    upcoming = []
    for ev in ECONOMIC_EVENTS:
        ev_date = date.fromisoformat(ev["date"])
        delta = (ev_date - today).days
        if 0 <= delta <= days_ahead:
            upcoming.append({**ev, "days_until": delta,
                             "actual": "", "forecast": "", "previous": "",
                             "surprise": "", "has_result": False})
    return sorted(upcoming, key=lambda x: x.get("date", ""))


def get_today_events() -> list[dict]:
    """今日発表の指標を返す"""
    today_str = date.today().isoformat()

    # ライブデータから今日の指標を抽出
    live_events = fetch_ff_calendar()
    today_live = [e for e in live_events if e.get("date", "")[:10] == today_str]
    if today_live:
        return today_live

    # フォールバック: ハードコードデータ
    return [
        {**ev, "actual": "", "forecast": "", "previous": "",
         "surprise": "", "has_result": False, "days_until": 0}
        for ev in ECONOMIC_EVENTS if ev["date"] == today_str
    ]


def format_results_for_prompt(results: list[dict]) -> str:
    """発表済み結果をプロンプト用テキストに整形"""
    if not results:
        return "(直近の発表結果データなし)"

    lines = []
    for r in results:
        surprise_mark = ""
        if r.get("surprise") == "beat":
            surprise_mark = " [予想上振れ]"
        elif r.get("surprise") == "miss":
            surprise_mark = " [予想下振れ]"
        elif r.get("surprise") == "inline":
            surprise_mark = " [予想一致]"

        date_str = r.get("date", "")
        actual = r.get("actual", "N/A")
        forecast = r.get("forecast", "N/A")
        previous = r.get("previous", "N/A")

        line = f"- {date_str} {r['name']}{surprise_mark}"
        line += f"\n  結果: {actual} / 予想: {forecast} / 前回: {previous}"
        lines.append(line)

    return "\n".join(lines)


def format_upcoming_for_prompt(events: list[dict]) -> str:
    """未発表指標をプロンプト用テキストに整形"""
    if not events:
        return "(直近の発表予定なし)"

    lines = []
    for e in events:
        forecast = e.get("forecast", "")
        previous = e.get("previous", "")
        detail = ""
        if forecast:
            detail += f" 予想: {forecast}"
        if previous:
            detail += f" / 前回: {previous}"

        lines.append(f"- {e.get('date', '')} {e['name']} (重要度: {e['impact']}){detail}")

    return "\n".join(lines)

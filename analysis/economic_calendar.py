"""
米国経済指標カレンダー
主要指標の発表スケジュールと説明
"""
from datetime import date

# 2026年の主要米国経済指標スケジュール (月次更新想定)
# 実運用ではAPIから取得するのが理想だが、まず手動管理で開始
ECONOMIC_EVENTS = [
    # April 2026
    {"date": "2026-04-04", "name": "NFP (非農業部門雇用者数)", "category": "employment",
     "impact": "high", "description": "雇用統計は最重要指標。予想との乖離でBTCが大きく動く。"},
    {"date": "2026-04-10", "name": "CPI (消費者物価指数)", "category": "inflation",
     "impact": "high", "description": "インフレ指標。高ければ利上げ懸念→リスクオフ。"},
    {"date": "2026-04-11", "name": "PPI (生産者物価指数)", "category": "inflation",
     "impact": "medium", "description": "CPIの先行指標。企業コスト上昇はインフレ圧力。"},
    {"date": "2026-04-16", "name": "小売売上高", "category": "consumption",
     "impact": "medium", "description": "消費動向。強ければドル高→暗号資産に下落圧力。"},
    {"date": "2026-04-29", "name": "GDP速報値 (Q1)", "category": "growth",
     "impact": "high", "description": "経済成長率。予想下振れならリセッション懸念。"},
    {"date": "2026-04-29", "name": "FOMC議事録公開", "category": "monetary",
     "impact": "high", "description": "金融政策の方向性。ハト派ならリスクオン。"},
    # May 2026
    {"date": "2026-05-01", "name": "NFP (非農業部門雇用者数)", "category": "employment",
     "impact": "high", "description": "5月雇用統計。"},
    {"date": "2026-05-06", "name": "FOMC金利決定", "category": "monetary",
     "impact": "high", "description": "政策金利発表。据え置き/利下げ/利上げで市場急変。"},
    {"date": "2026-05-13", "name": "CPI (消費者物価指数)", "category": "inflation",
     "impact": "high", "description": "5月CPI。"},
    {"date": "2026-05-15", "name": "小売売上高", "category": "consumption",
     "impact": "medium", "description": "5月小売。"},
]


def get_upcoming_events(days_ahead: int = 14) -> list[dict]:
    """今日から指定日数以内のイベントを返す"""
    today = date.today()
    upcoming = []
    for ev in ECONOMIC_EVENTS:
        ev_date = date.fromisoformat(ev["date"])
        delta = (ev_date - today).days
        if 0 <= delta <= days_ahead:
            upcoming.append({**ev, "days_until": delta})
        elif delta == 0:
            upcoming.append({**ev, "days_until": 0, "is_today": True})
    return sorted(upcoming, key=lambda x: x["date"])


def get_today_events() -> list[dict]:
    """今日発表の指標を返す"""
    today_str = date.today().isoformat()
    return [ev for ev in ECONOMIC_EVENTS if ev["date"] == today_str]

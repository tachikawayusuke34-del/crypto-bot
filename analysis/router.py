"""
相場分析 API ルーター
"""
import json
import logging
from pathlib import Path

from fastapi import APIRouter, Request, Form
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from .claude_client import generate_analysis, get_elite_signals_summary, fetch_current_price
from .prompts import (
    SYSTEM_PROMPT,
    technical_prompt,
    fundamental_prompt,
    economic_prompt,
    entry_prompt,
)
from .economic_calendar import (
    get_upcoming_events, get_today_events, get_recent_results,
    format_results_for_prompt, format_upcoming_for_prompt,
)
from .news_fetcher import fetch_news, format_news_for_prompt
from .push import add_subscription, get_vapid_public_key, send_push_all
from .limit_orders import (
    create_order, update_order, cancel_order,
    get_pending_orders, get_filled_orders, check_and_fill_orders,
)

logger = logging.getLogger("analysis")
router = APIRouter(prefix="/analysis", tags=["analysis"])
templates = Jinja2Templates(directory="templates")

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DATA_DIR.mkdir(exist_ok=True)
ENTRY_FILE = DATA_DIR / "pending_entries.json"

# シンボルマッピング (表示名 → TradingViewシンボル)
SYMBOLS = {
    "BTC": {"tv": "BINANCE:BTCUSDT", "filter": "BTC"},
    "ETH": {"tv": "BINANCE:ETHUSDT", "filter": "ETH"},
    "DOGE": {"tv": "BINANCE:DOGEUSDT", "filter": "DOGE"},
    "XRP": {"tv": "BINANCE:XRPUSDT", "filter": "XRP"},
    "XAU": {"tv": "TVC:GOLD", "filter": "XAU"},
}

TIMEFRAMES = [
    {"value": "W", "label": "週足"},
    {"value": "D", "label": "日足"},
    {"value": "240", "label": "4時間足"},
    {"value": "60", "label": "1時間足"},
    {"value": "15", "label": "15分足"},
    {"value": "5", "label": "5分足"},
]


# ==================== ページ ====================
@router.get("", response_class=HTMLResponse)
async def analysis_page(request: Request):
    today_events = get_today_events()
    upcoming = get_upcoming_events(14)
    return templates.TemplateResponse("analysis.html", {
        "request": request,
        "symbols": SYMBOLS,
        "timeframes": TIMEFRAMES,
        "today_events": today_events,
        "upcoming_events": upcoming,
    })


# ==================== 考察生成 API ====================
@router.post("/api/generate", response_class=HTMLResponse)
async def generate_tab(request: Request,
                       symbol: str = Form("BTC"),
                       tab: str = Form("technical"),
                       timeframe: str = Form("60")):
    """指定タブの考察をClaude APIで生成"""
    sym_info = SYMBOLS.get(symbol, SYMBOLS["BTC"])
    elite = get_elite_signals_summary(sym_info["filter"])

    tf_label = next((t["label"] for t in TIMEFRAMES if t["value"] == timeframe), "1時間足")

    if tab == "technical":
        prompt = technical_prompt(symbol, tf_label, elite)
    elif tab == "fundamental":
        # ニュースを並列取得してプロンプトに含める
        import asyncio
        loop = asyncio.get_event_loop()
        macro_items = await loop.run_in_executor(None, fetch_news, "macro", 4)
        crypto_items = await loop.run_in_executor(None, fetch_news, "crypto", 4)
        macro_text = format_news_for_prompt(macro_items, max_chars=2000)
        crypto_text = format_news_for_prompt(crypto_items, max_chars=2000)
        prompt = fundamental_prompt(symbol, elite,
                                    macro_news=macro_text, crypto_news=crypto_text)
    elif tab == "economic":
        import asyncio
        upcoming = await asyncio.get_event_loop().run_in_executor(
            None, get_upcoming_events, 14
        )
        today = await asyncio.get_event_loop().run_in_executor(
            None, get_today_events
        )
        upcoming_str = format_upcoming_for_prompt(upcoming)
        today_str = "\n".join(
            f"- {e['name']}: {e.get('description', '')} 予想: {e.get('forecast', 'N/A')} / 前回: {e.get('previous', 'N/A')}"
            for e in today
        ) or ""
        # 直近の発表済み結果を取得
        recent_results = await asyncio.get_event_loop().run_in_executor(
            None, get_recent_results, 14
        )
        results_str = format_results_for_prompt(recent_results)
        # リアルタイム価格取得
        price_data = await asyncio.get_event_loop().run_in_executor(
            None, fetch_current_price, symbol
        )
        prompt = economic_prompt(symbol, upcoming_str, today_str,
                                 price_data=price_data, recent_results=results_str)
    elif tab == "entry":
        prompt = entry_prompt(symbol, "(テクニカル分析を参照)", "(ファンダメンタル分析を参照)",
                              "(経済指標分析を参照)", elite)
    else:
        return HTMLResponse("<p>不明なタブ</p>")

    content = await generate_analysis(SYSTEM_PROMPT, prompt)

    # エントリータブの場合はJSONを抽出してチャート連携用に保存
    entry_data = None
    if tab == "entry":
        entry_data = _extract_entry_json(content, symbol)

    return templates.TemplateResponse("partials/analysis_tab.html", {
        "request": request,
        "tab": tab,
        "symbol": symbol,
        "timeframe": timeframe,
        "content": content,
        "entry_data": json.dumps(entry_data) if entry_data else "null",
        "today_events": get_today_events() if tab == "economic" else [],
    })


# ==================== エントリー管理 ====================
@router.post("/api/confirm-entry", response_class=HTMLResponse)
async def confirm_entry(request: Request,
                        symbol: str = Form("BTC"),
                        direction: str = Form("LONG"),
                        entry_price: float = Form(0),
                        tp1: float = Form(0),
                        tp2: float = Form(0),
                        sl: float = Form(0),
                        leverage: int = Form(10)):
    """エントリー確定（フェーズA: ユーザー最終確認後）"""
    entry = {
        "symbol": symbol,
        "direction": direction,
        "entry_price": entry_price,
        "take_profit_1": tp1,
        "take_profit_2": tp2,
        "stop_loss": sl,
        "leverage": min(leverage, 20),
        "status": "confirmed",
        "confirmed_at": None,
    }

    from datetime import datetime
    entry["confirmed_at"] = datetime.now().isoformat()

    # 保存
    entries = []
    if ENTRY_FILE.exists():
        try:
            entries = json.loads(ENTRY_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    entries.append(entry)
    ENTRY_FILE.write_text(json.dumps(entries, indent=2, ensure_ascii=False), encoding="utf-8")

    logger.info(f"エントリー確定: {symbol} {direction} @ {entry_price} TP={tp1}/{tp2} SL={sl}")

    # Push通知送信
    import asyncio
    asyncio.get_event_loop().run_in_executor(
        None, send_push_all,
        "エントリー確定",
        f"{symbol} {direction} @ {entry_price:,.2f} USDT\nTP: {tp1:,.2f} / SL: {sl:,.2f} / {leverage}x",
        "/analysis",
        f"entry-{symbol}-{datetime.now().strftime('%H%M%S')}",
    )

    return HTMLResponse(f"""
    <div class="entry-confirmed" style="padding:1rem; background:var(--pico-card-background-color); border-radius:8px; border-left:4px solid #22c55e;">
        <strong style="color:#22c55e;">エントリー確定</strong>
        <p>{symbol} {direction} @ {entry_price:,.2f}</p>
        <p>TP1: {tp1:,.2f} / TP2: {tp2:,.2f} / SL: {sl:,.2f}</p>
        <p>レバレッジ: {leverage}x</p>
        <small style="opacity:0.6;">デモトレードモードで記録されました</small>
    </div>
    """)


@router.get("/api/entries")
async def get_entries():
    """保存済みエントリーを返す"""
    if ENTRY_FILE.exists():
        try:
            return json.loads(ENTRY_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return []


# ==================== Push通知 ====================
@router.get("/api/vapid-public-key")
async def vapid_key():
    """VAPID公開鍵を返す"""
    return {"publicKey": get_vapid_public_key()}


@router.post("/api/push-subscribe")
async def push_subscribe(request: Request):
    """Push通知サブスクリプションを登録"""
    body = await request.json()
    added = add_subscription(body)
    return {"ok": True, "added": added}


# ==================== 指値注文 ====================
@router.post("/api/limit-order", response_class=HTMLResponse)
async def create_limit_order(request: Request,
                             symbol: str = Form("BTC"),
                             direction: str = Form("LONG"),
                             entry_price: float = Form(0),
                             tp1: float = Form(0),
                             tp2: float = Form(0),
                             sl: float = Form(0),
                             leverage: int = Form(10)):
    """指値注文を作成"""
    order = create_order(symbol, direction, entry_price, tp1, tp2, sl, leverage)
    orders = get_pending_orders()
    return templates.TemplateResponse("partials/order_list.html", {
        "request": request, "orders": orders, "message": f"指値注文を作成しました ({order['id']})",
    })


@router.post("/api/limit-order/{order_id}/update", response_class=HTMLResponse)
async def update_limit_order(request: Request, order_id: str):
    """指値注文を編集"""
    form = await request.form()
    result = update_order(
        order_id,
        entry_price=float(form.get("entry_price", 0)) or None,
        tp1=float(form.get("tp1", 0)) or None,
        tp2=float(form.get("tp2", 0)) or None,
        sl=float(form.get("sl", 0)) or None,
        leverage=int(form.get("leverage", 0)) or None,
    )
    orders = get_pending_orders()
    msg = f"注文 {order_id} を更新しました" if result else f"注文 {order_id} が見つかりません"
    return templates.TemplateResponse("partials/order_list.html", {
        "request": request, "orders": orders, "message": msg,
    })


@router.post("/api/limit-order/{order_id}/cancel", response_class=HTMLResponse)
async def cancel_limit_order(request: Request, order_id: str):
    """指値注文をキャンセル"""
    ok = cancel_order(order_id)
    orders = get_pending_orders()
    msg = f"注文 {order_id} をキャンセルしました" if ok else f"注文 {order_id} が見つかりません"
    return templates.TemplateResponse("partials/order_list.html", {
        "request": request, "orders": orders, "message": msg,
    })


@router.get("/api/limit-orders", response_class=HTMLResponse)
async def list_limit_orders(request: Request):
    """待機中注文一覧を返す"""
    orders = get_pending_orders()
    return templates.TemplateResponse("partials/order_list.html", {
        "request": request, "orders": orders, "message": "",
    })


@router.get("/api/filled-orders")
async def list_filled_orders():
    """約定済み注文"""
    return get_filled_orders()


@router.post("/api/check-orders")
async def check_orders():
    """手動で約定チェック実行"""
    import asyncio
    filled = await asyncio.get_event_loop().run_in_executor(None, check_and_fill_orders)
    return {"filled": len(filled), "orders": filled}


# ==================== ヘルパー ====================
def _extract_entry_json(content: str, symbol: str) -> dict | None:
    """Claudeの応答からJSONブロックを抽出"""
    import re
    match = re.search(r"```json\s*(\{.*?\})\s*```", content, re.DOTALL)
    if match:
        try:
            data = json.loads(match.group(1))
            data["symbol"] = symbol
            return data
        except json.JSONDecodeError:
            pass
    return None

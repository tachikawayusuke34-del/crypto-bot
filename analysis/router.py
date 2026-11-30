"""
相場分析 API ルーター
"""
import html
import json
import logging
from pathlib import Path

from fastapi import APIRouter, Request, Form
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from . import briefing, market_info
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
    return templates.TemplateResponse("analysis.html", {
        "request": request,
        "symbols": SYMBOLS,
        "timeframes": TIMEFRAMES,
    })


# ==================== 相場情報 (公開情報のみ・API料金なし) ====================
# 外部取得で待つため def にして、別スレッドで実行させる
@router.get("/api/info/market", response_class=HTMLResponse)
def info_market(request: Request):
    return templates.TemplateResponse("partials/info_market.html", {
        "request": request, **market_info.get_market(),
    })


@router.get("/api/info/news", response_class=HTMLResponse)
def info_news(request: Request, translate: bool = False):
    return templates.TemplateResponse("partials/info_news.html", {
        "request": request, **market_info.get_news(translate),
    })


@router.get("/api/info/calendar", response_class=HTMLResponse)
def info_calendar(request: Request):
    return templates.TemplateResponse("partials/info_calendar.html", {
        "request": request, **market_info.get_calendar(),
    })


@router.get("/api/info/traders", response_class=HTMLResponse)
def info_traders(request: Request, translate: bool = False):
    return templates.TemplateResponse("partials/info_traders.html", {
        "request": request, **market_info.get_traders(translate),
    })


# ==================== 音声ニュース ====================
@router.get("/radio", response_class=HTMLResponse)
async def radio_page(request: Request):
    return templates.TemplateResponse("radio.html", {"request": request})


@router.get("/api/info/briefing")
def info_briefing():
    return briefing.build()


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

    symbol, direction = html.escape(symbol), html.escape(direction)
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

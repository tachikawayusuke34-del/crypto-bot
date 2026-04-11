"""
指値注文管理
待機中の指値注文の保存・約定判定・管理
"""
import json
import logging
import uuid
from datetime import datetime
from pathlib import Path

from .claude_client import fetch_current_price
from .push import send_push_all

logger = logging.getLogger("analysis")

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
DATA_DIR.mkdir(exist_ok=True)
ORDERS_FILE = DATA_DIR / "limit_orders.json"
FILLS_FILE = DATA_DIR / "filled_orders.json"


def _load_orders() -> list[dict]:
    if ORDERS_FILE.exists():
        try:
            return json.loads(ORDERS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return []


def _save_orders(orders: list[dict]):
    ORDERS_FILE.write_text(json.dumps(orders, indent=2, ensure_ascii=False), encoding="utf-8")


def _load_fills() -> list[dict]:
    if FILLS_FILE.exists():
        try:
            return json.loads(FILLS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return []


def _save_fills(fills: list[dict]):
    FILLS_FILE.write_text(json.dumps(fills, indent=2, ensure_ascii=False), encoding="utf-8")


def create_order(symbol: str, direction: str, entry_price: float,
                 tp1: float, tp2: float, sl: float, leverage: int) -> dict:
    """新規指値注文を作成"""
    order = {
        "id": uuid.uuid4().hex[:8],
        "symbol": symbol,
        "direction": direction.upper(),
        "entry_price": entry_price,
        "take_profit_1": tp1,
        "take_profit_2": tp2,
        "stop_loss": sl,
        "leverage": min(leverage, 20),
        "status": "pending",
        "created_at": datetime.now().isoformat(),
        "filled_at": None,
        "cancelled_at": None,
    }
    orders = _load_orders()
    orders.append(order)
    _save_orders(orders)
    logger.info(f"指値注文作成: {order['id']} {symbol} {direction} @ {entry_price}")
    return order


def update_order(order_id: str, entry_price: float = None,
                 tp1: float = None, tp2: float = None,
                 sl: float = None, leverage: int = None) -> dict | None:
    """指値注文を編集"""
    orders = _load_orders()
    for o in orders:
        if o["id"] == order_id and o["status"] == "pending":
            if entry_price is not None:
                o["entry_price"] = entry_price
            if tp1 is not None:
                o["take_profit_1"] = tp1
            if tp2 is not None:
                o["take_profit_2"] = tp2
            if sl is not None:
                o["stop_loss"] = sl
            if leverage is not None:
                o["leverage"] = min(leverage, 20)
            o["updated_at"] = datetime.now().isoformat()
            _save_orders(orders)
            logger.info(f"指値注文更新: {order_id}")
            return o
    return None


def cancel_order(order_id: str) -> bool:
    """指値注文をキャンセル"""
    orders = _load_orders()
    for o in orders:
        if o["id"] == order_id and o["status"] == "pending":
            o["status"] = "cancelled"
            o["cancelled_at"] = datetime.now().isoformat()
            _save_orders(orders)
            logger.info(f"指値注文キャンセル: {order_id}")
            return True
    return False


def get_pending_orders() -> list[dict]:
    """待機中の注文一覧"""
    return [o for o in _load_orders() if o["status"] == "pending"]


def get_all_orders() -> list[dict]:
    """全注文（待機中 + キャンセル済み）"""
    return _load_orders()


def get_filled_orders() -> list[dict]:
    """約定済み注文"""
    return _load_fills()


def check_and_fill_orders() -> list[dict]:
    """
    全待機注文の約定判定
    リアルタイム価格と比較して条件を満たしたら約定
    """
    orders = _load_orders()
    pending = [o for o in orders if o["status"] == "pending"]
    if not pending:
        return []

    # シンボルごとに価格を取得（重複APIコール防止）
    symbols = set(o["symbol"] for o in pending)
    prices = {}
    for sym in symbols:
        p = fetch_current_price(sym)
        if p and p.get("last"):
            prices[sym] = float(p["last"])

    filled = []
    fills = _load_fills()

    for o in pending:
        sym = o["symbol"]
        if sym not in prices:
            continue

        current = prices[sym]
        entry = o["entry_price"]
        direction = o["direction"]

        # 約定条件:
        # LONG指値: 現在価格 <= エントリー価格（指値買い）
        # SHORT指値: 現在価格 >= エントリー価格（指値売り）
        should_fill = False
        if direction == "LONG" and current <= entry:
            should_fill = True
        elif direction == "SHORT" and current >= entry:
            should_fill = True

        if should_fill:
            o["status"] = "filled"
            o["filled_at"] = datetime.now().isoformat()
            o["filled_price"] = current

            fill_record = {**o}
            fills.append(fill_record)
            filled.append(fill_record)

            logger.info(
                f"指値約定: {o['id']} {sym} {direction} "
                f"entry={entry} filled@{current}"
            )

            # Push通知
            try:
                send_push_all(
                    "指値注文が約定しました",
                    f"{sym} {direction} @ {current:,.2f} USDT\n"
                    f"TP: {o['take_profit_1']:,.2f} / SL: {o['stop_loss']:,.2f} / {o['leverage']}x",
                    "/analysis",
                    f"fill-{o['id']}",
                )
            except Exception as e:
                logger.warning(f"約定Push通知エラー: {e}")

    _save_orders(orders)
    if fills:
        _save_fills(fills)

    return filled

"""デモ自動売買Bot - 注文管理モジュール。

Bitget APIのデモモードで注文を管理する。
positions.json にポジション状態を記録し、
trades.csv に決済結果を追記する。
"""

import json
import csv
import time
import logging
from pathlib import Path

import httpx

logger = logging.getLogger("bot")

# --- CLAUDE.md リスク定数（変更禁止）---
MAX_RISK_PER_TRADE = 0.02
MAX_LEVERAGE = 20
DEFAULT_LEVERAGE = 10
CONSECUTIVE_LOSS_LIMIT = 3
MAX_DRAWDOWN_STOP = -0.20
DAILY_LOSS_LIMIT = -0.05

# --- TP/SL 固定RR比 ---
SL_PCT = 0.02   # エントリー価格の2%
TP_PCT = 0.04   # エントリー価格の4%  (RR = 2)

BASE_URL = "https://api.bitget.com"
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
POSITIONS_FILE = DATA_DIR / "positions.json"
TRADES_FILE = DATA_DIR / "trades.csv"

SYMBOLS = {
    "BTC": "BTCUSDT",
    "ETH": "ETHUSDT",
    "DOGE": "DOGEUSDT",
}


def _load_positions() -> dict:
    with open(POSITIONS_FILE, "r") as f:
        return json.load(f)


def _save_positions(positions: dict) -> None:
    with open(POSITIONS_FILE, "w") as f:
        json.dump(positions, f, indent=2)


def _append_trade(row: dict) -> None:
    """trades.csv に1行追記する（削除禁止）。"""
    with open(TRADES_FILE, "a", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["timestamp", "symbol", "side", "entry", "exit", "pnl_pct", "reason"],
        )
        writer.writerow(row)


def _count_consecutive_losses() -> int:
    """直近の連続損失数を返す。"""
    try:
        with open(TRADES_FILE, "r") as f:
            reader = list(csv.DictReader(f))
    except (FileNotFoundError, StopIteration):
        return 0
    count = 0
    for row in reversed(reader):
        try:
            if float(row["pnl_pct"]) < 0:
                count += 1
            else:
                break
        except (ValueError, KeyError):
            break
    return count


async def get_current_price(symbol: str) -> float | None:
    """Bitget APIから現在価格を取得する。"""
    bitget_symbol = SYMBOLS.get(symbol, symbol)
    async with httpx.AsyncClient(timeout=10) as client:
        try:
            resp = await client.get(
                f"{BASE_URL}/api/v2/mix/market/ticker",
                params={"symbol": bitget_symbol, "productType": "USDT-FUTURES"},
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("code") == "00000" and data.get("data"):
                return float(data["data"][0]["lastPr"])
        except Exception as e:
            logger.error("価格取得失敗 %s: %s", symbol, e)
    return None


async def place_demo_order(signal: dict) -> bool:
    """デモ注文を出してpositions.jsonに記録する。

    signal = {"side": "long"/"short", "symbol": "BTC", "reason": "pinbar"}
    """
    symbol = signal["symbol"]
    side = signal["side"]
    reason = signal.get("reason", "unknown")

    # --- 安全チェック ---
    consecutive = _count_consecutive_losses()
    if consecutive >= CONSECUTIVE_LOSS_LIMIT:
        logger.warning(
            "連続損失 %d 回に到達 — Bot一時停止中。注文をスキップ: %s %s",
            consecutive, side, symbol,
        )
        return False

    positions = _load_positions()
    if positions.get(symbol) is not None:
        logger.info("既にポジション保有中: %s — スキップ", symbol)
        return False

    price = await get_current_price(symbol)
    if price is None:
        logger.error("現在価格が取得できないため注文中止: %s", symbol)
        return False

    # TP/SL計算
    if side == "long":
        tp = round(price * (1 + TP_PCT), 4)
        sl = round(price * (1 - SL_PCT), 4)
    else:
        tp = round(price * (1 - TP_PCT), 4)
        sl = round(price * (1 + SL_PCT), 4)

    positions[symbol] = {
        "side": side,
        "entry": price,
        "tp": tp,
        "sl": sl,
        "reason": reason,
        "opened_at": int(time.time()),
    }
    _save_positions(positions)

    logger.info(
        "注文記録: %s %s @ %.4f  TP=%.4f  SL=%.4f  理由=%s",
        side.upper(), symbol, price, tp, sl, reason,
    )
    return True


async def close_position(symbol: str) -> dict | None:
    """TP/SL到達チェックして決済する。

    Returns: 決済情報dict or None (未決済)。
    """
    positions = _load_positions()
    pos = positions.get(symbol)
    if pos is None:
        return None

    price = await get_current_price(symbol)
    if price is None:
        logger.error("価格取得失敗 — 決済チェック中止: %s", symbol)
        return None

    side = pos["side"]
    entry = pos["entry"]
    tp = pos["tp"]
    sl = pos["sl"]
    reason = pos["reason"]
    exit_reason = None

    if side == "long":
        if price >= tp:
            exit_reason = "TP"
        elif price <= sl:
            exit_reason = "SL"
    else:  # short
        if price <= tp:
            exit_reason = "TP"
        elif price >= sl:
            exit_reason = "SL"

    if exit_reason is None:
        return None

    # 損益計算
    if side == "long":
        pnl_pct = round((price - entry) / entry * 100, 4)
    else:
        pnl_pct = round((entry - price) / entry * 100, 4)

    # positions.json をクリア
    positions[symbol] = None
    _save_positions(positions)

    # trades.csv に追記
    trade_row = {
        "timestamp": int(time.time()),
        "symbol": symbol,
        "side": side,
        "entry": entry,
        "exit": price,
        "pnl_pct": pnl_pct,
        "reason": f"{reason}/{exit_reason}",
    }
    _append_trade(trade_row)

    logger.info(
        "決済: %s %s  entry=%.4f → exit=%.4f  PnL=%.4f%%  %s",
        side.upper(), symbol, entry, price, pnl_pct, exit_reason,
    )
    return trade_row

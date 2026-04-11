"""デモ自動売買Bot - 注文管理モジュール。

Bitget APIのデモモードで注文を管理する。
positions.json にポジション状態を記録し、
trades.csv に決済結果を追記する。
fund.json でデモ資金残高を管理する。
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

# --- デモ資金 ---
INITIAL_CAPITAL = 10000.0
LOW_BALANCE_WARNING = 5000.0

BASE_URL = "https://api.bitget.com"
DATA_DIR = Path(__file__).resolve().parent.parent / "data"
POSITIONS_FILE = DATA_DIR / "positions.json"
TRADES_FILE = DATA_DIR / "trades.csv"
FUND_FILE = DATA_DIR / "fund.json"

SYMBOLS = {
    "BTC": "BTCUSDT",
    "ETH": "ETHUSDT",
    "DOGE": "DOGEUSDT",
    "XRP": "XRPUSDT",
    "XAU": "XAUUSDT",
}

# ポジションキーの形式: "BTC_pinbar", "ETH_ai"
# これにより同一シンボルでも戦略別にポジションを持てる


def _load_positions() -> dict:
    try:
        with open(POSITIONS_FILE, "r") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def _save_positions(positions: dict) -> None:
    with open(POSITIONS_FILE, "w") as f:
        json.dump(positions, f, indent=2)


def _load_fund() -> dict:
    """デモ資金データを読み込み"""
    if FUND_FILE.exists():
        try:
            return json.loads(FUND_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    # 初期化
    fund = {
        "balance": INITIAL_CAPITAL,
        "initial_capital": INITIAL_CAPITAL,
        "total_pnl": 0.0,
        "total_trades": 0,
        "wins": 0,
        "losses": 0,
    }
    _save_fund(fund)
    return fund


def _save_fund(fund: dict) -> None:
    FUND_FILE.write_text(json.dumps(fund, indent=2, ensure_ascii=False), encoding="utf-8")


def get_fund_status() -> dict:
    """現在のデモ資金状況を返す"""
    fund = _load_fund()
    positions = _load_positions()

    # 使用中証拠金の計算
    margin_used = 0.0
    for key, pos in positions.items():
        if pos is None:
            continue
        # 1トレードあたりの証拠金 = 残高 × MAX_RISK_PER_TRADE × leverage相当
        leverage = pos.get("leverage", DEFAULT_LEVERAGE)
        margin = fund["balance"] * MAX_RISK_PER_TRADE
        margin_used += margin

    margin_rate = (margin_used / fund["balance"] * 100) if fund["balance"] > 0 else 0
    total_return = ((fund["balance"] - fund["initial_capital"]) / fund["initial_capital"] * 100)

    return {
        "balance": round(fund["balance"], 2),
        "initial_capital": fund["initial_capital"],
        "total_pnl": round(fund["total_pnl"], 2),
        "total_return_pct": round(total_return, 2),
        "margin_used": round(margin_used, 2),
        "margin_rate": round(margin_rate, 2),
        "total_trades": fund["total_trades"],
        "wins": fund["wins"],
        "losses": fund["losses"],
        "win_rate": round(fund["wins"] / fund["total_trades"] * 100, 1) if fund["total_trades"] > 0 else 0,
        "low_balance_warning": fund["balance"] < LOW_BALANCE_WARNING,
    }


def _pos_key(symbol: str, strategy: str) -> str:
    """ポジションキーを生成: 'BTC_pinbar' or 'BTC_ai'"""
    return f"{symbol}_{strategy}"


def _append_trade(row: dict) -> None:
    """trades.csv に1行追記する（削除禁止）。"""
    fieldnames = ["timestamp", "symbol", "side", "entry", "exit", "pnl_pct", "pnl_usdt", "reason", "strategy"]
    file_exists = TRADES_FILE.exists() and TRADES_FILE.stat().st_size > 0
    with open(TRADES_FILE, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_exists:
            writer.writeheader()
        writer.writerow(row)


def _count_consecutive_losses(strategy: str = None) -> int:
    """直近の連続損失数を返す。"""
    try:
        with open(TRADES_FILE, "r") as f:
            reader = list(csv.DictReader(f))
    except (FileNotFoundError, StopIteration):
        return 0
    count = 0
    for row in reversed(reader):
        if strategy and row.get("strategy", "") != strategy:
            continue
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

    signal = {
        "side": "long"/"short",
        "symbol": "BTC",
        "reason": "pinbar",
        "strategy": "pinbar" or "ai",
        "entry_price": (optional) 指定価格,
        "tp": (optional) TP価格,
        "sl": (optional) SL価格,
        "leverage": (optional) レバレッジ,
    }
    """
    symbol = signal["symbol"]
    side = signal["side"]
    reason = signal.get("reason", "unknown")
    strategy = signal.get("strategy", "pinbar")
    leverage = min(signal.get("leverage", DEFAULT_LEVERAGE), MAX_LEVERAGE)

    # --- 安全チェック ---
    consecutive = _count_consecutive_losses(strategy)
    if consecutive >= CONSECUTIVE_LOSS_LIMIT:
        logger.warning(
            "[%s] 連続損失 %d 回 — 注文スキップ: %s %s",
            strategy, consecutive, side, symbol,
        )
        return False

    positions = _load_positions()
    key = _pos_key(symbol, strategy)
    if positions.get(key) is not None:
        logger.info("[%s] 既にポジション保有中: %s — スキップ", strategy, key)
        return False

    # 資金チェック
    fund = _load_fund()
    if fund["balance"] < LOW_BALANCE_WARNING:
        logger.warning("[%s] 残高不足 (%.2f USDT) — 注文スキップ", strategy, fund["balance"])
        return False

    # エントリー価格
    if signal.get("entry_price"):
        price = float(signal["entry_price"])
    else:
        price = await get_current_price(symbol)
        if price is None:
            logger.error("[%s] 現在価格が取得できないため注文中止: %s", strategy, symbol)
            return False

    # TP/SL計算
    if signal.get("tp") and signal.get("sl"):
        tp = float(signal["tp"])
        sl = float(signal["sl"])
    else:
        if side == "long":
            tp = round(price * (1 + TP_PCT), 4)
            sl = round(price * (1 - SL_PCT), 4)
        else:
            tp = round(price * (1 - TP_PCT), 4)
            sl = round(price * (1 + SL_PCT), 4)

    positions[key] = {
        "side": side,
        "entry": price,
        "tp": tp,
        "sl": sl,
        "reason": reason,
        "strategy": strategy,
        "leverage": leverage,
        "symbol": symbol,
        "opened_at": int(time.time()),
    }
    _save_positions(positions)

    logger.info(
        "[%s] 注文記録: %s %s @ %.4f  TP=%.4f  SL=%.4f  Lev=%dx  理由=%s",
        strategy, side.upper(), symbol, price, tp, sl, leverage, reason,
    )
    return True


async def close_position(pos_key: str) -> dict | None:
    """TP/SL到達チェックして決済する。

    Returns: 決済情報dict or None (未決済)。
    """
    positions = _load_positions()
    pos = positions.get(pos_key)
    if pos is None:
        return None

    symbol = pos.get("symbol", pos_key.split("_")[0])
    price = await get_current_price(symbol)
    if price is None:
        logger.error("価格取得失敗 — 決済チェック中止: %s", pos_key)
        return None

    side = pos["side"]
    entry = pos["entry"]
    tp = pos["tp"]
    sl = pos["sl"]
    strategy = pos.get("strategy", "pinbar")
    leverage = pos.get("leverage", DEFAULT_LEVERAGE)
    reason = pos.get("reason", "unknown")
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

    # 損益計算 (%)
    if side == "long":
        pnl_pct = round((price - entry) / entry * 100, 4)
    else:
        pnl_pct = round((entry - price) / entry * 100, 4)

    # レバレッジ適用した実損益 (USDT)
    fund = _load_fund()
    position_size = fund["balance"] * MAX_RISK_PER_TRADE * leverage
    pnl_usdt = round(position_size * (pnl_pct / 100), 2)

    # positions.json をクリア
    positions[pos_key] = None
    _save_positions(positions)

    # 資金更新
    fund["balance"] = round(fund["balance"] + pnl_usdt, 2)
    fund["total_pnl"] = round(fund["total_pnl"] + pnl_usdt, 2)
    fund["total_trades"] += 1
    if pnl_usdt >= 0:
        fund["wins"] += 1
    else:
        fund["losses"] += 1
    _save_fund(fund)

    # trades.csv に追記
    trade_row = {
        "timestamp": int(time.time()),
        "symbol": symbol,
        "side": side,
        "entry": entry,
        "exit": price,
        "pnl_pct": pnl_pct,
        "pnl_usdt": pnl_usdt,
        "reason": f"{reason}/{exit_reason}",
        "strategy": strategy,
    }
    _append_trade(trade_row)

    logger.info(
        "[%s] 決済: %s %s  entry=%.4f → exit=%.4f  PnL=%.4f%% (%.2f USDT)  %s  残高=%.2f",
        strategy, side.upper(), symbol, entry, price, pnl_pct, pnl_usdt, exit_reason, fund["balance"],
    )
    return trade_row

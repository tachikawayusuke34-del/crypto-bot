"""デモ自動売買Bot - 注文管理モジュール。

Bitget APIのデモモードで注文を管理する。
positions.json にポジション状態を記録し、
trades.csv に決済結果を追記する。
fund.json でデモ資金残高を管理する。
"""

import asyncio
import json
import csv
import sys
import time
import logging
from datetime import datetime, timezone
from pathlib import Path

import httpx

from backtest.rules import COST_RATE, bracket_exit, valid_bracket
from bitget.client import fetch_ohlcv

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

# 注文・決済・停止判定が同時にファイルを書き換えないようにする
_lock = asyncio.Lock()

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
        "halted": fund.get("halted"),
        "daily_stopped": fund.get("daily_stop_day") == _today(),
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


def _today() -> str:
    """日次の区切り (UTC。日本時間では朝9時)。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


async def _current_equity(fund: dict) -> float | None:
    """残高 + 含み損益。価格が1つでも取れなければ None。"""
    equity = fund["balance"]
    for key, pos in _load_positions().items():
        if pos is None:
            continue
        price = await get_current_price(pos.get("symbol", key.split("_")[0]))
        if price is None:
            return None
        move = (price - pos["entry"]) / pos["entry"]
        if pos["side"] == "short":
            move = -move
        size = fund["balance"] * MAX_RISK_PER_TRADE * pos.get("leverage", DEFAULT_LEVERAGE)
        equity += size * move
    return equity


async def _check_risk_limits() -> str | None:
    """最大DDと日次損失を確認する。新規注文を止める理由があれば返す。"""
    fund = _load_fund()
    if fund.get("halted"):
        return fund["halted"]

    equity = await _current_equity(fund)
    if equity is None:
        return "価格が取得できず、損失の上限を確認できません"

    today = _today()
    if fund.get("day") != today:
        fund["day"] = today
        fund["day_start_equity"] = equity
    fund["peak_equity"] = max(fund.get("peak_equity", fund["initial_capital"]), equity)

    drawdown = equity / fund["peak_equity"] - 1
    daily = equity / fund["day_start_equity"] - 1
    reason = None
    if drawdown <= MAX_DRAWDOWN_STOP:
        reason = f"最大ドローダウン {drawdown:.1%} で停止中 (再開は手動)"
        fund["halted"] = reason
        logger.error("[risk] %s", reason)
    elif daily <= DAILY_LOSS_LIMIT:
        if fund.get("daily_stop_day") != today:
            logger.warning("[risk] 本日の損失 %.1f%% — 今日の新規注文を停止", daily * 100)
        fund["daily_stop_day"] = today

    if reason is None and fund.get("daily_stop_day") == today:
        reason = "1日の損失上限に達したため、今日は停止"

    _save_fund(fund)
    return reason


async def enforce_risk_limits() -> str | None:
    """停止条件を確認し、最大DDを超えていれば全ポジションを決済する。"""
    async with _lock:
        reason = await _check_risk_limits()
        if _load_fund().get("halted"):
            for key, pos in _load_positions().items():
                if pos is not None:
                    await _close_position(key, force_reason="DD_STOP")
        return reason


def resume_trading() -> None:
    """最大DDによる停止を手動で解除する。現在の残高を新しい基準にする。"""
    fund = _load_fund()
    fund.pop("halted", None)
    fund["peak_equity"] = fund["balance"]
    _save_fund(fund)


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
        "bar_ts": (optional) エントリーした足の開始時刻(ms)。指定すると
                  過去検証と同じく足の高値・安値で TP/SL を判定する,
        "timeframe": (optional) その足の種類 ("30m" など),
    }
    """
    async with _lock:
        return await _place_demo_order(signal)


async def _place_demo_order(signal: dict) -> bool:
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

    stop_reason = await _check_risk_limits()
    if stop_reason:
        logger.warning("[%s] %s — 注文スキップ: %s %s", strategy, stop_reason, side, symbol)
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
        if not valid_bracket(side, price, tp, sl):
            logger.warning(
                "[%s] 価格が TP/SL の範囲外のため注文中止: %s %s @ %s TP=%s SL=%s",
                strategy, side, symbol, price, tp, sl,
            )
            return False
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
    if signal.get("bar_ts"):
        positions[key]["bar_ts"] = signal["bar_ts"]
        positions[key]["timeframe"] = signal["timeframe"]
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
    async with _lock:
        return await _close_position(pos_key)


async def _find_exit(symbol: str, pos: dict) -> tuple[float, str] | None:
    """TP/SLに届いたかを調べる。(決済価格, "TP"|"SL") or None。"""
    side, tp, sl = pos["side"], pos["tp"], pos["sl"]

    if pos.get("bar_ts"):
        # 過去検証と同じ: エントリー以降の確定足を順に高値・安値で判定する
        try:
            candles = await fetch_ohlcv(symbol, pos["timeframe"], pos["bar_ts"])
        except Exception as e:
            logger.error("足の取得失敗 — 決済チェック中止: %s %s", symbol, e)
            return None
        for c in candles:
            hit = bracket_exit(side, c["open"], c["high"], c["low"], tp, sl)
            if hit:
                return hit
        return None

    price = await get_current_price(symbol)
    if price is None:
        logger.error("価格取得失敗 — 決済チェック中止: %s", symbol)
        return None
    if side == "long":
        if price >= tp:
            return price, "TP"
        if price <= sl:
            return price, "SL"
    else:  # short
        if price <= tp:
            return price, "TP"
        if price >= sl:
            return price, "SL"
    return None


async def _close_position(pos_key: str, force_reason: str | None = None) -> dict | None:
    positions = _load_positions()
    pos = positions.get(pos_key)
    if pos is None:
        return None

    symbol = pos.get("symbol", pos_key.split("_")[0])
    side = pos["side"]
    entry = pos["entry"]
    strategy = pos.get("strategy", "pinbar")
    leverage = pos.get("leverage", DEFAULT_LEVERAGE)
    reason = pos.get("reason", "unknown")

    if force_reason:
        price = await get_current_price(symbol)
        if price is None:
            logger.error("価格取得失敗 — 強制決済は次回に再試行: %s", pos_key)
            return None
        exit_reason = force_reason
    else:
        hit = await _find_exit(symbol, pos)
        if hit is None:
            return None
        price, exit_reason = hit

    # 損益計算 (%) — 往復の手数料と滑りを引く
    if side == "long":
        gross_pct = (price - entry) / entry * 100
    else:
        gross_pct = (entry - price) / entry * 100
    pnl_pct = round(gross_pct - COST_RATE * 100 * (1 + price / entry), 4)

    # レバレッジ適用した実損益 (USDT)
    fund = _load_fund()
    position_size = fund["balance"] * MAX_RISK_PER_TRADE * leverage
    pnl_usdt = round(position_size * (pnl_pct / 100), 2)

    # positions.json をクリア
    positions = _load_positions()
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


if __name__ == "__main__":
    if sys.argv[1:] == ["resume"]:
        resume_trading()
        print("停止を解除しました。")
    else:
        print("使い方: py -m bot.demo_trader resume  (最大DDによる停止を解除)")

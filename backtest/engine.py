import pandas as pd
import numpy as np

from .rules import COST_RATE, bracket_exit

MS_PER_YEAR = 365 * 24 * 60 * 60 * 1000


def run_backtest(
    df: pd.DataFrame,
    initial_capital: float = 10000.0,
    leverage: int = 1,
    cost_rate: float = COST_RATE,
) -> dict:
    """Run backtest on a DataFrame that has 'ts', 'close', 'signal' columns.

    signal:  1 = open long / close short
            -1 = open short / close long
             0 = hold

    df に 'tp' / 'sl' 列がある場合 (利確・損切り型の戦略):
        signal のある足の始値でエントリーし、tp / sl への到達で決済する
        ('open', 'high', 'low' 列が必要)。
    無い場合: signal のある足の終値でエントリー・決済する。

    leverage: position size multiplier (1–20).
        - Position notional = margin * leverage
        - Liquidation when equity is depleted

    cost_rate: 片道の手数料 + 滑り (建玉金額に対する割合)。

    Returns performance metrics and trade log.
    """
    df = df.copy().reset_index(drop=True)
    bracket = {"tp", "sl"}.issubset(df.columns)

    capital = initial_capital
    margin = 0.0        # collateral locked for current position
    invested = 0.0      # エントリー前の資金 (証拠金 + エントリー手数料)
    qty = 0.0           # coin qty (常に正)
    entry_price = 0.0
    tp = sl = 0.0
    trades = []
    equity_curve = []
    margin_ratio_curve = []
    min_margin_ratio = float("inf")
    side = None          # "long" | "short" | None
    liquidated_count = 0
    total_cost = 0.0

    def unrealized(price: float) -> float:
        return qty * (price - entry_price) if side == "long" else qty * (entry_price - price)

    def open_position(new_side: str, price: float, ts) -> None:
        nonlocal capital, margin, invested, qty, entry_price, side, total_cost
        # 資金の全額を使う (手数料を引いた残りを証拠金にする)
        invested = capital
        margin = capital / (1 + leverage * cost_rate)
        total_cost += invested - margin
        qty = margin * leverage / price
        capital = 0.0
        entry_price = price
        side = new_side
        trades.append({
            "type": "BUY" if side == "long" else "SHORT",
            "ts": ts,
            "price": price,
            "qty": qty,
        })

    def close_position(price: float, ts, reason: str = "") -> None:
        nonlocal capital, margin, qty, side, total_cost, liquidated_count
        exit_cost = qty * price * cost_rate
        remaining = margin + unrealized(price) - exit_cost
        total_cost += exit_cost
        label = "SELL" if side == "long" else "CLOSE SHORT"
        if remaining <= 0:
            # Equity wiped out
            remaining = 0.0
            label = "LIQUIDATED"
            liquidated_count += 1
        elif reason == "forced":
            label += " (forced)"
        trades.append({
            "type": label,
            "ts": ts,
            "price": price,
            "qty": qty,
            "pnl_pct": round((remaining - invested) / invested * 100, 2),
            "reason": reason,
        })
        capital = remaining
        margin = 0.0
        qty = 0.0
        side = None

    for _, row in df.iterrows():
        price = row["close"]
        signal = row["signal"]

        if bracket:
            # --- 始値でエントリー ---
            if side is None and capital > 0 and signal != 0 and pd.notna(row["tp"]):
                tp, sl = row["tp"], row["sl"]
                open_position("long" if signal == 1 else "short", row["open"], row["ts"])
            # --- ロスカット / 損切り / 利確 ---
            if side is not None:
                hit = bracket_exit(side, row["open"], row["high"], row["low"], tp, sl)
                if hit and hit[1] == "SL":
                    worst = hit[0]
                else:
                    worst = row["low"] if side == "long" else row["high"]
                if margin + unrealized(worst) <= 0:
                    close_position(worst, row["ts"], "liquidation")
                elif hit:
                    close_position(hit[0], row["ts"], hit[1])
        else:
            if side is not None and margin + unrealized(price) <= 0:
                close_position(price, row["ts"], "liquidation")
            elif signal == 1:
                if side == "short":
                    close_position(price, row["ts"])
                elif side is None and capital > 0:
                    open_position("long", price, row["ts"])
            elif signal == -1:
                if side == "long":
                    close_position(price, row["ts"])
                elif side is None and capital > 0:
                    open_position("short", price, row["ts"])

        # --- 足の終値時点の資産と証拠金維持率 ---
        if side is not None:
            equity = margin + unrealized(price)
            mr = equity / (qty * price) * 100
            margin_ratio_curve.append({"ts": row["ts"], "margin_ratio": round(mr, 2)})
            min_margin_ratio = min(min_margin_ratio, mr)
        else:
            equity = capital
        equity_curve.append({"ts": row["ts"], "equity": equity})

    # --- Close open position at last price ---
    if side is not None and len(df) > 0:
        close_position(df.iloc[-1]["close"], df.iloc[-1]["ts"], "forced")
        equity_curve[-1]["equity"] = capital

    final_equity = capital
    total_return = (final_equity - initial_capital) / initial_capital * 100

    # --- Metrics ---
    sell_trades = [t for t in trades if "pnl_pct" in t]
    wins = [t for t in sell_trades if t["pnl_pct"] > 0]
    losses = [t for t in sell_trades if t["pnl_pct"] <= 0]

    win_rate = len(wins) / len(sell_trades) * 100 if sell_trades else 0
    avg_win = np.mean([t["pnl_pct"] for t in wins]) if wins else 0
    avg_loss = np.mean([abs(t["pnl_pct"]) for t in losses]) if losses else 0
    profit_factor = (
        sum(t["pnl_pct"] for t in wins) / sum(abs(t["pnl_pct"]) for t in losses)
    ) if losses and sum(abs(t["pnl_pct"]) for t in losses) > 0 else (
        float("inf") if wins else 0
    )

    # Max drawdown (開始資金も山の候補に含める)
    eq = pd.Series([initial_capital] + [e["equity"] for e in equity_curve])
    peak = eq.cummax()
    drawdown = (eq - peak) / peak * 100
    max_drawdown = drawdown.min()

    # Sharpe ratio (annualized, 足の間隔から1年の本数を計算)
    sharpe = 0
    if len(equity_curve) > 1:
        returns = eq.pct_change().replace([np.inf, -np.inf], np.nan).dropna()
        step = df["ts"].diff().median()
        if returns.std() > 0 and step > 0:
            sharpe = returns.mean() / returns.std() * np.sqrt(MS_PER_YEAR / step)

    return {
        "initial_capital": initial_capital,
        "leverage": leverage,
        "cost_rate_pct": round(cost_rate * 100, 3),
        "total_cost": round(total_cost, 2),
        "final_equity": round(final_equity, 2),
        "total_return_pct": round(total_return, 2),
        "trade_count": len(sell_trades),
        "win_rate": round(win_rate, 1),
        "avg_win_pct": round(avg_win, 2),
        "avg_loss_pct": round(avg_loss, 2),
        "profit_factor": round(profit_factor, 2) if profit_factor != float("inf") else "∞",
        "max_drawdown_pct": round(max_drawdown, 2),
        "sharpe_ratio": round(sharpe, 2),
        "min_margin_ratio": round(min_margin_ratio, 2) if min_margin_ratio != float("inf") else "-",
        "liquidated_count": liquidated_count,
        "trades": trades,
        "equity_curve": equity_curve,
    }

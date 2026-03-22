import pandas as pd
import numpy as np


def run_backtest(df: pd.DataFrame, initial_capital: float = 10000.0) -> dict:
    """Run backtest on a DataFrame that has 'close', 'signal' columns.
    Returns performance metrics and trade log.
    """
    df = df.copy().reset_index(drop=True)

    capital = initial_capital
    position = 0.0  # coin quantity
    entry_price = 0.0
    trades = []
    equity_curve = []
    in_position = False

    for i, row in df.iterrows():
        current_equity = capital + position * row["close"]
        equity_curve.append({"ts": row["ts"], "equity": current_equity})

        if row["signal"] == 1 and not in_position:
            # BUY: use all capital
            position = capital / row["close"]
            entry_price = row["close"]
            capital = 0.0
            in_position = True
            trades.append({
                "type": "BUY",
                "ts": row["ts"],
                "price": row["close"],
                "qty": position,
            })

        elif row["signal"] == -1 and in_position:
            # SELL: close position
            capital = position * row["close"]
            pnl = (row["close"] - entry_price) / entry_price * 100
            trades.append({
                "type": "SELL",
                "ts": row["ts"],
                "price": row["close"],
                "qty": position,
                "pnl_pct": round(pnl, 2),
            })
            position = 0.0
            in_position = False

    # Close open position at last price
    if in_position and len(df) > 0:
        last_price = df.iloc[-1]["close"]
        capital = position * last_price
        pnl = (last_price - entry_price) / entry_price * 100
        trades.append({
            "type": "SELL (forced)",
            "ts": df.iloc[-1]["ts"],
            "price": last_price,
            "qty": position,
            "pnl_pct": round(pnl, 2),
        })
        position = 0.0
        in_position = False

    final_equity = capital
    total_return = (final_equity - initial_capital) / initial_capital * 100

    # Calculate metrics
    sell_trades = [t for t in trades if "pnl_pct" in t]
    wins = [t for t in sell_trades if t["pnl_pct"] > 0]
    losses = [t for t in sell_trades if t["pnl_pct"] <= 0]

    win_rate = len(wins) / len(sell_trades) * 100 if sell_trades else 0
    avg_win = np.mean([t["pnl_pct"] for t in wins]) if wins else 0
    avg_loss = np.mean([abs(t["pnl_pct"]) for t in losses]) if losses else 0
    profit_factor = (sum(t["pnl_pct"] for t in wins) / sum(abs(t["pnl_pct"]) for t in losses)) if losses and sum(abs(t["pnl_pct"]) for t in losses) > 0 else float("inf") if wins else 0

    # Max drawdown
    eq = pd.Series([e["equity"] for e in equity_curve])
    peak = eq.cummax()
    drawdown = (eq - peak) / peak * 100
    max_drawdown = drawdown.min() if len(drawdown) > 0 else 0

    # Sharpe ratio (annualized, assuming hourly data)
    if len(equity_curve) > 1:
        returns = eq.pct_change().dropna()
        sharpe = (returns.mean() / returns.std() * np.sqrt(8760)) if returns.std() > 0 else 0
    else:
        sharpe = 0

    return {
        "initial_capital": initial_capital,
        "final_equity": round(final_equity, 2),
        "total_return_pct": round(total_return, 2),
        "trade_count": len(sell_trades),
        "win_rate": round(win_rate, 1),
        "avg_win_pct": round(avg_win, 2),
        "avg_loss_pct": round(avg_loss, 2),
        "profit_factor": round(profit_factor, 2) if profit_factor != float("inf") else "∞",
        "max_drawdown_pct": round(max_drawdown, 2),
        "sharpe_ratio": round(sharpe, 2),
        "trades": trades,
        "equity_curve": equity_curve,
    }

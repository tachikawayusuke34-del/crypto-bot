import pandas as pd
import numpy as np


def run_backtest(
    df: pd.DataFrame,
    initial_capital: float = 10000.0,
    leverage: int = 1,
) -> dict:
    """Run backtest on a DataFrame that has 'close', 'signal' columns.

    signal:  1 = open long / close short
            -1 = open short / close long
             0 = hold

    leverage: position size multiplier (1–20).
        - Position notional = capital * leverage
        - Margin = capital (collateral kept aside)
        - Margin ratio = equity / notional * 100
        - Liquidation when margin ratio <= 0 (equity depleted)

    Returns performance metrics and trade log.
    """
    df = df.copy().reset_index(drop=True)

    capital = initial_capital
    margin = 0.0        # collateral locked for current position
    position = 0.0      # coin qty (positive=long, negative=short)
    entry_price = 0.0
    trades = []
    equity_curve = []
    margin_ratio_curve = []
    min_margin_ratio = float("inf")
    side = None          # "long" | "short" | None
    liquidated_count = 0

    for i, row in df.iterrows():
        price = row["close"]

        # --- Compute current equity & margin ratio ---
        if side == "long":
            unrealized_pnl = position * (price - entry_price)
            current_equity = capital + margin + unrealized_pnl
            notional = position * price
            mr = (margin + unrealized_pnl) / notional * 100 if notional > 0 else 0
        elif side == "short":
            unrealized_pnl = abs(position) * (entry_price - price)
            current_equity = capital + margin + unrealized_pnl
            notional = abs(position) * price
            mr = (margin + unrealized_pnl) / notional * 100 if notional > 0 else 0
        else:
            current_equity = capital
            mr = float("inf")

        equity_curve.append({"ts": row["ts"], "equity": current_equity})
        if side is not None:
            margin_ratio_curve.append({"ts": row["ts"], "margin_ratio": round(mr, 2)})
            if mr < min_margin_ratio:
                min_margin_ratio = mr

        # --- Liquidation check ---
        if side is not None and mr <= 0:
            # Equity wiped out
            loss_pct = -100.0
            trades.append({
                "type": "LIQUIDATED",
                "ts": row["ts"],
                "price": price,
                "qty": abs(position),
                "pnl_pct": loss_pct,
            })
            capital = 0.0
            margin = 0.0
            position = 0.0
            side = None
            liquidated_count += 1
            # After liquidation, no capital left — stop
            continue

        # --- Signals ---
        if row["signal"] == 1:
            if side == "short":
                # Close short
                pnl_amt = abs(position) * (entry_price - price)
                capital += margin + pnl_amt
                margin = 0.0
                pnl_pct = pnl_amt / (abs(position) * entry_price / leverage) * 100
                trades.append({
                    "type": "CLOSE SHORT",
                    "ts": row["ts"],
                    "price": price,
                    "qty": abs(position),
                    "pnl_pct": round(pnl_pct, 2),
                })
                position = 0.0
                side = None
            elif side is None and capital > 0:
                # Open long: use all capital as margin, position = margin * leverage
                margin = capital
                capital = 0.0
                notional = margin * leverage
                position = notional / price
                entry_price = price
                side = "long"
                trades.append({
                    "type": "BUY",
                    "ts": row["ts"],
                    "price": price,
                    "qty": position,
                })

        elif row["signal"] == -1:
            if side == "long":
                # Close long
                pnl_amt = position * (price - entry_price)
                capital = margin + pnl_amt
                margin = 0.0
                pnl_pct = pnl_amt / (position * entry_price / leverage) * 100
                trades.append({
                    "type": "SELL",
                    "ts": row["ts"],
                    "price": price,
                    "qty": position,
                    "pnl_pct": round(pnl_pct, 2),
                })
                position = 0.0
                side = None
            elif side is None and capital > 0:
                # Open short
                margin = capital
                capital = 0.0
                notional = margin * leverage
                position = -(notional / price)
                entry_price = price
                side = "short"
                trades.append({
                    "type": "SHORT",
                    "ts": row["ts"],
                    "price": price,
                    "qty": abs(position),
                })

    # --- Close open position at last price ---
    if side is not None and len(df) > 0:
        last_price = df.iloc[-1]["close"]
        if side == "long":
            pnl_amt = position * (last_price - entry_price)
            capital = margin + pnl_amt
            pnl_pct = pnl_amt / (position * entry_price / leverage) * 100
            trades.append({
                "type": "SELL (forced)",
                "ts": df.iloc[-1]["ts"],
                "price": last_price,
                "qty": position,
                "pnl_pct": round(pnl_pct, 2),
            })
        elif side == "short":
            pnl_amt = abs(position) * (entry_price - last_price)
            capital = margin + pnl_amt
            pnl_pct = pnl_amt / (abs(position) * entry_price / leverage) * 100
            trades.append({
                "type": "CLOSE SHORT (forced)",
                "ts": df.iloc[-1]["ts"],
                "price": last_price,
                "qty": abs(position),
                "pnl_pct": round(pnl_pct, 2),
            })
        margin = 0.0
        position = 0.0
        side = None

    final_equity = capital + margin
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
        "leverage": leverage,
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

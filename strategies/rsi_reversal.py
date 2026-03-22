import pandas as pd
from .base import Strategy


class RSIReversalStrategy(Strategy):
    name = "rsi_reversal"
    description = "RSI逆張り"

    def params_schema(self) -> list[dict]:
        return [
            {"name": "rsi_period", "label": "RSI期間", "type": "int", "default": 14, "min": 2, "max": 100},
            {"name": "oversold", "label": "売られすぎ閾値", "type": "int", "default": 30, "min": 5, "max": 45},
            {"name": "overbought", "label": "買われすぎ閾値", "type": "int", "default": 70, "min": 55, "max": 95},
        ]

    def generate_signals(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        period = params.get("rsi_period", 14)
        oversold = params.get("oversold", 30)
        overbought = params.get("overbought", 70)

        df = df.copy()

        delta = df["close"].diff()
        gain = delta.where(delta > 0, 0.0)
        loss = (-delta).where(delta < 0, 0.0)

        avg_gain = gain.rolling(window=period).mean()
        avg_loss = loss.rolling(window=period).mean()

        rs = avg_gain / avg_loss.replace(0, 1e-10)
        df["rsi"] = 100 - (100 / (1 + rs))

        df["signal"] = 0
        # RSI crosses above oversold → BUY
        buy = (df["rsi"] > oversold) & (df["rsi"].shift(1) <= oversold)
        # RSI crosses below overbought → SELL
        sell = (df["rsi"] < overbought) & (df["rsi"].shift(1) >= overbought)

        df.loc[buy, "signal"] = 1
        df.loc[sell, "signal"] = -1

        return df

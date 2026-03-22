import pandas as pd
from .base import Strategy


class MACrossStrategy(Strategy):
    name = "ma_cross"
    description = "移動平均線クロス"

    def params_schema(self) -> list[dict]:
        return [
            {"name": "fast_period", "label": "短期MA期間", "type": "int", "default": 7, "min": 2, "max": 200},
            {"name": "slow_period", "label": "長期MA期間", "type": "int", "default": 25, "min": 5, "max": 500},
        ]

    def generate_signals(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        fast = params.get("fast_period", 7)
        slow = params.get("slow_period", 25)

        df = df.copy()
        df["ma_fast"] = df["close"].rolling(window=fast).mean()
        df["ma_slow"] = df["close"].rolling(window=slow).mean()

        df["signal"] = 0
        # Golden cross: fast crosses above slow → BUY
        cross_up = (df["ma_fast"] > df["ma_slow"]) & (df["ma_fast"].shift(1) <= df["ma_slow"].shift(1))
        # Death cross: fast crosses below slow → SELL
        cross_down = (df["ma_fast"] < df["ma_slow"]) & (df["ma_fast"].shift(1) >= df["ma_slow"].shift(1))

        df.loc[cross_up, "signal"] = 1
        df.loc[cross_down, "signal"] = -1

        return df

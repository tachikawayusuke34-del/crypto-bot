import pandas as pd
from .base import Strategy


class BollingerStrategy(Strategy):
    name = "bollinger"
    description = "ボリンジャーバンド"

    def params_schema(self) -> list[dict]:
        return [
            {"name": "bb_period", "label": "BB期間", "type": "int", "default": 20, "min": 5, "max": 100},
            {"name": "bb_std", "label": "標準偏差倍率", "type": "float", "default": 2.0, "min": 0.5, "max": 4.0},
        ]

    def generate_signals(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        period = params.get("bb_period", 20)
        std_mult = params.get("bb_std", 2.0)

        df = df.copy()
        df["bb_mid"] = df["close"].rolling(window=period).mean()
        rolling_std = df["close"].rolling(window=period).std()
        df["bb_upper"] = df["bb_mid"] + std_mult * rolling_std
        df["bb_lower"] = df["bb_mid"] - std_mult * rolling_std

        df["signal"] = 0
        # Price crosses below lower band → BUY (mean reversion)
        buy = (df["close"] <= df["bb_lower"]) & (df["close"].shift(1) > df["bb_lower"].shift(1))
        # Price crosses above upper band → SELL
        sell = (df["close"] >= df["bb_upper"]) & (df["close"].shift(1) < df["bb_upper"].shift(1))

        df.loc[buy, "signal"] = 1
        df.loc[sell, "signal"] = -1

        return df

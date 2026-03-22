import pandas as pd
from .base import Strategy


class FundingRateStrategy(Strategy):
    name = "funding_rate"
    description = "資金調達率"

    def params_schema(self) -> list[dict]:
        return [
            {"name": "high_threshold", "label": "高FR閾値 (%)", "type": "float", "default": 0.05, "min": 0.01, "max": 0.5},
            {"name": "low_threshold", "label": "低FR閾値 (%)", "type": "float", "default": -0.05, "min": -0.5, "max": -0.01},
        ]

    def generate_signals(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        """Funding rate strategy.
        Expects df to have a 'funding_rate' column merged from funding rate data.
        High positive FR → market is over-leveraged long → SELL (contrarian)
        High negative FR → market is over-leveraged short → BUY (contrarian)
        """
        high_th = params.get("high_threshold", 0.05) / 100
        low_th = params.get("low_threshold", -0.05) / 100

        df = df.copy()
        if "funding_rate" not in df.columns:
            df["funding_rate"] = 0.0
            df["signal"] = 0
            return df

        df["signal"] = 0
        df.loc[df["funding_rate"] <= low_th, "signal"] = 1   # Negative FR → BUY
        df.loc[df["funding_rate"] >= high_th, "signal"] = -1  # Positive FR → SELL

        return df

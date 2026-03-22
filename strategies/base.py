from abc import ABC, abstractmethod
import pandas as pd


class Strategy(ABC):
    name: str = "base"
    description: str = ""

    @abstractmethod
    def params_schema(self) -> list[dict]:
        """Return list of parameter definitions for the UI.
        Each dict: {"name": str, "label": str, "type": "int"|"float", "default": value, "min": value, "max": value}
        """
        ...

    @abstractmethod
    def generate_signals(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        """Add 'signal' column to df: 1=BUY, -1=SELL, 0=HOLD.
        May also add indicator columns for chart overlay.
        """
        ...

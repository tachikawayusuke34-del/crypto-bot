from pydantic import BaseModel


class Candle(BaseModel):
    ts: int
    open: float
    high: float
    low: float
    close: float
    volume: float


class FundingRate(BaseModel):
    ts: int
    rate: float

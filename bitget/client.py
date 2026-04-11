import httpx
import time
from db import get_cached_ohlcv, save_ohlcv, get_cached_funding_rates, save_funding_rates

BASE_URL = "https://api.bitget.com"

SYMBOLS = {
    "BTC": "BTCUSDT",
    "ETH": "ETHUSDT",
    "DOGE": "DOGEUSDT",
    "XRP": "XRPUSDT",
    "XAU": "XAUUSDT",
}

GRANULARITY_MAP = {
    "5m": "5m",
    "15m": "15m",
    "30m": "30m",
    "1h": "1H",
    "4h": "4H",
    "1d": "1D",
}


async def fetch_ohlcv(
    symbol: str, granularity: str = "1h", start_ts: int | None = None, end_ts: int | None = None
) -> list[dict]:
    """Fetch OHLCV candles from Bitget. Uses cache when available."""
    bitget_symbol = SYMBOLS.get(symbol, symbol)
    bitget_gran = GRANULARITY_MAP.get(granularity, granularity)

    if end_ts is None:
        end_ts = int(time.time() * 1000)
    if start_ts is None:
        start_ts = end_ts - 90 * 24 * 60 * 60 * 1000  # 90 days default

    # Check cache first
    cached = await get_cached_ohlcv(bitget_symbol, granularity, start_ts, end_ts)
    if cached and len(cached) > 10:
        return cached

    # Fetch from API with pagination (max 200 candles per request)
    all_candles = []
    current_end = end_ts

    async with httpx.AsyncClient(timeout=30) as client:
        while current_end > start_ts:
            params = {
                "symbol": bitget_symbol,
                "productType": "USDT-FUTURES",
                "granularity": bitget_gran,
                "startTime": str(start_ts),
                "endTime": str(current_end),
                "limit": "200",
            }
            resp = await client.get(f"{BASE_URL}/api/v2/mix/market/candles", params=params)
            resp.raise_for_status()
            data = resp.json()

            if data.get("code") != "00000" or not data.get("data"):
                break

            candles = []
            for c in data["data"]:
                candles.append({
                    "ts": int(c[0]),
                    "open": float(c[1]),
                    "high": float(c[2]),
                    "low": float(c[3]),
                    "close": float(c[4]),
                    "volume": float(c[5]),
                })

            all_candles.extend(candles)

            oldest_ts = min(c["ts"] for c in candles)
            if oldest_ts <= start_ts or len(candles) < 200:
                break
            current_end = oldest_ts - 1

    # Deduplicate and sort
    seen = set()
    unique = []
    for c in all_candles:
        if c["ts"] not in seen:
            seen.add(c["ts"])
            unique.append(c)
    unique.sort(key=lambda x: x["ts"])

    if unique:
        await save_ohlcv(bitget_symbol, granularity, unique)

    return unique


async def fetch_funding_rate(symbol: str, start_ts: int | None = None, end_ts: int | None = None) -> list[dict]:
    """Fetch historical funding rates from Bitget."""
    bitget_symbol = SYMBOLS.get(symbol, symbol)

    if end_ts is None:
        end_ts = int(time.time() * 1000)
    if start_ts is None:
        start_ts = end_ts - 90 * 24 * 60 * 60 * 1000

    cached = await get_cached_funding_rates(bitget_symbol, start_ts, end_ts)
    if cached and len(cached) > 5:
        return cached

    all_rates = []
    page_no = 1

    async with httpx.AsyncClient(timeout=30) as client:
        while True:
            params = {
                "symbol": bitget_symbol,
                "productType": "USDT-FUTURES",
                "pageSize": "100",
                "pageNo": str(page_no),
            }
            resp = await client.get(f"{BASE_URL}/api/v2/mix/market/history-fund-rate", params=params)
            resp.raise_for_status()
            data = resp.json()

            if data.get("code") != "00000" or not data.get("data"):
                break

            rates = []
            for r in data["data"]:
                ts = int(r.get("fundingTime", r.get("settleTime", 0)))
                if start_ts <= ts <= end_ts:
                    rates.append({
                        "ts": ts,
                        "rate": float(r["fundingRate"]),
                    })

            all_rates.extend(rates)

            if len(data["data"]) < 100:
                break
            # Stop if we've gone past our range
            oldest = min(int(r.get("fundingTime", r.get("settleTime", 0))) for r in data["data"])
            if oldest < start_ts:
                break
            page_no += 1
            if page_no > 20:  # Safety limit
                break

    # Deduplicate and sort
    seen = set()
    unique = []
    for r in all_rates:
        if r["ts"] not in seen:
            seen.add(r["ts"])
            unique.append(r)
    unique.sort(key=lambda x: x["ts"])

    if unique:
        await save_funding_rates(bitget_symbol, unique)

    return unique

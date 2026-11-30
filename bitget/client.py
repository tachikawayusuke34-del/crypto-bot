import asyncio
import logging
import httpx
import time
from db import get_cached_ohlcv, save_ohlcv, get_cached_funding_rates, save_funding_rates

BASE_URL = "https://api.bitget.com"
RETRY_WAITS = (0.5, 1.0, 2.0)  # 取得に失敗したときの再試行までの秒数

logger = logging.getLogger(__name__)


class CandleFetchError(RuntimeError):
    """再試行してもローソク足を取得できなかった。"""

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

# 足1本の長さ (ミリ秒)
INTERVAL_MS = {
    "5m": 5 * 60 * 1000,
    "15m": 15 * 60 * 1000,
    "30m": 30 * 60 * 1000,
    "1h": 60 * 60 * 1000,
    "4h": 4 * 60 * 60 * 1000,
    "1d": 24 * 60 * 60 * 1000,
}


def _cache_covers(cached: list[dict], start_ts: int, end_ts: int, step: int) -> bool:
    """保存済みデータが、指定期間の確定足を欠けなく含むか。"""
    return (
        cached[0]["ts"] < start_ts + step
        and cached[-1]["ts"] + 2 * step > end_ts
        and all(b["ts"] - a["ts"] == step for a, b in zip(cached, cached[1:]))
    )


async def _request_candles(client, endpoint: str, params: dict) -> tuple[list, str | None]:
    """1ページ分を取得する。(行, エラー内容)。一時的な失敗は再試行する。

    history-candles は空の応答も再試行する。candles の空は
    「取得できる期間を超えた」という通常の応答なので、そのまま返す。
    """
    for wait in (*RETRY_WAITS, None):
        rows, error = [], None
        try:
            resp = await client.get(f"{BASE_URL}/api/v2/mix/market/{endpoint}", params=params)
            if resp.status_code != 200:
                error = f"HTTP {resp.status_code}"
            else:
                data = resp.json()
                if data.get("code") == "00000":
                    rows = data.get("data") or []
                else:
                    error = f"code {data.get('code')} {data.get('msg', '')}".strip()
        except (httpx.HTTPError, ValueError) as e:
            error = type(e).__name__
        done = rows or (error is None and endpoint == "candles")
        if done or wait is None:
            return rows, error
        await asyncio.sleep(wait)


async def fetch_ohlcv(
    symbol: str, granularity: str = "1h", start_ts: int | None = None, end_ts: int | None = None
) -> list[dict]:
    """Fetch closed OHLCV candles from Bitget. Uses cache only when it is complete.

    形成中の足は返さない。直近の足は candles、それより古い足は
    history-candles から取得する (candles は取得できる期間に上限がある)。
    途中で取得に失敗した場合は、短い期間のデータを返さず CandleFetchError にする。
    """
    bitget_symbol = SYMBOLS.get(symbol, symbol)
    bitget_gran = GRANULARITY_MAP.get(granularity, granularity)
    step = INTERVAL_MS[granularity]
    now = int(time.time() * 1000)

    if end_ts is None:
        end_ts = now
    end_ts = min(end_ts, now)
    if start_ts is None:
        start_ts = end_ts - 90 * 24 * 60 * 60 * 1000  # 90 days default

    # Check cache first
    cached = await get_cached_ohlcv(bitget_symbol, granularity, start_ts, end_ts)
    if cached and _cache_covers(cached, start_ts, end_ts, step):
        return cached

    # Fetch from API with pagination (max 200 candles per request)
    all_candles = []
    current_end = end_ts
    endpoint = "candles"

    async with httpx.AsyncClient(timeout=30) as client:
        while current_end > start_ts:
            params = {
                "symbol": bitget_symbol,
                "productType": "USDT-FUTURES",
                "granularity": bitget_gran,
                "endTime": str(current_end),
                "limit": "200",
            }
            rows, error = await _request_candles(client, endpoint, params)
            candles = [
                {
                    "ts": int(c[0]),
                    "open": float(c[1]),
                    "high": float(c[2]),
                    "low": float(c[3]),
                    "close": float(c[4]),
                    "volume": float(c[5]),
                }
                for c in rows
                if int(c[0]) <= current_end
            ]

            if not candles:
                # 古い期間は candles が空かエラーになるので history-candles に切り替える
                if endpoint == "candles":
                    endpoint = "history-candles"
                    continue
                if error:
                    raise CandleFetchError(f"{endpoint}: {error}")
                logger.warning("これより古い足がありません: %s %s endTime=%s", symbol, granularity, current_end)
                break

            all_candles.extend(candles)
            current_end = min(c["ts"] for c in candles) - 1

    # Deduplicate, drop the forming candle, and sort
    by_ts = {
        c["ts"]: c for c in all_candles
        if start_ts <= c["ts"] and c["ts"] + step <= now
    }
    unique = [by_ts[ts] for ts in sorted(by_ts)]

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
    margin = 8 * 60 * 60 * 1000  # 資金調達の間隔 (最長8時間)
    if cached and cached[0]["ts"] <= start_ts + margin and cached[-1]["ts"] >= min(end_ts, int(time.time() * 1000)) - margin:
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

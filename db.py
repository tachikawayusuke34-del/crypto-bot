import aiosqlite
import json
from pathlib import Path

DB_PATH = Path(__file__).parent / "cache.db"


async def get_db() -> aiosqlite.Connection:
    db = await aiosqlite.connect(DB_PATH)
    await db.execute("PRAGMA journal_mode=WAL")
    return db


async def init_db():
    db = await get_db()
    try:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS ohlcv_closed (
                symbol TEXT NOT NULL,
                granularity TEXT NOT NULL,
                ts INTEGER NOT NULL,
                open REAL, high REAL, low REAL, close REAL, volume REAL,
                PRIMARY KEY (symbol, granularity, ts)
            )
        """)
        await db.execute("""
            CREATE TABLE IF NOT EXISTS funding_rate_cache (
                symbol TEXT NOT NULL,
                ts INTEGER NOT NULL,
                rate REAL,
                PRIMARY KEY (symbol, ts)
            )
        """)
        await db.commit()
    finally:
        await db.close()


async def get_cached_ohlcv(symbol: str, granularity: str, start_ts: int, end_ts: int) -> list[dict] | None:
    db = await get_db()
    try:
        cursor = await db.execute(
            """SELECT ts, open, high, low, close, volume FROM ohlcv_closed
               WHERE symbol=? AND granularity=? AND ts>=? AND ts<=?
               ORDER BY ts""",
            (symbol, granularity, start_ts, end_ts),
        )
        rows = await cursor.fetchall()
        if not rows:
            return None
        return [
            {"ts": r[0], "open": r[1], "high": r[2], "low": r[3], "close": r[4], "volume": r[5]}
            for r in rows
        ]
    finally:
        await db.close()


async def save_ohlcv(symbol: str, granularity: str, candles: list[dict]):
    db = await get_db()
    try:
        await db.executemany(
            """INSERT OR REPLACE INTO ohlcv_closed (symbol, granularity, ts, open, high, low, close, volume)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [(symbol, granularity, c["ts"], c["open"], c["high"], c["low"], c["close"], c["volume"]) for c in candles],
        )
        await db.commit()
    finally:
        await db.close()


async def save_funding_rates(symbol: str, rates: list[dict]):
    db = await get_db()
    try:
        await db.executemany(
            """INSERT OR REPLACE INTO funding_rate_cache (symbol, ts, rate)
               VALUES (?, ?, ?)""",
            [(symbol, r["ts"], r["rate"]) for r in rates],
        )
        await db.commit()
    finally:
        await db.close()


async def get_cached_funding_rates(symbol: str, start_ts: int, end_ts: int) -> list[dict] | None:
    db = await get_db()
    try:
        cursor = await db.execute(
            """SELECT ts, rate FROM funding_rate_cache
               WHERE symbol=? AND ts>=? AND ts<=?
               ORDER BY ts""",
            (symbol, start_ts, end_ts),
        )
        rows = await cursor.fetchall()
        if not rows:
            return None
        return [{"ts": r[0], "rate": r[1]} for r in rows]
    finally:
        await db.close()

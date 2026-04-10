"""
Anthropic Claude API クライアント
考察生成の共通処理
"""
import os
import csv
import logging
from pathlib import Path
from datetime import datetime, timedelta

from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger("analysis")

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
MODEL = "claude-sonnet-4-20250514"
MAX_TOKENS = 2000

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SIGNALS_CSV = DATA_DIR / "position_signals.csv"


def get_elite_signals_summary(symbol_filter: str = "", limit: int = 30) -> str:
    """position_signals.csv から直近シグナルをサマリー文字列に変換"""
    if not SIGNALS_CSV.exists():
        return "(エリートトレーダーデータなし)"

    rows = []
    try:
        with open(SIGNALS_CSV, "r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if symbol_filter:
                    sym = symbol_filter.upper()
                    if sym not in row.get("symbol", "").upper():
                        continue
                rows.append(row)
    except Exception as e:
        logger.warning(f"signals CSV読込エラー: {e}")
        return "(データ読込エラー)"

    if not rows:
        return f"({symbol_filter} のシグナルデータなし)"

    recent = rows[-limit:]
    lines = []
    open_count = sum(1 for r in recent if r.get("signal") == "OPEN")
    close_count = sum(1 for r in recent if r.get("signal") == "CLOSE")
    long_count = sum(1 for r in recent if r.get("side") == "long" and r.get("signal") == "OPEN")
    short_count = sum(1 for r in recent if r.get("side") == "short" and r.get("signal") == "OPEN")

    lines.append(f"直近{len(recent)}件: OPEN={open_count} CLOSE={close_count} / LONG={long_count} SHORT={short_count}")
    lines.append("")

    for r in recent[-10:]:
        ts = r.get("timestamp", "?")
        sig = r.get("signal", "?")
        trader = r.get("trader", "?")
        symbol = r.get("symbol", "?")
        side = r.get("side", "?")
        lev = r.get("leverage", "?")
        entry = r.get("entry_price", "?")
        upl = r.get("upl_ratio", "?")
        lines.append(f"  {ts} {sig} {trader[:15]} {symbol} {side} {lev}x entry={entry} UPL={upl}%")

    return "\n".join(lines)


def fetch_current_price(symbol: str) -> dict | None:
    """OKX公開APIから現在価格を取得"""
    import requests as _req
    mapping = {
        "BTC": "BTC-USDT-SWAP",
        "ETH": "ETH-USDT-SWAP",
        "DOGE": "DOGE-USDT-SWAP",
        "XRP": "XRP-USDT-SWAP",
        "XAU": "XAU-USDT-SWAP",
    }
    inst_id = mapping.get(symbol.upper(), f"{symbol.upper()}-USDT-SWAP")
    try:
        resp = _req.get(
            "https://www.okx.com/api/v5/market/ticker",
            params={"instId": inst_id},
            timeout=5,
        )
        data = resp.json().get("data", [])
        if data:
            d = data[0]
            return {
                "symbol": inst_id,
                "last": d.get("last", ""),
                "high24h": d.get("high24h", ""),
                "low24h": d.get("low24h", ""),
                "vol24h": d.get("volCcy24h", ""),
                "change24h": d.get("last", ""),
                "open24h": d.get("open24h", ""),
            }
    except Exception as e:
        logger.warning(f"価格取得エラー ({symbol}): {e}")
    return None


async def generate_analysis(system: str, user_prompt: str) -> str:
    """Claude APIを呼び出して考察テキストを生成（リトライ付き）"""
    if not ANTHROPIC_API_KEY:
        return "**エラー**: ANTHROPIC_API_KEY が .env に設定されていません。\n\n`.env` ファイルに以下を追加してください:\n```\nANTHROPIC_API_KEY=sk-ant-...\n```"

    try:
        import anthropic
    except ImportError:
        return "**エラー**: `anthropic` パッケージが未インストールです。\n```\npip install anthropic\n```"

    import asyncio
    client = anthropic.AsyncAnthropic(api_key=ANTHROPIC_API_KEY)
    max_retries = 3

    for attempt in range(max_retries):
        try:
            message = await client.messages.create(
                model=MODEL,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": user_prompt}],
            )
            return message.content[0].text

        except anthropic.APIStatusError as e:
            if e.status_code in (429, 529) and attempt < max_retries - 1:
                wait = (attempt + 1) * 5
                logger.warning(f"API {e.status_code}, {wait}秒後リトライ ({attempt+1}/{max_retries})")
                await asyncio.sleep(wait)
                continue
            logger.error(f"Claude API エラー: {e}")
            return f"**API エラー**: {e}"
        except Exception as e:
            logger.error(f"Claude API エラー: {e}")
            return f"**API エラー**: {e}"

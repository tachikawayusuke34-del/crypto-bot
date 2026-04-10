"""デモ自動売買Bot - スケジューラ。

30分ごとにEMA10×ピンバー戦略のシグナルをチェックし、
シグナルがあればデモ注文を出す。
ポジション保有中はTP/SL到達を監視する。

起動: python bot/scheduler.py
"""

import asyncio
import logging
import sys
import time
from pathlib import Path

# プロジェクトルートをパスに追加
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pandas as pd
from bitget.client import fetch_ohlcv
from strategies.ema_pinbar import EMA10PinBarStrategy
from bot.demo_trader import (
    place_demo_order,
    close_position,
    _load_positions,
    _count_consecutive_losses,
    CONSECUTIVE_LOSS_LIMIT,
)

# --- CLAUDE.md ベスト設定 ---
STRATEGY_PARAMS = {
    "ema_period": 10,
    "pinbar_ratio": 3.0,
    "lookback": 20,
    "max_wait": 10,
    "use_rsi_filter": True,
    "rsi_period": 14,
    "rsi_long_threshold": 50,
    "rsi_short_threshold": 50,
    "htf_multiplier": 4,
}

TIMEFRAME = "30m"
CHECK_INTERVAL = 30 * 60  # 30分（秒）
SYMBOLS = ["BTC", "DOGE"]

# --- ロギング設定 ---
LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_DIR / "bot.log", encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger("bot")


async def check_signal(symbol: str) -> dict | None:
    """直近データからEMA10×ピンバーのシグナルを取得する。

    最新足にsignal=1 or -1 があればシグナルとして返す。
    """
    end_ts = int(time.time() * 1000)
    start_ts = end_ts - 7 * 24 * 60 * 60 * 1000  # 直近7日分

    try:
        candles = await fetch_ohlcv(symbol, TIMEFRAME, start_ts, end_ts)
    except Exception as e:
        logger.error("OHLCV取得失敗 %s: %s", symbol, e)
        return None

    if not candles or len(candles) < 30:
        logger.warning("ローソク足データ不足: %s (%d本)", symbol, len(candles) if candles else 0)
        return None

    df = pd.DataFrame(candles)
    strategy = EMA10PinBarStrategy()
    df = strategy.generate_signals(df, STRATEGY_PARAMS)

    # 直近2本をチェック（最新足は未確定の可能性があるため1つ前も見る）
    for offset in [-2, -1]:
        row = df.iloc[offset]
        if row["signal"] == 1:
            return {"side": "long", "symbol": symbol, "reason": "pinbar"}
        elif row["signal"] == -1:
            return {"side": "short", "symbol": symbol, "reason": "pinbar"}

    return None


async def run_cycle() -> None:
    """1サイクル: 全シンボルのシグナルチェック + TP/SL監視。"""
    # 連続損失チェック
    consecutive = _count_consecutive_losses()
    if consecutive >= CONSECUTIVE_LOSS_LIMIT:
        logger.warning(
            "連続損失 %d 回 — Bot一時停止中。手動で確認してください。",
            consecutive,
        )
        return

    positions = _load_positions()

    for symbol in SYMBOLS:
        # ポジション保有中 → TP/SL監視
        if positions.get(symbol) is not None:
            result = await close_position(symbol)
            if result:
                logger.info("決済完了: %s", result)
            else:
                pos = positions[symbol]
                logger.info(
                    "ポジション保有中: %s %s @ %.4f  TP=%.4f SL=%.4f",
                    pos["side"].upper(), symbol, pos["entry"], pos["tp"], pos["sl"],
                )
            continue

        # ポジションなし → シグナルチェック
        signal = await check_signal(symbol)
        if signal:
            logger.info("シグナル検出: %s", signal)
            success = await place_demo_order(signal)
            if not success:
                logger.info("注文スキップ: %s", symbol)
        else:
            logger.info("シグナルなし: %s", symbol)


async def main() -> None:
    """メインループ: 30分間隔で実行。"""
    logger.info("=== デモ自動売買Bot 起動 ===")
    logger.info("戦略: EMA10×ピンバー / 時間足: %s / 対象: %s", TIMEFRAME, SYMBOLS)
    logger.info("パラメータ: %s", STRATEGY_PARAMS)

    while True:
        try:
            logger.info("--- サイクル開始 ---")
            await run_cycle()
            logger.info("--- サイクル完了 — 次回: %d 秒後 ---", CHECK_INTERVAL)
        except Exception as e:
            logger.exception("サイクル中にエラー発生: %s", e)

        await asyncio.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    asyncio.run(main())

"""デモ自動売買Bot - スケジューラ。

戦略A: EMA10×ピンバー (30分ごと)
戦略B: AI総合判断 (1時間ごと)

両戦略は独立して動作する。

起動: python bot/scheduler.py
"""

import asyncio
import json
import logging
import sys
import time
from pathlib import Path

# プロジェクトルートをパスに追加
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import pandas as pd
from bitget.client import INTERVAL_MS, fetch_ohlcv
from db import init_db
from strategies.ema_pinbar import EMA10PinBarStrategy
from bot.demo_trader import (
    place_demo_order,
    close_position,
    enforce_risk_limits,
    _load_positions,
    _count_consecutive_losses,
    _load_fund,
    CONSECUTIVE_LOSS_LIMIT,
    LOW_BALANCE_WARNING,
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
PINBAR_INTERVAL = 30 * 60   # 30分
AI_INTERVAL = 60 * 60       # 1時間
RISK_INTERVAL = 60          # 損失上限の確認間隔
CANDLE_CLOSE_WAIT = 10      # 足の確定からデータ取得まで待つ秒数
MAX_ENTRY_DELAY = 5 * 60    # 足の確定からこれ以上遅れたシグナルは使わない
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


# =====================================================================
#  戦略A: EMA10×ピンバー
# =====================================================================

async def check_pinbar_signal(symbol: str) -> dict | None:
    """直近データからEMA10×ピンバーのシグナルを取得する。"""
    end_ts = int(time.time() * 1000)
    start_ts = end_ts - 7 * 24 * 60 * 60 * 1000

    try:
        candles = await fetch_ohlcv(symbol, TIMEFRAME, start_ts, end_ts)
    except Exception as e:
        logger.error("[pinbar] OHLCV取得失敗 %s: %s", symbol, e)
        return None

    if not candles or len(candles) < 30:
        logger.warning("[pinbar] ローソク足データ不足: %s (%d本)", symbol, len(candles) if candles else 0)
        return None

    # 次にエントリーする足の開始時刻 = 最新の確定足の終了時刻
    step = INTERVAL_MS[TIMEFRAME]
    bar_ts = candles[-1]["ts"] + step
    delay = (end_ts - bar_ts) / 1000
    if delay > MAX_ENTRY_DELAY:
        logger.info("[pinbar] 足の確定から %.0f 秒経過 — 新規シグナルは見送り: %s", delay, symbol)
        return None

    strategy = EMA10PinBarStrategy()
    df = strategy.generate_signals(pd.DataFrame(candles), STRATEGY_PARAMS)

    pending = df.attrs.get("pending_entry")
    if not pending:
        return None
    return {
        **pending,
        "symbol": symbol,
        "reason": "pinbar",
        "strategy": "pinbar",
        "bar_ts": bar_ts,
        "timeframe": TIMEFRAME,
    }


async def run_pinbar_cycle() -> None:
    """戦略A: ピンバーのシグナルチェック + TP/SL監視。"""
    logger.info("[pinbar] --- サイクル開始 ---")

    positions = _load_positions()

    for symbol in SYMBOLS:
        key = f"{symbol}_pinbar"

        # ポジション保有中 → TP/SL監視
        if positions.get(key) is not None:
            result = await close_position(key)
            if result:
                logger.info("[pinbar] 決済完了: %s", result)
            else:
                pos = positions[key]
                logger.info(
                    "[pinbar] ポジション保有中: %s %s @ %.4f  TP=%.4f SL=%.4f",
                    pos["side"].upper(), symbol, pos["entry"], pos["tp"], pos["sl"],
                )
            continue

        # ポジションなし → シグナルチェック
        signal = await check_pinbar_signal(symbol)
        if signal:
            logger.info("[pinbar] シグナル検出: %s", signal)
            success = await place_demo_order(signal)
            if not success:
                logger.info("[pinbar] 注文スキップ: %s", symbol)
        else:
            logger.info("[pinbar] シグナルなし: %s", symbol)

    logger.info("[pinbar] --- サイクル完了 ---")


# =====================================================================
#  戦略B: AI総合判断
# =====================================================================

async def get_ai_judgment(symbol: str) -> dict | None:
    """Claude APIでエントリー判断を取得する。"""
    from analysis.claude_client import (
        generate_analysis, get_elite_signals_summary, fetch_current_price,
    )
    from analysis.prompts import SYSTEM_PROMPT, entry_prompt

    try:
        sym_filter = symbol.upper()
        elite = get_elite_signals_summary(sym_filter)

        # リアルタイム価格を取得してテクニカルサマリーに含める
        price_data = fetch_current_price(symbol)
        price_str = ""
        if price_data:
            price_str = f"現在価格: {price_data.get('last', '?')} USDT"

        # シンプルなプロンプトで判断を取得
        prompt = entry_prompt(
            symbol,
            f"(自動取得) {price_str}",
            "(自動取得) ファンダ情報は最新ニュースを参照",
            "(自動取得) 経済指標は最新データを参照",
            elite,
        )

        content = await generate_analysis(SYSTEM_PROMPT, prompt)

        # JSONブロック抽出
        import re
        match = re.search(r"```json\s*(\{.*?\})\s*```", content, re.DOTALL)
        if not match:
            logger.info("[ai] JSONブロックなし — エントリーなし: %s", symbol)
            return None

        data = json.loads(match.group(1))

        direction = data.get("direction", "").upper()
        confidence = data.get("confidence", "LOW").upper()
        entry_price = data.get("entry_price")
        tp1 = data.get("take_profit_1")
        sl = data.get("stop_loss")
        leverage = min(data.get("leverage", 10), 20)

        if not direction or direction not in ("LONG", "SHORT"):
            logger.info("[ai] 不明な方向: %s — スキップ", direction)
            return None

        # LOW confidence はスキップ
        if confidence == "LOW":
            logger.info("[ai] 信頼度LOW — スキップ: %s %s", symbol, direction)
            return None

        if not entry_price or not tp1 or not sl:
            logger.info("[ai] 価格情報不足 — スキップ: %s", symbol)
            return None

        logger.info(
            "[ai] Claude判断: %s %s @ %.2f  TP=%.2f SL=%.2f Lev=%dx 信頼度=%s",
            direction, symbol, entry_price, tp1, sl, leverage, confidence,
        )

        return {
            "side": direction.lower(),
            "symbol": symbol,
            "reason": f"ai/{confidence}",
            "strategy": "ai",
            "entry_price": entry_price,
            "tp": tp1,
            "sl": sl,
            "leverage": leverage,
        }

    except Exception as e:
        logger.error("[ai] AI判断エラー %s: %s", symbol, e)
        return None


async def run_ai_cycle() -> None:
    """戦略B: AI総合判断のエントリーチェック + TP/SL監視。"""
    logger.info("[ai] --- サイクル開始 ---")

    positions = _load_positions()

    for symbol in SYMBOLS:
        key = f"{symbol}_ai"

        # ポジション保有中 → TP/SL監視
        if positions.get(key) is not None:
            result = await close_position(key)
            if result:
                logger.info("[ai] 決済完了: %s", result)
            else:
                pos = positions[key]
                logger.info(
                    "[ai] ポジション保有中: %s %s @ %.4f  TP=%.4f SL=%.4f",
                    pos["side"].upper(), symbol, pos["entry"], pos["tp"], pos["sl"],
                )
            continue

        # ポジションなし → AI判断取得
        signal = await get_ai_judgment(symbol)
        if signal:
            success = await place_demo_order(signal)
            if not success:
                logger.info("[ai] 注文スキップ: %s", symbol)
        else:
            logger.info("[ai] エントリーなし: %s", symbol)

    logger.info("[ai] --- サイクル完了 ---")


# =====================================================================
#  メインループ
# =====================================================================

async def main() -> None:
    """メインループ: 戦略Aは30分、戦略Bは1時間で独立実行。"""
    await init_db()
    fund = _load_fund()
    logger.info("=== デモ自動売買Bot 起動 ===")
    logger.info("初期資金: %.2f USDT / 現在残高: %.2f USDT", fund["initial_capital"], fund["balance"])
    logger.info("戦略A: EMA10×ピンバー / %s / %d分間隔 / 対象: %s", TIMEFRAME, PINBAR_INTERVAL // 60, SYMBOLS)
    logger.info("戦略B: AI総合判断 / %d分間隔 / 対象: %s", AI_INTERVAL // 60, SYMBOLS)
    logger.info("パラメータ: %s", STRATEGY_PARAMS)

    async def pinbar_loop():
        while True:
            try:
                fund = _load_fund()
                if fund["balance"] < LOW_BALANCE_WARNING:
                    logger.warning("[pinbar] 残高警告: %.2f USDT < %.2f USDT", fund["balance"], LOW_BALANCE_WARNING)
                await run_pinbar_cycle()
            except Exception as e:
                logger.exception("[pinbar] サイクルエラー: %s", e)
            # 次の足が確定した直後に合わせる
            await asyncio.sleep(PINBAR_INTERVAL - time.time() % PINBAR_INTERVAL + CANDLE_CLOSE_WAIT)

    async def ai_loop():
        # AI戦略は起動時に少し遅延（API負荷分散）
        await asyncio.sleep(30)
        while True:
            try:
                fund = _load_fund()
                if fund["balance"] < LOW_BALANCE_WARNING:
                    logger.warning("[ai] 残高警告: %.2f USDT < %.2f USDT", fund["balance"], LOW_BALANCE_WARNING)
                await run_ai_cycle()
            except Exception as e:
                logger.exception("[ai] サイクルエラー: %s", e)
            await asyncio.sleep(AI_INTERVAL)

    async def risk_loop():
        while True:
            try:
                await enforce_risk_limits()
            except Exception as e:
                logger.exception("[risk] 確認エラー: %s", e)
            await asyncio.sleep(RISK_INTERVAL)

    # すべて並行実行
    await asyncio.gather(risk_loop(), pinbar_loop(), ai_loop())


if __name__ == "__main__":
    asyncio.run(main())

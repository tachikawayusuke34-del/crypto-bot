import numpy as np
import pandas as pd
from backtest.rules import bracket_exit, valid_bracket
from .base import Strategy


def _is_bullish_pinbar(o, h, l, c, ratio):
    """上昇ピンバー: 長い下ヒゲ、実体が上部に位置。"""
    body = abs(c - o)
    if body < 1e-8:
        body = 1e-8
    lower_wick = min(o, c) - l
    upper_wick = h - max(o, c)
    total_range = h - l
    if total_range < 1e-8:
        return False
    return lower_wick >= body * ratio and lower_wick > upper_wick * 1.5


def _is_bearish_pinbar(o, h, l, c, ratio):
    """下降ピンバー: 長い上ヒゲ、実体が下部に位置。"""
    body = abs(c - o)
    if body < 1e-8:
        body = 1e-8
    lower_wick = min(o, c) - l
    upper_wick = h - max(o, c)
    total_range = h - l
    if total_range < 1e-8:
        return False
    return upper_wick >= body * ratio and upper_wick > lower_wick * 1.5


def _calc_rsi(closes: np.ndarray, period: int) -> np.ndarray:
    """RSIを計算して配列で返す。"""
    rsi = np.full(len(closes), np.nan)
    deltas = np.diff(closes)
    if len(deltas) < period:
        return rsi
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    avg_gain = np.mean(gains[:period])
    avg_loss = np.mean(losses[:period])
    if avg_loss == 0:
        rsi[period] = 100.0
    else:
        rsi[period] = 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    for i in range(period, len(deltas)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        if avg_loss == 0:
            rsi[i + 1] = 100.0
        else:
            rsi[i + 1] = 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    return rsi


def _build_htf_ema_trend(df: pd.DataFrame, htf_mult: int, ema_period: int) -> np.ndarray:
    """上位足EMAのトレンド方向を基準足にマッピングして返す。
    +1 = 上昇トレンド (EMA前足比上昇), -1 = 下降トレンド, 0 = 不明。

    各基準足では、その足の確定時点で「確定済み」の上位足だけを使う
    (未来の価格を参照しない)。上位足の区切りは時刻 (ts) でそろえる。
    """
    n = len(df)
    trend = np.zeros(n, dtype=np.int8)
    if n < 2:
        return trend

    ts = df["ts"].to_numpy(dtype=np.int64)
    step = int(np.median(np.diff(ts)))
    span = step * htf_mult
    group = ts // span
    new_group = group[1:] != group[:-1]

    # 上位足の終値 = 各区切りの最後の基準足の終値
    htf_closes = df["close"].to_numpy(dtype=float)[np.r_[new_group, True]]
    htf_ema = pd.Series(htf_closes).ewm(span=ema_period, adjust=False).mean().to_numpy()

    # 各基準足の時点で確定している最新の上位足の番号
    group_no = np.cumsum(np.r_[False, new_group])
    closes_group = (ts + step) % span == 0
    last_done = group_no - 1 + closes_group

    for i in range(n):
        g = last_done[i]
        if g >= ema_period:
            trend[i] = 1 if htf_ema[g] > htf_ema[g - 1] else -1

    return trend


class EMA10PinBarStrategy(Strategy):
    """EMA10×ピンバー戦略 (RSI + 上位足トレンドフィルター付き)。

    ロング条件:
      1. EMA10を上抜け確定
      2. EMA10にタッチした足が上昇ピンバー
      3. RSI >= rsi_long_threshold
      4. 上位足EMA10が上昇トレンド
      → 次足でエントリー、利確=直近高値、損切り=ピンバー安値

    ショート条件:
      1. EMA10を下抜け確定
      2. EMA10にタッチした足が下降ピンバー
      3. RSI <= rsi_short_threshold
      4. 上位足EMA10が下降トレンド
      → 次足でエントリー、利確=直近安値、損切り=ピンバー高値

    出力列:
      signal … エントリーする足にだけ 1 (ロング) / -1 (ショート)
      tp, sl … そのエントリーの利確・損切り価格
    決済は tp / sl への到達で判定する (backtest.rules.bracket_exit)。
    最後の足でセットアップが完成した場合は、次の足の注文内容を
    df.attrs["pending_entry"] に入れる。
    """
    name = "ema10_pinbar"
    description = "EMA10×ピンバー"

    def params_schema(self) -> list[dict]:
        return [
            {
                "name": "ema_period",
                "label": "EMA期間",
                "type": "int",
                "default": 10,
                "min": 3,
                "max": 50,
            },
            {
                "name": "pinbar_ratio",
                "label": "ピンバーヒゲ/実体比率",
                "type": "float",
                "default": 2.0,
                "min": 1.0,
                "max": 5.0,
            },
            {
                "name": "lookback",
                "label": "直近高値/安値ルックバック",
                "type": "int",
                "default": 20,
                "min": 5,
                "max": 100,
            },
            {
                "name": "max_wait",
                "label": "タッチ待ち最大足数",
                "type": "int",
                "default": 10,
                "min": 2,
                "max": 50,
            },
            {
                "name": "use_rsi_filter",
                "label": "RSIフィルター有効",
                "type": "bool",
                "default": True,
            },
            {
                "name": "rsi_period",
                "label": "RSI期間",
                "type": "int",
                "default": 14,
                "min": 5,
                "max": 50,
            },
            {
                "name": "rsi_long_threshold",
                "label": "RSIロング閾値(以上)",
                "type": "int",
                "default": 50,
                "min": 30,
                "max": 70,
            },
            {
                "name": "rsi_short_threshold",
                "label": "RSIショート閾値(以下)",
                "type": "int",
                "default": 50,
                "min": 30,
                "max": 70,
            },
            {
                "name": "htf_multiplier",
                "label": "上位足倍率(例:4=15分→1時間)",
                "type": "int",
                "default": 4,
                "min": 2,
                "max": 24,
            },
        ]

    def generate_signals(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        ema_period = params.get("ema_period", 10)
        pinbar_ratio = params.get("pinbar_ratio", 2.0)
        lookback = params.get("lookback", 20)
        max_wait = params.get("max_wait", 10)
        use_rsi = params.get("use_rsi_filter", True)
        rsi_period = params.get("rsi_period", 14)
        rsi_long_th = params.get("rsi_long_threshold", 50)
        rsi_short_th = params.get("rsi_short_threshold", 50)
        htf_mult = params.get("htf_multiplier", 4)

        df = df.copy()
        df["ema10"] = df["close"].ewm(span=ema_period, adjust=False).mean()
        df["signal"] = 0
        df["tp"] = np.nan
        df["sl"] = np.nan
        df.attrs["pending_entry"] = None

        closes = df["close"].values
        opens = df["open"].values
        highs = df["high"].values
        lows = df["low"].values
        ema = df["ema10"].values
        n = len(df)

        # RSI計算
        rsi = _calc_rsi(closes, rsi_period)

        # 上位足トレンド計算
        htf_trend = _build_htf_ema_trend(df, htf_mult, ema_period)

        def try_enter(side: str, j: int) -> tuple[float, float] | None:
            """足 j のピンバーを受けて次の足でエントリーする。成立すれば (tp, sl)。"""
            entry_idx = j + 1
            lb_start = max(0, entry_idx - lookback)
            if side == "long":
                tp = float(np.max(highs[lb_start:entry_idx]))
                sl = float(lows[j])
            else:
                tp = float(np.min(lows[lb_start:entry_idx]))
                sl = float(highs[j])
            # 次の足がまだ無い場合は、直近の終値を仮の価格として確認する
            price = float(opens[entry_idx]) if entry_idx < n else float(closes[j])
            if not valid_bracket(side, price, tp, sl):
                return None
            if entry_idx < n:
                df.iloc[entry_idx, df.columns.get_loc("signal")] = 1 if side == "long" else -1
                df.iloc[entry_idx, df.columns.get_loc("tp")] = tp
                df.iloc[entry_idx, df.columns.get_loc("sl")] = sl
            else:
                df.attrs["pending_entry"] = {"side": side, "tp": tp, "sl": sl}
            return tp, sl

        side = None  # "long" or "short"
        tp_price = 0.0
        sl_price = 0.0

        min_start = max(ema_period + 1, rsi_period + 1)
        i = min_start
        while i < n:
            # --- ポジション保有中: TP/SL判定 (エントリーした足も含む) ---
            if side is not None:
                if bracket_exit(side, opens[i], highs[i], lows[i], tp_price, sl_price):
                    side = None
                i += 1
                continue

            # --- ロングセットアップ ---
            if closes[i - 1] <= ema[i - 1] and closes[i] > ema[i]:
                entered = False
                for j in range(i + 1, min(i + 1 + max_wait, n)):
                    if closes[j] < ema[j]:
                        break
                    if lows[j] <= ema[j]:
                        if _is_bullish_pinbar(opens[j], highs[j], lows[j], closes[j],
                                              pinbar_ratio):
                            # RSIフィルター
                            if use_rsi and (np.isnan(rsi[j]) or rsi[j] < rsi_long_th):
                                continue
                            # 上位足トレンドフィルター
                            if htf_trend[j] != 1:
                                continue
                            levels = try_enter("long", j)
                            if levels is None:
                                continue
                            tp_price, sl_price = levels
                            side = "long"
                            entered = True
                            i = j + 1
                            break
                if entered:
                    continue
                i += 1
                continue

            # --- ショートセットアップ ---
            if closes[i - 1] >= ema[i - 1] and closes[i] < ema[i]:
                entered = False
                for j in range(i + 1, min(i + 1 + max_wait, n)):
                    if closes[j] > ema[j]:
                        break
                    if highs[j] >= ema[j]:
                        if _is_bearish_pinbar(opens[j], highs[j], lows[j], closes[j],
                                              pinbar_ratio):
                            # RSIフィルター
                            if use_rsi and (np.isnan(rsi[j]) or rsi[j] > rsi_short_th):
                                continue
                            # 上位足トレンドフィルター
                            if htf_trend[j] != -1:
                                continue
                            levels = try_enter("short", j)
                            if levels is None:
                                continue
                            tp_price, sl_price = levels
                            side = "short"
                            entered = True
                            i = j + 1
                            break
                if entered:
                    continue
                i += 1
                continue

            i += 1

        return df

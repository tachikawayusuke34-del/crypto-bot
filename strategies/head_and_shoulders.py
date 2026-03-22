import numpy as np
import pandas as pd
from .base import Strategy


def _find_pivot_highs(highs: np.ndarray, win: int) -> list[int]:
    pivots = []
    for i in range(win, len(highs) - win):
        if highs[i] == max(highs[i - win: i + win + 1]):
            pivots.append(i)
    return pivots


def _find_pivot_lows(lows: np.ndarray, win: int) -> list[int]:
    pivots = []
    for i in range(win, len(lows) - win):
        if lows[i] == min(lows[i - win: i + win + 1]):
            pivots.append(i)
    return pivots


def _highest_between(highs: np.ndarray, start: int, end: int):
    if end - start <= 1:
        return None
    segment = highs[start + 1: end]
    if len(segment) == 0:
        return None
    rel_idx = int(np.argmax(segment))
    idx = start + 1 + rel_idx
    return idx, highs[idx]


def _lowest_between(lows: np.ndarray, start: int, end: int):
    if end - start <= 1:
        return None
    segment = lows[start + 1: end]
    if len(segment) == 0:
        return None
    rel_idx = int(np.argmin(segment))
    idx = start + 1 + rel_idx
    return idx, lows[idx]


class HeadAndShouldersShortStrategy(Strategy):
    """三尊(ヘッドアンドショルダー)リターンムーブ ショート戦略。
    左肩・頭・右肩を検出し、ネックライン割れ後のリターンムーブでショートエントリー。
    """
    name = "hs_short"
    description = "三尊リターンムーブ(ショート)"

    def params_schema(self) -> list[dict]:
        return [
            {"name": "pivot_window", "label": "ピボット検出幅", "type": "int", "default": 5, "min": 2, "max": 20},
            {"name": "shoulder_tolerance", "label": "肩の許容差(%)", "type": "float", "default": 5.0, "min": 1.0, "max": 15.0},
            {"name": "neckline_touch_pct", "label": "ネックライン接近(%)", "type": "float", "default": 0.3, "min": 0.05, "max": 1.0},
            {"name": "max_return_bars", "label": "リターンムーブ最大足数", "type": "int", "default": 20, "min": 5, "max": 60},
        ]

    def generate_signals(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        win = params.get("pivot_window", 5)
        shoulder_tol = params.get("shoulder_tolerance", 5.0) / 100.0
        touch_pct = params.get("neckline_touch_pct", 0.3) / 100.0
        max_bars = params.get("max_return_bars", 20)

        df = df.copy()
        df["signal"] = 0
        df["neckline"] = np.nan

        highs = df["high"].values
        lows = df["low"].values
        closes = df["close"].values
        n = len(df)

        pivot_highs = _find_pivot_highs(highs, win)

        used_until = -1
        for i in range(len(pivot_highs)):
            ls_idx = pivot_highs[i]
            if ls_idx <= used_until:
                continue
            ls_val = highs[ls_idx]

            for j in range(i + 1, len(pivot_highs)):
                h_idx = pivot_highs[j]
                h_val = highs[h_idx]
                if h_val <= ls_val:
                    continue

                for k in range(j + 1, len(pivot_highs)):
                    rs_idx = pivot_highs[k]
                    rs_val = highs[rs_idx]
                    if rs_val >= h_val:
                        continue
                    if abs(rs_val - ls_val) / h_val > shoulder_tol:
                        continue

                    trough1 = _lowest_between(lows, ls_idx, h_idx)
                    trough2 = _lowest_between(lows, h_idx, rs_idx)
                    if trough1 is None or trough2 is None:
                        continue

                    t1_idx, t1_val = trough1
                    t2_idx, t2_val = trough2
                    neck_slope = (t2_val - t1_val) / max(t2_idx - t1_idx, 1)

                    broke = False
                    break_idx = None
                    for bi in range(rs_idx + 1, min(rs_idx + max_bars, n)):
                        nl = t2_val + neck_slope * (bi - t2_idx)
                        if closes[bi] < nl:
                            broke = True
                            break_idx = bi
                            break

                    if not broke or break_idx is None:
                        continue

                    for ri in range(break_idx + 1, min(break_idx + max_bars, n)):
                        nl = t2_val + neck_slope * (ri - t2_idx)
                        if closes[ri] >= nl * (1 - touch_pct) and abs(closes[ri] - nl) / nl <= touch_pct:
                            df.iloc[ri, df.columns.get_loc("signal")] = -1
                            for ni in range(t1_idx, min(ri + 1, n)):
                                df.iloc[ni, df.columns.get_loc("neckline")] = t1_val + neck_slope * (ni - t1_idx)
                            break

                    used_until = rs_idx
                    break
                else:
                    continue
                break

        return df


class InverseHeadAndShouldersLongStrategy(Strategy):
    """逆三尊(逆ヘッドアンドショルダー)リターンムーブ ロング戦略。
    左肩・頭・右肩(安値)を検出し、ネックライン上抜け後のリターンムーブでロングエントリー。
    """
    name = "ihs_long"
    description = "逆三尊リターンムーブ(ロング)"

    def params_schema(self) -> list[dict]:
        return [
            {"name": "pivot_window", "label": "ピボット検出幅", "type": "int", "default": 5, "min": 2, "max": 20},
            {"name": "shoulder_tolerance", "label": "肩の許容差(%)", "type": "float", "default": 5.0, "min": 1.0, "max": 15.0},
            {"name": "neckline_touch_pct", "label": "ネックライン接近(%)", "type": "float", "default": 0.3, "min": 0.05, "max": 1.0},
            {"name": "max_return_bars", "label": "リターンムーブ最大足数", "type": "int", "default": 20, "min": 5, "max": 60},
        ]

    def generate_signals(self, df: pd.DataFrame, params: dict) -> pd.DataFrame:
        win = params.get("pivot_window", 5)
        shoulder_tol = params.get("shoulder_tolerance", 5.0) / 100.0
        touch_pct = params.get("neckline_touch_pct", 0.3) / 100.0
        max_bars = params.get("max_return_bars", 20)

        df = df.copy()
        df["signal"] = 0
        df["neckline"] = np.nan

        highs = df["high"].values
        lows = df["low"].values
        closes = df["close"].values
        n = len(df)

        pivot_lows = _find_pivot_lows(lows, win)

        used_until = -1
        for i in range(len(pivot_lows)):
            ls_idx = pivot_lows[i]
            if ls_idx <= used_until:
                continue
            ls_val = lows[ls_idx]

            for j in range(i + 1, len(pivot_lows)):
                h_idx = pivot_lows[j]
                h_val = lows[h_idx]
                if h_val >= ls_val:
                    continue  # head must be lower

                for k in range(j + 1, len(pivot_lows)):
                    rs_idx = pivot_lows[k]
                    rs_val = lows[rs_idx]
                    if rs_val <= h_val:
                        continue
                    if abs(rs_val - ls_val) / abs(h_val) > shoulder_tol:
                        continue

                    peak1 = _highest_between(highs, ls_idx, h_idx)
                    peak2 = _highest_between(highs, h_idx, rs_idx)
                    if peak1 is None or peak2 is None:
                        continue

                    p1_idx, p1_val = peak1
                    p2_idx, p2_val = peak2
                    neck_slope = (p2_val - p1_val) / max(p2_idx - p1_idx, 1)

                    broke = False
                    break_idx = None
                    for bi in range(rs_idx + 1, min(rs_idx + max_bars, n)):
                        nl = p2_val + neck_slope * (bi - p2_idx)
                        if closes[bi] > nl:
                            broke = True
                            break_idx = bi
                            break

                    if not broke or break_idx is None:
                        continue

                    for ri in range(break_idx + 1, min(break_idx + max_bars, n)):
                        nl = p2_val + neck_slope * (ri - p2_idx)
                        if closes[ri] <= nl * (1 + touch_pct) and abs(closes[ri] - nl) / nl <= touch_pct:
                            df.iloc[ri, df.columns.get_loc("signal")] = 1
                            for ni in range(p1_idx, min(ri + 1, n)):
                                df.iloc[ni, df.columns.get_loc("neckline")] = p1_val + neck_slope * (ni - p1_idx)
                            break

                    used_until = rs_idx
                    break
                else:
                    continue
                break

        return df

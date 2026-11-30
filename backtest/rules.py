"""過去検証とデモ取引で共通に使う約定ルール。

戦略・バックテスト・デモbotが同じ判定を使うことで、
検証と実際の動きがずれないようにする。
"""

# Bitget USDT-M 先物の標準テイカー手数料 (片道)
FEE_RATE = 0.0006
# 約定価格の滑り (片道・仮の値)
SLIPPAGE_RATE = 0.0002
# 片道コスト = 手数料 + 滑り
COST_RATE = FEE_RATE + SLIPPAGE_RATE


def valid_bracket(side: str, price: float, tp: float, sl: float) -> bool:
    """エントリー価格が利確と損切りの間にあるか。"""
    if side == "long":
        return sl < price < tp
    return tp < price < sl


def bracket_exit(side: str, open_: float, high: float, low: float,
                 tp: float, sl: float) -> tuple[float, str] | None:
    """1本の足で利確・損切りに届いたかを返す。

    Returns: (約定価格, "SL" | "TP") または None。
    同じ足で両方に届いた場合は、順番が分からないので損切りを優先する。
    始値が損切りを飛び越えた場合は、不利な始値で約定する。
    利確は指定価格で約定する (有利な方向の飛び越えは見込まない)。
    """
    if side == "long":
        if low <= sl:
            return min(open_, sl), "SL"
        if high >= tp:
            return tp, "TP"
    else:
        if high >= sl:
            return max(open_, sl), "SL"
        if low <= tp:
            return tp, "TP"
    return None

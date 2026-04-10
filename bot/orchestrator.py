"""マルチエージェント オーケストレーター。

3つのエージェント（検証・最適化・更新）を制御する。
CLAUDE.md の方針・リスク定数・自動適用条件に厳密に従う。
"""

import asyncio
import csv
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

logger = logging.getLogger("bot")

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
TRADES_FILE = DATA_DIR / "trades.csv"
REPORT_FILE = DATA_DIR / "report.json"
CHANGELOG_FILE = DATA_DIR / "changelog.md"
STRATEGY_FILE = ROOT / "strategies" / "ema_pinbar.py"

# --- CLAUDE.md 合格ライン ---
PASS_CRITERIA = {
    "profit_factor": 2.0,
    "max_drawdown_pct": -20.0,
    "win_rate": 50.0,
    "sharpe_ratio": 1.0,
    "min_sample": 50,
}

# --- CLAUDE.md 自動適用条件 ---
AUTO_APPLY_PF_IMPROVEMENT = 0.3
AUTO_APPLY_MIN_SAMPLE = 50

# --- CLAUDE.md 最適化パラメータ範囲 ---
GRID = {
    "ema_period": list(range(5, 21)),        # 5~20 step 1
    "pinbar_ratio": [r / 10 for r in range(20, 55, 5)],  # 2.0~5.0 step 0.5
    "lookback": list(range(10, 35, 5)),      # 10~30 step 5
}

# 固定パラメータ（グリッドサーチ対象外）
FIXED_PARAMS = {
    "max_wait": 10,
    "use_rsi_filter": True,
    "rsi_period": 14,
    "rsi_long_threshold": 50,
    "rsi_short_threshold": 50,
    "htf_multiplier": 4,
}

# --- CLAUDE.md 現行ベスト設定 ---
CURRENT_BEST = {
    "ema_period": 10,
    "pinbar_ratio": 3.0,
    "lookback": 20,
}


# =====================================================================
#  検証エージェント
# =====================================================================

def run_verification_agent() -> dict:
    """trades.csv を読み込んでパフォーマンス指標を計算し report.json に出力する。"""
    logger.info("[検証エージェント] 開始")

    try:
        with open(TRADES_FILE, "r") as f:
            reader = list(csv.DictReader(f))
    except FileNotFoundError:
        reader = []

    trades = []
    for row in reader:
        try:
            trades.append({
                "timestamp": int(row["timestamp"]),
                "symbol": row["symbol"],
                "side": row["side"],
                "entry": float(row["entry"]),
                "exit": float(row["exit"]),
                "pnl_pct": float(row["pnl_pct"]),
                "reason": row["reason"],
            })
        except (ValueError, KeyError):
            continue

    n = len(trades)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sample_count": n,
        "metrics": {},
        "pass_fail": {},
        "overall": "SKIP",
        "trades_summary": [],
    }

    if n == 0:
        report["overall"] = "NO_DATA"
        _save_report(report)
        logger.info("[検証エージェント] トレードデータなし")
        return report

    pnls = [t["pnl_pct"] for t in trades]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]

    win_rate = len(wins) / n * 100
    avg_win = float(np.mean(wins)) if wins else 0.0
    avg_loss = float(np.mean([abs(l) for l in losses])) if losses else 0.0
    total_win = sum(wins)
    total_loss = sum(abs(l) for l in losses)
    pf = total_win / total_loss if total_loss > 0 else float("inf")
    expectancy = float(np.mean(pnls))

    # 累積損益から最大DD計算
    cum = np.cumsum(pnls)
    peak = np.maximum.accumulate(cum)
    dd = cum - peak
    max_dd = float(np.min(dd)) if len(dd) > 0 else 0.0

    # シャープレシオ（トレード単位）
    if len(pnls) > 1 and np.std(pnls) > 0:
        sharpe = float(np.mean(pnls) / np.std(pnls) * np.sqrt(len(pnls)))
    else:
        sharpe = 0.0

    metrics = {
        "win_rate": round(win_rate, 2),
        "profit_factor": round(pf, 2) if pf != float("inf") else "Inf",
        "max_drawdown_pct": round(max_dd, 2),
        "sharpe_ratio": round(sharpe, 2),
        "expectancy_pct": round(expectancy, 4),
        "avg_win_pct": round(avg_win, 4),
        "avg_loss_pct": round(avg_loss, 4),
        "total_trades": n,
    }

    # 合否判定
    pf_val = pf if pf != float("inf") else 999
    pass_fail = {
        "profit_factor": pf_val >= PASS_CRITERIA["profit_factor"],
        "max_drawdown_pct": max_dd >= PASS_CRITERIA["max_drawdown_pct"],
        "win_rate": win_rate >= PASS_CRITERIA["win_rate"],
        "sharpe_ratio": sharpe >= PASS_CRITERIA["sharpe_ratio"],
        "min_sample": n >= PASS_CRITERIA["min_sample"],
    }

    overall = "PASS" if all(pass_fail.values()) else "FAIL"

    report["metrics"] = metrics
    report["pass_fail"] = pass_fail
    report["overall"] = overall

    _save_report(report)
    logger.info(
        "[検証エージェント] 完了 — %s (n=%d, WR=%.1f%%, PF=%.2f, DD=%.2f%%, SR=%.2f)",
        overall, n, win_rate, pf_val, max_dd, sharpe,
    )
    return report


# =====================================================================
#  最適化エージェント
# =====================================================================

async def run_optimization_agent(
    symbol: str = "BTC",
    granularity: str = "30m",
    days: int = 90,
) -> list[dict]:
    """EMA×ピンバーのパラメータをグリッドサーチし、改善候補を返す。"""
    from bitget.client import fetch_ohlcv
    from strategies.ema_pinbar import EMA10PinBarStrategy
    from backtest.engine import run_backtest

    logger.info("[最適化エージェント] 開始 — %s %s %d日", symbol, granularity, days)

    # データ取得
    end_ts = int(time.time() * 1000)
    start_ts = end_ts - days * 24 * 60 * 60 * 1000
    candles = await fetch_ohlcv(symbol, granularity, start_ts, end_ts)
    if not candles or len(candles) < 50:
        logger.warning("[最適化エージェント] データ不足: %d本", len(candles) if candles else 0)
        return []

    df_base = pd.DataFrame(candles)
    strategy = EMA10PinBarStrategy()

    # インサンプル/アウトオブサンプル分割 (7:3)
    split_idx = int(len(df_base) * 0.7)
    df_in = df_base.iloc[:split_idx].copy().reset_index(drop=True)
    df_out = df_base.iloc[split_idx:].copy().reset_index(drop=True)

    # 現行設定のベースライン
    current_params = {**FIXED_PARAMS, **CURRENT_BEST}
    df_curr = strategy.generate_signals(df_base.copy(), current_params)
    curr_result = run_backtest(df_curr)
    curr_pf = curr_result["profit_factor"]
    if curr_pf == "∞":
        curr_pf = 999.0
    curr_pf = float(curr_pf)
    curr_dd = float(curr_result["max_drawdown_pct"])

    logger.info(
        "[最適化エージェント] 現行ベースライン PF=%.2f, DD=%.2f%%, trades=%d",
        curr_pf, curr_dd, curr_result["trade_count"],
    )

    # グリッドサーチ
    candidates = []
    total = len(GRID["ema_period"]) * len(GRID["pinbar_ratio"]) * len(GRID["lookback"])
    tested = 0

    for ema in GRID["ema_period"]:
        for ratio in GRID["pinbar_ratio"]:
            for lb in GRID["lookback"]:
                tested += 1
                params = {
                    **FIXED_PARAMS,
                    "ema_period": ema,
                    "pinbar_ratio": ratio,
                    "lookback": lb,
                }

                # インサンプルでバックテスト
                try:
                    df_test = strategy.generate_signals(df_in.copy(), params)
                    result_in = run_backtest(df_test)
                except Exception:
                    continue

                pf_in = result_in["profit_factor"]
                if pf_in == "∞":
                    pf_in = 999.0
                pf_in = float(pf_in)
                dd_in = float(result_in["max_drawdown_pct"])
                trades_in = result_in["trade_count"]

                # フィルタ: PF改善 +0.3 かつ DD悪化なし
                if pf_in < curr_pf + AUTO_APPLY_PF_IMPROVEMENT:
                    continue
                if dd_in < curr_dd:
                    continue

                # アウトオブサンプルで検証
                try:
                    df_test_out = strategy.generate_signals(df_out.copy(), params)
                    result_out = run_backtest(df_test_out)
                except Exception:
                    continue

                pf_out = result_out["profit_factor"]
                if pf_out == "∞":
                    pf_out = 999.0
                pf_out = float(pf_out)
                dd_out = float(result_out["max_drawdown_pct"])
                trades_out = result_out["trade_count"]

                # アウトオブサンプルでも合格ライン超え
                oos_pass = (
                    pf_out >= PASS_CRITERIA["profit_factor"]
                    and dd_out >= PASS_CRITERIA["max_drawdown_pct"]
                    and result_out["win_rate"] >= PASS_CRITERIA["win_rate"]
                )

                candidates.append({
                    "params": {"ema_period": ema, "pinbar_ratio": ratio, "lookback": lb},
                    "in_sample": {
                        "pf": round(pf_in, 2),
                        "dd": round(dd_in, 2),
                        "win_rate": result_in["win_rate"],
                        "trades": trades_in,
                    },
                    "out_of_sample": {
                        "pf": round(pf_out, 2),
                        "dd": round(dd_out, 2),
                        "win_rate": result_out["win_rate"],
                        "trades": trades_out,
                    },
                    "oos_pass": oos_pass,
                    "total_trades": trades_in + trades_out,
                })

    # PF降順でソート
    candidates.sort(key=lambda c: c["in_sample"]["pf"], reverse=True)

    logger.info(
        "[最適化エージェント] 完了 — %d/%d 設定テスト、候補 %d 件",
        tested, total, len(candidates),
    )
    return candidates


# =====================================================================
#  更新エージェント
# =====================================================================

def run_update_agent(candidates: list[dict], current_result: dict) -> dict:
    """最適化候補をCLAUDE.mdの自動適用5条件で評価する。

    自動適用条件:
      1. PF が現行設定より +0.3 以上改善
      2. 最大DD が現行設定より悪化していない
      3. サンプル数が50以上
      4. アウトオブサンプルでも合格ライン超え
      5. changelog.md に変更内容を記録済み

    Returns: {"action": "applied"/"proposed"/"none", ...}
    """
    logger.info("[更新エージェント] 開始 — 候補 %d 件", len(candidates))

    curr_pf = current_result.get("curr_pf", 0)
    curr_dd = current_result.get("curr_dd", 0)

    if not candidates:
        logger.info("[更新エージェント] 候補なし — 変更なし")
        return {"action": "none", "reason": "候補なし"}

    for cand in candidates:
        params = cand["params"]
        is_pf = cand["in_sample"]
        oos = cand["out_of_sample"]

        # 条件1: PF +0.3 以上改善
        if is_pf["pf"] < curr_pf + AUTO_APPLY_PF_IMPROVEMENT:
            continue

        # 条件2: DD悪化なし
        if is_pf["dd"] < curr_dd:
            continue

        # 条件3: サンプル数50以上
        if cand["total_trades"] < AUTO_APPLY_MIN_SAMPLE:
            logger.info(
                "[更新エージェント] サンプル不足 (%d < 50) — 提案のみ: %s",
                cand["total_trades"], params,
            )
            return {
                "action": "proposed",
                "reason": f"サンプル数不足 ({cand['total_trades']} < 50)",
                "candidate": cand,
            }

        # 条件4: OOSでも合格ライン超え
        if not cand["oos_pass"]:
            logger.info(
                "[更新エージェント] OOS不合格 — 提案のみ: %s", params,
            )
            return {
                "action": "proposed",
                "reason": "アウトオブサンプルで合格ライン未達",
                "candidate": cand,
            }

        # 全条件クリア → 条件5: changelog記録して自動適用
        _update_strategy_defaults(params)
        _append_changelog(params, is_pf, oos, curr_pf, curr_dd)

        logger.info(
            "[更新エージェント] 自動適用完了: EMA=%d, ヒゲ比=%.1f, LB=%d",
            params["ema_period"], params["pinbar_ratio"], params["lookback"],
        )
        return {
            "action": "applied",
            "candidate": cand,
        }

    # 全候補が条件を満たさなかった場合、最良候補を提案
    best = candidates[0]
    logger.info("[更新エージェント] 自動適用条件未達 — 最良候補を提案: %s", best["params"])
    return {
        "action": "proposed",
        "reason": "自動適用条件をすべて満たす候補なし",
        "candidate": best,
    }


# =====================================================================
#  オーケストレーター
# =====================================================================

async def run_orchestrator(
    symbol: str = "BTC",
    granularity: str = "30m",
    days: int = 90,
) -> dict:
    """3エージェントを実行し結果を統合する。"""
    logger.info("=== オーケストレーター起動 ===")
    start = time.time()

    # 検証エージェント + 最適化エージェント を並列実行
    loop = asyncio.get_event_loop()
    verification_task = loop.run_in_executor(None, run_verification_agent)
    optimization_task = run_optimization_agent(symbol, granularity, days)

    verification_report, candidates = await asyncio.gather(
        verification_task, optimization_task
    )

    # 現行設定のPF/DDを取得（更新エージェントに渡す）
    from bitget.client import fetch_ohlcv
    from strategies.ema_pinbar import EMA10PinBarStrategy
    from backtest.engine import run_backtest as bt_run

    end_ts = int(time.time() * 1000)
    start_ts = end_ts - days * 24 * 60 * 60 * 1000
    candles = await fetch_ohlcv(symbol, granularity, start_ts, end_ts)
    curr_pf = 0.0
    curr_dd = 0.0
    if candles:
        df_curr = pd.DataFrame(candles)
        strat = EMA10PinBarStrategy()
        df_curr = strat.generate_signals(df_curr, {**FIXED_PARAMS, **CURRENT_BEST})
        curr_res = bt_run(df_curr)
        curr_pf = float(curr_res["profit_factor"]) if curr_res["profit_factor"] != "∞" else 999.0
        curr_dd = float(curr_res["max_drawdown_pct"])

    # 更新エージェント
    update_result = run_update_agent(
        candidates,
        {"curr_pf": curr_pf, "curr_dd": curr_dd},
    )

    elapsed = round(time.time() - start, 1)
    result = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "elapsed_sec": elapsed,
        "verification": verification_report,
        "optimization": {
            "candidates_found": len(candidates),
            "top_candidates": candidates[:5],
        },
        "update": update_result,
    }

    logger.info("=== オーケストレーター完了 (%.1f秒) ===", elapsed)
    return result


# =====================================================================
#  ヘルパー
# =====================================================================

def _save_report(report: dict) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False, default=str)


def _update_strategy_defaults(params: dict) -> None:
    """strategies/ema_pinbar.py の params_schema デフォルト値を書き換える。"""
    content = STRATEGY_FILE.read_text(encoding="utf-8")

    replacements = {
        "ema_period": ('"default": ', ", int"),
        "pinbar_ratio": ('"default": ', ", float"),
        "lookback": ('"default": ', ", int"),
    }

    lines = content.split("\n")
    new_lines = []
    in_param_block = None

    for line in lines:
        # パラメータブロックの検出
        for pname in replacements:
            if f'"name": "{pname}"' in line:
                in_param_block = pname
                break

        if in_param_block and '"default":' in line:
            pname = in_param_block
            val = params[pname]
            # default値の行を置換
            indent = line[: len(line) - len(line.lstrip())]
            line = f'{indent}"default": {val},'
            in_param_block = None

        new_lines.append(line)

    STRATEGY_FILE.write_text("\n".join(new_lines), encoding="utf-8")
    logger.info("ema_pinbar.py デフォルト値更新: %s", params)


def _append_changelog(params: dict, is_pf: dict, oos: dict,
                       prev_pf: float, prev_dd: float) -> None:
    """data/changelog.md に変更内容を追記する。"""
    DATA_DIR.mkdir(exist_ok=True)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    entry = f"""
## {now}

**自動適用** — オーケストレーターにより更新

| 項目 | 旧 | 新 |
|------|----|----|
| EMA期間 | {CURRENT_BEST['ema_period']} | {params['ema_period']} |
| ヒゲ/実体比率 | {CURRENT_BEST['pinbar_ratio']} | {params['pinbar_ratio']} |
| ルックバック | {CURRENT_BEST['lookback']} | {params['lookback']} |

**インサンプル**: PF={is_pf['pf']} / DD={is_pf['dd']}% / WR={is_pf['win_rate']}% / trades={is_pf['trades']}
**アウトオブサンプル**: PF={oos['pf']} / DD={oos['dd']}% / WR={oos['win_rate']}% / trades={oos['trades']}
**旧ベースライン**: PF={prev_pf:.2f} / DD={prev_dd:.2f}%
"""
    mode = "a" if CHANGELOG_FILE.exists() else "w"
    with open(CHANGELOG_FILE, mode, encoding="utf-8") as f:
        if mode == "w":
            f.write("# パラメータ変更履歴\n")
        f.write(entry)

    logger.info("changelog.md に変更内容を記録")

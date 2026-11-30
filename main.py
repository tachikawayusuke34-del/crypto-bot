from html import escape
import json
import logging
import time
from datetime import datetime, timezone
from contextlib import asynccontextmanager
from pathlib import Path

import pandas as pd
from fastapi import FastAPI, Request, Form
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from db import init_db
from bitget.client import CandleFetchError, fetch_ohlcv, fetch_funding_rate
from strategies.ma_cross import MACrossStrategy
from strategies.rsi_reversal import RSIReversalStrategy
from strategies.bollinger import BollingerStrategy
from strategies.funding_rate import FundingRateStrategy
from strategies.head_and_shoulders import HeadAndShouldersShortStrategy, InverseHeadAndShouldersLongStrategy
from strategies.ema_pinbar import EMA10PinBarStrategy
from backtest.engine import run_backtest
from bot.webhook import router as webhook_router
from bot.orchestrator import run_orchestrator, REPORT_FILE
from bot.demo_trader import get_current_price, get_fund_status, DEFAULT_LEVERAGE, MAX_RISK_PER_TRADE
from analysis.router import router as analysis_router
from auth import router as auth_router, auth_middleware

# Strategy registry
STRATEGIES = {
    s.name: s for s in [
        MACrossStrategy(),
        RSIReversalStrategy(),
        BollingerStrategy(),
        FundingRateStrategy(),
        HeadAndShouldersShortStrategy(),
        InverseHeadAndShouldersLongStrategy(),
        EMA10PinBarStrategy(),
    ]
}


# --- ロギング設定 (bot.log) ---
_log_dir = Path(__file__).resolve().parent / "logs"
_log_dir.mkdir(exist_ok=True)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(_log_dir / "bot.log", encoding="utf-8"),
        logging.StreamHandler(),
    ],
)


async def _limit_order_checker():
    """バックグラウンドで30秒ごとに指値注文の約定をチェック"""
    import asyncio
    from analysis.limit_orders import check_and_fill_orders
    while True:
        await asyncio.sleep(30)
        try:
            await asyncio.get_event_loop().run_in_executor(None, check_and_fill_orders)
        except Exception as e:
            logging.getLogger("analysis").debug(f"約定チェックエラー: {e}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    import asyncio
    task = asyncio.create_task(_limit_order_checker())
    yield
    task.cancel()


app = FastAPI(lifespan=lifespan)
# 認証: 公開パス以外はログイン必須 (auth.py)
app.middleware("http")(auth_middleware)
app.include_router(auth_router)
app.include_router(webhook_router)
app.include_router(analysis_router)


# Service Worker をルートスコープで配信 (PWA要件)
@app.get("/sw.js")
async def service_worker():
    from fastapi.responses import FileResponse
    return FileResponse("static/sw.js", media_type="application/javascript",
                        headers={"Service-Worker-Allowed": "/"})


app.mount("/static", StaticFiles(directory="static"), name="static")


# --- Agent endpoints ---
@app.post("/api/agent/run")
async def agent_run(request: Request):
    """オーケストレーターを起動する。"""
    body = {}
    try:
        body = await request.json()
    except Exception:
        pass
    symbol = body.get("symbol", "BTC")
    granularity = body.get("granularity", "30m")
    days = body.get("days", 90)
    result = await run_orchestrator(symbol, granularity, days)
    # HTMX からのリクエストには HTML スニペットを返す
    if request.headers.get("HX-Request"):
        update = result.get("update", {})
        action = update.get("action", "none")
        cands = result.get("optimization", {}).get("candidates_found", 0)
        elapsed = result.get("elapsed_sec", 0)
        return HTMLResponse(
            f'<p style="color:var(--pico-primary);">'
            f'完了 ({elapsed}秒) — 候補{cands}件 / 判定: {action}</p>'
        )
    return result


@app.get("/api/agent/report")
async def agent_report():
    """最新の report.json を返す。"""
    if REPORT_FILE.exists():
        return json.loads(REPORT_FILE.read_text(encoding="utf-8"))
    return {"error": "レポート未生成"}


templates = Jinja2Templates(directory="templates")

_data_dir = Path(__file__).resolve().parent / "data"


@app.get("/bot", response_class=HTMLResponse)
async def bot_dashboard(request: Request):
    return templates.TemplateResponse("bot.html", {"request": request})


@app.get("/api/bot/chart/{symbol}")
async def bot_chart_data(symbol: str, days: int = 7):
    """ダッシュボード用チャートデータ（OHLCV + トレードマーカー）を返す。"""
    import csv as _csv

    end_ts = int(time.time() * 1000)
    start_ts = end_ts - days * 24 * 60 * 60 * 1000

    # ローソク足取得
    candles_raw = await fetch_ohlcv(symbol, "30m", start_ts, end_ts)
    candles = []
    if candles_raw:
        for c in candles_raw:
            candles.append({
                "time": int(c["ts"]) // 1000,
                "open": c["open"],
                "high": c["high"],
                "low": c["low"],
                "close": c["close"],
            })

    # トレード履歴からマーカー生成
    markers = []
    trades_file = _data_dir / "trades.csv"
    try:
        with open(trades_file, "r") as f:
            for row in _csv.DictReader(f):
                if row.get("symbol", "") != symbol:
                    continue
                ts = int(row["timestamp"])
                # 期間外はスキップ
                if ts * 1000 < start_ts:
                    continue
                side = row.get("side", "")
                reason = row.get("reason", "")
                strategy = row.get("strategy", "")
                pnl = float(row.get("pnl_pct", 0))
                entry_price = float(row.get("entry", 0))
                exit_price = float(row.get("exit", 0))
                label = f"{'P' if strategy == 'pinbar' else 'AI'}"

                # エントリーマーカー（opened_atは不明なので、entryの近い足で推定）
                # 決済マーカー
                if "TP" in reason:
                    markers.append({
                        "time": ts,
                        "position": "aboveBar" if side == "long" else "belowBar",
                        "color": "#22c55e",
                        "shape": "arrowDown" if side == "long" else "arrowUp",
                        "text": f"{label} TP {pnl:+.1f}%",
                    })
                elif "SL" in reason:
                    markers.append({
                        "time": ts,
                        "position": "aboveBar" if side == "long" else "belowBar",
                        "color": "#ef4444",
                        "shape": "arrowDown" if side == "long" else "arrowUp",
                        "text": f"{label} SL {pnl:+.1f}%",
                    })
    except FileNotFoundError:
        pass

    # 現在のポジション（エントリーマーカー + ラインデータ）
    positions_file = _data_dir / "positions.json"
    lines = []
    try:
        raw = json.loads(positions_file.read_text(encoding="utf-8"))
        for key, pos in raw.items():
            if pos is None:
                continue
            pos_symbol = pos.get("symbol", key.split("_")[0])
            if pos_symbol != symbol:
                continue
            strategy = pos.get("strategy", "pinbar")
            label = "P" if strategy == "pinbar" else "AI"
            opened_at = pos.get("opened_at", 0)

            # エントリーマーカー
            markers.append({
                "time": opened_at,
                "position": "belowBar" if pos["side"] == "long" else "aboveBar",
                "color": "#3b82f6" if strategy == "pinbar" else "#a855f7",
                "shape": "arrowUp" if pos["side"] == "long" else "arrowDown",
                "text": f"{label} {'L' if pos['side'] == 'long' else 'S'} ENTRY",
            })

            # TP/SL/Entryの水平線
            lines.append({"price": pos["entry"], "color": "#3b82f6" if strategy == "pinbar" else "#a855f7", "label": f"{label} Entry", "style": 0})
            lines.append({"price": pos["tp"], "color": "#22c55e", "label": f"{label} TP", "style": 2})
            lines.append({"price": pos["sl"], "color": "#ef4444", "label": f"{label} SL", "style": 2})
    except (FileNotFoundError, json.JSONDecodeError):
        pass

    markers.sort(key=lambda x: x["time"])

    return {"candles": candles, "markers": markers, "lines": lines}


@app.get("/api/bot/status")
async def bot_status_json():
    """positions / trades / status をまとめて返す JSON API。"""
    return await _gather_dashboard_data()


@app.get("/api/bot/status-html", response_class=HTMLResponse)
async def bot_status_html(request: Request):
    """ダッシュボード用 HTMX パーシャル。"""
    data = await _gather_dashboard_data()
    return templates.TemplateResponse("partials/dashboard.html", {
        "request": request,
        **data,
    })


async def _gather_dashboard_data() -> dict:
    import csv, subprocess

    # --- fund.json ---
    fund = get_fund_status()

    # --- positions.json ---
    positions_file = _data_dir / "positions.json"
    positions = []
    try:
        raw = json.loads(positions_file.read_text(encoding="utf-8"))
        for key, pos in raw.items():
            if pos is None:
                continue
            symbol = pos.get("symbol", key.split("_")[0])
            strategy = pos.get("strategy", "pinbar")
            leverage = pos.get("leverage", DEFAULT_LEVERAGE)
            price = await get_current_price(symbol)
            entry = pos["entry"]
            if pos["side"] == "long":
                upnl = (price - entry) / entry * 100 if price else 0
            else:
                upnl = (entry - price) / entry * 100 if price else 0
            # USDT換算の含み損益
            position_size = fund["balance"] * MAX_RISK_PER_TRADE * leverage
            upnl_usdt = round(position_size * (upnl / 100), 2)
            positions.append({
                "symbol": symbol,
                "side": pos["side"],
                "entry": entry,
                "tp": pos["tp"],
                "sl": pos["sl"],
                "current_price": price or 0,
                "unrealized_pnl": round(upnl, 2),
                "unrealized_pnl_usdt": upnl_usdt,
                "strategy": strategy,
                "leverage": leverage,
            })
    except (FileNotFoundError, json.JSONDecodeError):
        pass

    # --- trades.csv (直近10件) ---
    trades_file = _data_dir / "trades.csv"
    trades = []
    try:
        with open(trades_file, "r") as f:
            rows = list(csv.DictReader(f))
        for row in rows[-10:]:
            try:
                ts = int(row["timestamp"])
                trades.append({
                    "ts_str": datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%m-%d %H:%M"),
                    "symbol": row["symbol"],
                    "side": row["side"],
                    "entry": float(row["entry"]),
                    "exit": float(row["exit"]),
                    "pnl_pct": float(row["pnl_pct"]),
                    "pnl_usdt": float(row.get("pnl_usdt", 0)),
                    "reason": row["reason"],
                    "strategy": row.get("strategy", ""),
                })
            except (ValueError, KeyError):
                continue
        trades.reverse()
    except FileNotFoundError:
        pass

    # --- 本日損益 ---
    today_start = int(datetime.now(timezone.utc).replace(
        hour=0, minute=0, second=0, microsecond=0,
    ).timestamp())
    today_pnl = 0.0
    try:
        with open(trades_file, "r") as f:
            for row in csv.DictReader(f):
                try:
                    if int(row["timestamp"]) >= today_start:
                        today_pnl += float(row["pnl_pct"])
                except (ValueError, KeyError):
                    continue
    except FileNotFoundError:
        pass

    # --- scheduler プロセス確認 (コマンドラインに "scheduler" を含むpythonプロセス) ---
    scheduler_running = False
    try:
        result = subprocess.run(
            ["wmic", "process", "where", "name='python.exe'", "get", "CommandLine"],
            capture_output=True, text=True, timeout=5,
        )
        scheduler_running = "scheduler" in result.stdout.lower()
    except Exception:
        pass

    # --- 最終チェック時刻 (bot.logの最終行から) ---
    last_check = None
    log_file = Path(__file__).resolve().parent / "logs" / "bot.log"
    try:
        lines = log_file.read_text(encoding="utf-8").strip().split("\n")
        for line in reversed(lines):
            if "サイクル" in line or "シグナル" in line:
                last_check = line[:19]
                break
    except FileNotFoundError:
        pass

    # --- report.json ---
    report = None
    try:
        report = json.loads(REPORT_FILE.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        pass

    total_trades = 0
    try:
        with open(trades_file, "r") as f:
            total_trades = sum(1 for _ in csv.DictReader(f))
    except FileNotFoundError:
        pass

    return {
        "positions": positions,
        "trades": trades,
        "report": report,
        "fund": fund,
        "status": {
            "scheduler_running": scheduler_running,
            "last_check": last_check,
            "today_pnl": round(today_pnl, 2),
            "total_trades": total_trades,
        },
    }


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    strategy_list = list(STRATEGIES.values())
    default_params = strategy_list[0].params_schema()
    return templates.TemplateResponse("index.html", {
        "request": request,
        "strategies": strategy_list,
        "params": default_params,
    })


@app.get("/api/params", response_class=HTMLResponse)
async def get_params(request: Request, strategy: str):
    strat = STRATEGIES.get(strategy)
    if not strat:
        return HTMLResponse("<p>不明な戦略</p>")
    return templates.TemplateResponse("partials/params.html", {
        "request": request,
        "params": strat.params_schema(),
    })


@app.post("/api/backtest", response_class=HTMLResponse)
async def do_backtest(request: Request):
    form = await request.form()
    symbol = form.get("symbol", "BTC")
    strategy_name = form.get("strategy", "ma_cross")
    granularity = form.get("granularity", "1h")
    days = int(form.get("days", 90))
    capital = float(form.get("capital", 10000))
    leverage = int(form.get("leverage", 1))
    leverage = max(1, min(20, leverage))

    strat = STRATEGIES.get(strategy_name)
    if not strat:
        return HTMLResponse("<p>不明な戦略</p>")

    # Parse strategy params
    params = {}
    for p in strat.params_schema():
        if p["type"] == "bool":
            params[p["name"]] = form.get(f"param_{p['name']}") == "1"
        else:
            val = form.get(f"param_{p['name']}")
            if val is not None:
                if p["type"] == "float":
                    params[p["name"]] = float(val)
                else:
                    params[p["name"]] = int(val)

    # Time range
    end_ts = int(time.time() * 1000)
    start_ts = end_ts - days * 24 * 60 * 60 * 1000

    # Fetch data
    try:
        candles = await fetch_ohlcv(symbol, granularity, start_ts, end_ts)
    except CandleFetchError as e:
        return HTMLResponse(
            "<p>取引所からのデータ取得に失敗しました。少し待って、もう一度実行してください。"
            f"<br><small>{escape(str(e))}</small></p>"
        )
    if not candles:
        return HTMLResponse("<p>データを取得できませんでした</p>")

    df = pd.DataFrame(candles)

    # For funding rate strategy, merge funding rate data
    if strategy_name == "funding_rate":
        rates = await fetch_funding_rate(symbol, start_ts, end_ts)
        if rates:
            fr_df = pd.DataFrame(rates).rename(columns={"rate": "funding_rate"})
            df = pd.merge_asof(
                df.sort_values("ts"),
                fr_df.sort_values("ts"),
                on="ts",
                direction="backward",
            )
            df["funding_rate"] = df["funding_rate"].fillna(0)

    # Generate signals
    df = strat.generate_signals(df, params)

    # Run backtest
    result = run_backtest(df, initial_capital=capital, leverage=leverage)

    # 実際に検証できた期間
    result["data_start"] = datetime.fromtimestamp(candles[0]["ts"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    result["data_end"] = datetime.fromtimestamp(candles[-1]["ts"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    result["data_days"] = round((candles[-1]["ts"] - candles[0]["ts"]) / 86_400_000)
    result["requested_days"] = days

    # Format trade timestamps
    for t in result["trades"]:
        t["ts_str"] = datetime.fromtimestamp(t["ts"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")

    # Build chart data
    chart_data = _build_chart_data(df, result, strategy_name)

    return templates.TemplateResponse("partials/result.html", {
        "request": request,
        "result": result,
        "chart_data": chart_data,
    })


def _build_chart_data(df: pd.DataFrame, result: dict, strategy_name: str) -> dict:
    """Convert df + result to chart-friendly JSON."""
    candles = []
    for _, row in df.iterrows():
        candles.append({
            "time": int(row["ts"]) // 1000,
            "open": row["open"],
            "high": row["high"],
            "low": row["low"],
            "close": row["close"],
        })

    # Overlay indicators
    overlays = []
    overlay_cols = {
        "ma_fast": "短期MA",
        "ma_slow": "長期MA",
        "bb_upper": "BB上限",
        "bb_mid": "BB中央",
        "bb_lower": "BB下限",
        "neckline": "ネックライン",
        "ema10": "EMA10",
    }
    for col, name in overlay_cols.items():
        if col in df.columns:
            data = []
            for _, row in df.iterrows():
                v = row[col]
                if pd.notna(v):
                    data.append({"time": int(row["ts"]) // 1000, "value": float(v)})
            overlays.append({"name": name, "data": data})

    # Markers for trades
    markers = []
    for t in result["trades"]:
        if t["type"] == "LIQUIDATED":
            markers.append({
                "time": t["ts"] // 1000,
                "position": "aboveBar",
                "color": "#dc2626",
                "shape": "circle",
                "text": "LIQUIDATED",
            })
        elif t["type"] == "BUY":
            markers.append({
                "time": t["ts"] // 1000,
                "position": "belowBar",
                "color": "#22c55e",
                "shape": "arrowUp",
                "text": "BUY",
            })
        elif t["type"] == "SHORT":
            markers.append({
                "time": t["ts"] // 1000,
                "position": "aboveBar",
                "color": "#f97316",
                "shape": "arrowDown",
                "text": "SHORT",
            })
        elif "CLOSE SHORT" in t["type"]:
            markers.append({
                "time": t["ts"] // 1000,
                "position": "belowBar",
                "color": "#8b5cf6",
                "shape": "arrowUp",
                "text": f"CLOSE {t.get('pnl_pct', '')}%",
            })
        elif "SELL" in t["type"]:
            markers.append({
                "time": t["ts"] // 1000,
                "position": "aboveBar",
                "color": "#ef4444",
                "shape": "arrowDown",
                "text": f"SELL {t.get('pnl_pct', '')}%",
            })
    markers.sort(key=lambda x: x["time"])

    return {
        "candles": candles,
        "overlays": overlays,
        "markers": markers,
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)

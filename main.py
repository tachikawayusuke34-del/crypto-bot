import time
from datetime import datetime, timezone
from contextlib import asynccontextmanager

import pandas as pd
from fastapi import FastAPI, Request, Form
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from db import init_db
from bitget.client import fetch_ohlcv, fetch_funding_rate
from strategies.ma_cross import MACrossStrategy
from strategies.rsi_reversal import RSIReversalStrategy
from strategies.bollinger import BollingerStrategy
from strategies.funding_rate import FundingRateStrategy
from strategies.head_and_shoulders import HeadAndShouldersShortStrategy, InverseHeadAndShouldersLongStrategy
from backtest.engine import run_backtest

# Strategy registry
STRATEGIES = {
    s.name: s for s in [
        MACrossStrategy(),
        RSIReversalStrategy(),
        BollingerStrategy(),
        FundingRateStrategy(),
        HeadAndShouldersShortStrategy(),
        InverseHeadAndShouldersLongStrategy(),
    ]
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    yield


app = FastAPI(lifespan=lifespan)
app.mount("/static", StaticFiles(directory="static"), name="static")
templates = Jinja2Templates(directory="templates")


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

    strat = STRATEGIES.get(strategy_name)
    if not strat:
        return HTMLResponse("<p>不明な戦略</p>")

    # Parse strategy params
    params = {}
    for p in strat.params_schema():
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
    candles = await fetch_ohlcv(symbol, granularity, start_ts, end_ts)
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
    result = run_backtest(df, initial_capital=capital)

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
        if t["type"] == "BUY":
            markers.append({
                "time": t["ts"] // 1000,
                "position": "belowBar",
                "color": "#22c55e",
                "shape": "arrowUp",
                "text": "BUY",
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
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)

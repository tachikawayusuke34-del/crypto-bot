"""
make_btc_chart.py
position_signals.csv のBTCシグナルをBTCUSDTローソク足チャートにプロット。
出力: data/btc_signals_chart.html
"""
import csv
import json
import sys
import io
from pathlib import Path
from datetime import datetime, timezone, timedelta

import requests

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

ROOT = Path(__file__).resolve().parent
CSV_FILE = ROOT / "data" / "position_signals.csv"
OUT_FILE = ROOT / "data" / "btc_signals_chart.html"

SYMBOL_FILTER = "BTC-USDT-SWAP"


def load_signals():
    opens, closes = [], []
    with open(CSV_FILE, "r", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row["symbol"] != SYMBOL_FILTER:
                continue
            try:
                ts = datetime.strptime(row["timestamp"], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            rec = {
                "timestamp": ts.isoformat(),
                "trader": row["trader"],
                "side": row["side"],
                "price": float(row["entry_price"]) if row["entry_price"] else 0.0,
                "mark": float(row["mark_price"]) if row["mark_price"] else 0.0,
                "leverage": row["leverage"],
                "upl": row["upl"],
            }
            if row["signal"] == "OPEN":
                opens.append(rec)
            elif row["signal"] == "CLOSE":
                closes.append(rec)
    return opens, closes


def fetch_ohlcv():
    """OKX公開APIからBTC-USDT-SWAPの1時間足を取得"""
    url = "https://www.okx.com/api/v5/market/history-candles"
    params = {"instId": "BTC-USDT-SWAP", "bar": "1H", "limit": "300"}
    r = requests.get(url, params=params, timeout=15)
    data = r.json()
    candles = []
    for c in data.get("data", []):
        # [ts, o, h, l, c, vol, volCcy, volCcyQuote, confirm]
        ts_ms = int(c[0])
        dt = datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).replace(tzinfo=None)
        candles.append({
            "t": dt.isoformat(),
            "o": float(c[1]), "h": float(c[2]),
            "l": float(c[3]), "c": float(c[4]),
        })
    candles.sort(key=lambda x: x["t"])
    return candles


def build_html(candles, opens, closes):
    longs = [o for o in opens if o["side"] == "long"]
    shorts = [o for o in opens if o["side"] == "short"]
    close_longs = [o for o in closes if o["side"] == "long"]
    close_shorts = [o for o in closes if o["side"] == "short"]

    data = {
        "candles": candles,
        "longs": longs,
        "shorts": shorts,
        "close_longs": close_longs,
        "close_shorts": close_shorts,
    }

    html = """<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="UTF-8">
<title>BTC-USDT-SWAP シグナル可視化</title>
<script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script>
<style>
  body { font-family: -apple-system, "Segoe UI", sans-serif; margin: 0; padding: 16px; background: #0e1117; color: #e6e6e6; }
  h1 { font-size: 18px; margin: 0 0 8px; }
  .summary { font-size: 13px; color: #aaa; margin-bottom: 12px; }
  #chart { width: 100%; height: 85vh; }
</style>
</head>
<body>
<h1>BTC-USDT-SWAP エリートトレーダー シグナル</h1>
<div class="summary" id="summary"></div>
<div id="chart"></div>
<script>
const DATA = __DATA_JSON__;

const candles = DATA.candles;
const xs = candles.map(c => c.t);

const candleTrace = {
  type: "candlestick",
  x: xs,
  open: candles.map(c => c.o),
  high: candles.map(c => c.h),
  low:  candles.map(c => c.l),
  close:candles.map(c => c.c),
  name: "BTC-USDT-SWAP 1H",
  increasing: { line: { color: "#26a69a" } },
  decreasing: { line: { color: "#ef5350" } },
};

function mkMarker(rows, name, color, symbol, size) {
  return {
    type: "scatter",
    mode: "markers",
    name: name,
    x: rows.map(r => r.timestamp),
    y: rows.map(r => r.price || r.mark),
    marker: { color: color, symbol: symbol, size: size, line: { color: "#000", width: 0.5 } },
    text: rows.map(r => `${r.trader}<br>${r.side} ${r.leverage}x<br>price=${r.price}`),
    hovertemplate: "%{text}<br>%{x}<extra></extra>",
  };
}

const openLongTrace  = mkMarker(DATA.longs,        "OPEN LONG",   "#26a69a", "triangle-up",   12);
const openShortTrace = mkMarker(DATA.shorts,       "OPEN SHORT",  "#ef5350", "triangle-down", 12);
const closeLongTrace = mkMarker(DATA.close_longs,  "CLOSE LONG",  "#80cbc4", "x",             10);
const closeShortTrace= mkMarker(DATA.close_shorts, "CLOSE SHORT", "#ef9a9a", "x",             10);

const layout = {
  paper_bgcolor: "#0e1117",
  plot_bgcolor: "#0e1117",
  font: { color: "#e6e6e6" },
  xaxis: { rangeslider: { visible: false }, gridcolor: "#2a2e39", type: "date" },
  yaxis: { gridcolor: "#2a2e39", title: "Price (USDT)" },
  legend: { orientation: "h", y: 1.08 },
  margin: { l: 60, r: 20, t: 20, b: 40 },
};

Plotly.newPlot("chart",
  [candleTrace, openLongTrace, openShortTrace, closeLongTrace, closeShortTrace],
  layout,
  { responsive: true }
);

document.getElementById("summary").textContent =
  `ローソク足: ${candles.length}本 | OPEN LONG: ${DATA.longs.length} | OPEN SHORT: ${DATA.shorts.length} | CLOSE LONG: ${DATA.close_longs.length} | CLOSE SHORT: ${DATA.close_shorts.length}`;
</script>
</body>
</html>
"""
    return html.replace("__DATA_JSON__", json.dumps(data, ensure_ascii=False))


def main():
    print(f"CSVシグナル読込: {CSV_FILE}")
    opens, closes = load_signals()
    print(f"  OPEN: {len(opens)}件 / CLOSE: {len(closes)}件")

    print("BTC-USDT-SWAP 1H足取得中...")
    candles = fetch_ohlcv()
    print(f"  取得: {len(candles)}本")
    if candles:
        print(f"  期間: {candles[0]['t']} ～ {candles[-1]['t']}")

    html = build_html(candles, opens, closes)
    OUT_FILE.write_text(html, encoding="utf-8")
    print(f"\n出力: {OUT_FILE}")
    print(f"ブラウザで開いてください: file:///{OUT_FILE.as_posix()}")


if __name__ == "__main__":
    main()

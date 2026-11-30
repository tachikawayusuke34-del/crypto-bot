"""
position_monitor.py
エリートトレーダーのリアルタイムポジション定期監視スクリプト

対応:
  - OKX: public-current-subpositions API（ポジション公開トレーダーのみ）
  - 新規ポジション検出時にログ出力＋CSV記録
  - 設定間隔で定期ポーリング

実行方法: py position_monitor.py
停止: Ctrl+C
"""

import sys
import io
import os
import time
import json
import csv
import logging
import requests
from datetime import datetime
from pathlib import Path

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

from dotenv import load_dotenv
load_dotenv()

import single_instance

# ==================== 設定 ====================
# 監視間隔（秒）
POLL_INTERVAL = 300  # 5分

# 監視対象トレーダー（elite_traders CSVから自動読込 or 手動指定）
# OKXのみ公開ポジションAPIが利用可能
WATCH_TRADERS = []

# ファイルパス
DATA_DIR = Path(__file__).resolve().parent / "data"
LOG_DIR = Path(__file__).resolve().parent / "logs"
POSITIONS_LOG = DATA_DIR / "position_signals.csv"
WATCH_LIST_FILE = DATA_DIR / "watchlist.json"
STATE_FILE = DATA_DIR / "monitor_state.json"  # 再起動後に重複記録しないための保存先
LOCK_PORT = 47214
FETCH_FAILED = object()  # 一時的な取得失敗 (非公開とは区別する)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
}

# ==================== ロギング ====================
LOG_DIR.mkdir(exist_ok=True)
DATA_DIR.mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler(LOG_DIR / "monitor.log", encoding="utf-8"),
        logging.StreamHandler(),
    ],
)
logger = logging.getLogger("monitor")


# ==================== ウォッチリスト管理 ====================
def load_watchlist():
    """ウォッチリストをロード（JSONまたはCSVから）"""
    traders = []

    # 1. watchlist.json があればそれを使う
    if WATCH_LIST_FILE.exists():
        with open(WATCH_LIST_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            traders = data.get("traders", [])
            if traders:
                logger.info(f"ウォッチリスト読込: {WATCH_LIST_FILE} ({len(traders)}件)")
                return traders

    # 2. 最新の elite_traders CSV から OKX トレーダーを取得
    csv_files = sorted(DATA_DIR.glob("elite_traders_*.csv"), reverse=True)
    if csv_files:
        latest = csv_files[0]
        logger.info(f"CSVから読込: {latest}")
        with open(latest, "r", encoding="utf-8-sig") as f:
            reader = csv.DictReader(f)
            for row in reader:
                if row["exchange"] == "OKX" and row["trader_id"]:
                    traders.append({
                        "exchange": "OKX",
                        "trader_id": row["trader_id"],
                        "nickname": row["nickname"],
                    })

    if traders:
        # ウォッチリストを保存
        save_watchlist(traders)

    return traders


def save_watchlist(traders):
    """ウォッチリストをJSONに保存"""
    with open(WATCH_LIST_FILE, "w", encoding="utf-8") as f:
        json.dump({"traders": traders, "updated_at": datetime.now().isoformat()}, f,
                  ensure_ascii=False, indent=2)


# ==================== OKX ポジション取得 ====================
def fetch_okx_positions(unique_code):
    """OKXトレーダーの公開ポジションを取得。

    戻り値: ポジションの一覧 / None (非公開) / FETCH_FAILED (今回は取得できず)
    """
    url = "https://www.okx.com/api/v5/copytrading/public-current-subpositions"
    params = {"instType": "SWAP", "uniqueCode": unique_code}

    try:
        resp = requests.get(url, params=params, headers=HEADERS, timeout=10)
        if resp.status_code != 200:
            logger.warning(f"OKX API エラー ({unique_code}): HTTP {resp.status_code}")
            return FETCH_FAILED

        data = resp.json()
        if data.get("code") == "0":
            return data.get("data", [])
        elif data.get("code") == "60004":
            # ポジション非公開トレーダー
            return None
        else:
            logger.warning(f"OKX API エラー ({unique_code}): code {data.get('code')}")
            return FETCH_FAILED
    except Exception as e:
        logger.warning(f"OKX API エラー ({unique_code}): {e}")
        return FETCH_FAILED


def _safe_float(val, default=0.0):
    try:
        return float(val) if val else default
    except (ValueError, TypeError):
        return default


def parse_position(pos, nickname):
    """ポジションデータを統一フォーマットに変換"""
    return {
        "trader": nickname,
        "trader_id": pos.get("uniqueCode", ""),
        "exchange": "OKX",
        "symbol": pos.get("instId", ""),
        "side": pos.get("posSide", ""),
        "leverage": pos.get("lever", ""),
        "size": pos.get("subPos", ""),
        "entry_price": _safe_float(pos.get("openAvgPx")),
        "mark_price": _safe_float(pos.get("markPx")),
        "margin": _safe_float(pos.get("margin")),
        "upl": _safe_float(pos.get("upl")),
        "upl_ratio": _safe_float(pos.get("uplRatio")),
        "open_time": pos.get("openTime", ""),
        "position_id": pos.get("subPosId", ""),
    }


# ==================== シグナル記録 ====================
def log_signal(signal_type, position):
    """新規/決済シグナルをCSVに記録"""
    fieldnames = [
        "timestamp", "signal", "trader", "exchange", "symbol", "side",
        "leverage", "entry_price", "mark_price", "upl", "upl_ratio"
    ]

    file_exists = POSITIONS_LOG.exists()
    with open(POSITIONS_LOG, "a", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_exists:
            writer.writeheader()
        writer.writerow({
            "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "signal": signal_type,
            "trader": position["trader"],
            "exchange": position["exchange"],
            "symbol": position["symbol"],
            "side": position["side"],
            "leverage": position["leverage"],
            "entry_price": position["entry_price"],
            "mark_price": position["mark_price"],
            "upl": round(position["upl"], 2),
            "upl_ratio": round(position["upl_ratio"] * 100, 2),
        })


# ==================== 状態の保存 ====================
def load_state():
    """前回終了時点の保有ポジションを読み込む"""
    if not STATE_FILE.exists():
        return {}
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)["positions"]
    except (OSError, ValueError, KeyError) as e:
        logger.warning(f"前回の状態を読めません。保有中のポジションは新規として記録します: {e}")
        return {}


def save_state(positions):
    """途中で止まっても壊れないように、書き終えてから置き換える"""
    tmp = STATE_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"positions": positions}, f, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


# ==================== メイン監視ループ ====================
class PositionMonitor:
    def __init__(self):
        # {trader_id: {position_id: position_data}} の二重辞書
        self.current_positions = load_state()
        self.poll_count = 0
        self.failed_count = 0  # 直近の巡回で取得に失敗した人数
        self.accessible_traders = set()  # ポジション公開しているトレーダー
        self.inaccessible_traders = set()  # ポジション非公開

    def poll_all(self, traders):
        """全トレーダーのポジションを一巡チェック"""
        self.poll_count += 1
        new_signals = []
        close_signals = []
        self.failed_count = 0

        for t in traders:
            trader_id = t["trader_id"]
            nickname = t["nickname"]

            # 非公開と判明済みのトレーダーは初回以降スキップ（10回に1回再チェック）
            if trader_id in self.inaccessible_traders and self.poll_count % 10 != 0:
                continue

            positions = fetch_okx_positions(trader_id)

            if positions is FETCH_FAILED:
                self.failed_count += 1
                continue  # 前回の状態を残し、次の巡回で確認する

            if positions is None:
                if trader_id not in self.inaccessible_traders:
                    self.inaccessible_traders.add(trader_id)
                continue

            # 初めてアクセス可能と判明
            if trader_id not in self.accessible_traders:
                self.accessible_traders.add(trader_id)
                self.inaccessible_traders.discard(trader_id)
                logger.info(f"  [公開確認] {nickname} ({trader_id[:8]}...)")

            # 現在のポジションIDセット
            new_pos_ids = {p["subPosId"] for p in positions}
            old_pos_ids = set(self.current_positions.get(trader_id, {}).keys())

            # 新規ポジション検出
            for pos in positions:
                pid = pos["subPosId"]
                if pid not in old_pos_ids:
                    parsed = parse_position(pos, nickname)
                    new_signals.append(parsed)
                    log_signal("OPEN", parsed)

            # 決済されたポジション検出
            for pid in old_pos_ids - new_pos_ids:
                old_pos = self.current_positions[trader_id][pid]
                close_signals.append(old_pos)
                log_signal("CLOSE", old_pos)

            # 状態更新
            updated = {p["subPosId"]: parse_position(p, nickname) for p in positions}
            changed = set(updated) != old_pos_ids
            self.current_positions[trader_id] = updated
            if changed:
                save_state(self.current_positions)

            time.sleep(0.2)  # レート制限対策

        return new_signals, close_signals

    def print_status(self):
        """現在の監視状態を表示"""
        total_pos = sum(len(v) for v in self.current_positions.values())
        traders_with_pos = sum(1 for v in self.current_positions.values() if v)
        logger.info(
            f"  状態: 公開={len(self.accessible_traders)}人 / "
            f"非公開={len(self.inaccessible_traders)}人 / "
            f"保有ポジション={total_pos}件 ({traders_with_pos}人) / "
            f"取得失敗={self.failed_count}人"
        )

    def print_positions(self):
        """現在の全ポジションを表示"""
        for trader_id, positions in self.current_positions.items():
            if not positions:
                continue
            for pid, pos in positions.items():
                upl_pct = pos["upl_ratio"] * 100
                direction = "LONG" if pos["side"] == "long" else "SHORT"
                upl_str = f"+{pos['upl']:.0f}" if pos["upl"] >= 0 else f"{pos['upl']:.0f}"
                logger.info(
                    f"  {pos['trader']:<20} {pos['symbol']:<16} "
                    f"{direction:<6} {pos['leverage']}x  "
                    f"entry={pos['entry_price']:.4f}  mark={pos['mark_price']:.4f}  "
                    f"UPL={upl_str} ({upl_pct:+.1f}%)"
                )


def main():
    lock = single_instance.acquire(LOCK_PORT)
    if lock is None:
        logger.error("すでに起動しています。この画面は閉じてください。")
        return

    logger.info("=" * 60)
    logger.info("  エリートトレーダー ポジション監視 v1")
    logger.info(f"  監視間隔: {POLL_INTERVAL}秒（{POLL_INTERVAL//60}分）")
    logger.info("=" * 60)

    # ウォッチリスト読み込み
    traders = WATCH_TRADERS if WATCH_TRADERS else load_watchlist()
    if not traders:
        logger.error("監視対象トレーダーが見つかりません。")
        logger.error("先に trader_finder.py を実行してCSVを生成してください。")
        return

    okx_traders = [t for t in traders if t["exchange"] == "OKX"]
    logger.info(f"監視対象: OKX {len(okx_traders)}人")

    monitor = PositionMonitor()

    # 初回スキャン
    logger.info("\n--- 初回スキャン開始 ---")
    new_sigs, _ = monitor.poll_all(okx_traders)
    monitor.print_status()
    if new_sigs:
        logger.info(f"\n  現在のオープンポジション:")
        monitor.print_positions()
    logger.info(f"\nシグナル記録先: {POSITIONS_LOG}")
    logger.info(f"Ctrl+C で停止\n")

    # 定期監視ループ
    try:
        while True:
            time.sleep(POLL_INTERVAL)
            ts = datetime.now().strftime("%H:%M:%S")
            logger.info(f"\n--- ポーリング #{monitor.poll_count + 1} ({ts}) ---")

            try:
                new_sigs, close_sigs = monitor.poll_all(okx_traders)
            except OSError as e:
                # CSVを表計算ソフトで開いている場合など。次の巡回でもう一度記録する
                logger.error(f"記録に失敗しました: {e}")
                continue

            # 新規ポジション通知
            for sig in new_sigs:
                direction = "LONG" if sig["side"] == "long" else "SHORT"
                logger.info(
                    f"  ** 新規 ** {sig['trader']} → {sig['symbol']} "
                    f"{direction} {sig['leverage']}x @ {sig['entry_price']}"
                )

            # 決済通知
            for sig in close_sigs:
                direction = "LONG" if sig["side"] == "long" else "SHORT"
                upl_str = f"+{sig['upl']:.0f}" if sig["upl"] >= 0 else f"{sig['upl']:.0f}"
                logger.info(
                    f"  ** 決済 ** {sig['trader']} → {sig['symbol']} "
                    f"{direction} UPL={upl_str} USDT"
                )

            if not new_sigs and not close_sigs:
                monitor.print_status()

    except KeyboardInterrupt:
        logger.info("\n監視を停止しました。")


if __name__ == "__main__":
    main()

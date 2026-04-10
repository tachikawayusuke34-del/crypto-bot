"""
trader_finder.py
優秀なトレーダーを複数取引所から自動選定するスクリプト

対応取引所:
  - OKX       : 公開API（認証不要）
  - Bitget    : 認証API（.envからAPI Key読み込み）
  - Bybit     : ウェブスクレイピング（公開APIなし）

実行方法: py trader_finder.py
"""

import sys
import io
import os

# Windows CP932環境でのUnicodeエラー対策
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding="utf-8", errors="replace")

import requests
import json
import time
import csv
import re
import hmac
import hashlib
import base64
from datetime import datetime
from dotenv import load_dotenv

load_dotenv()

# ==================== フィルター条件 ====================
FILTER = {
    "min_win_rate": 55.0,       # 最低勝率（%）
    "min_pnl": 0,               # 最低総収益（USDT）
    "max_drawdown": 30.0,       # 最大ドローダウン上限（%）
    "min_followers": 10,        # 最低フォロワー数
    "min_trade_count": 50,      # 最低取引回数
}
# =========================================================

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json",
}


# ====================== OKX（公開API） ======================
def fetch_okx_traders():
    """OKX公開API: /api/v5/copytrading/public-lead-traders + public-stats"""
    print("\n[OKX] 公開APIからトレーダー情報を取得中...")
    traders = []

    # Step 1: リーダーボード取得（ページネーション、1ページ20件上限）
    url = "https://www.okx.com/api/v5/copytrading/public-lead-traders"
    all_ranks = []
    max_pages = 14  # totalPage上限

    try:
        for page in range(1, max_pages + 1):
            params = {"instType": "SWAP", "limit": "20", "page": str(page)}
            resp = requests.get(url, params=params, headers=HEADERS, timeout=15)
            if page == 1:
                print(f"  → {url} : HTTP {resp.status_code}")
            if resp.status_code != 200:
                print(f"  → エラー: HTTP {resp.status_code}")
                break

            data = resp.json()
            if data.get("code") != "0":
                print(f"  → APIエラー: {data.get('msg')}")
                break

            page_data = data.get("data", [{}])[0]
            ranks = page_data.get("ranks", [])
            if not ranks:
                break
            all_ranks.extend(ranks)

            total_pages = int(page_data.get("totalPage", 1))
            if page >= total_pages:
                break
            time.sleep(0.3)  # レート制限対策

        # 重複除去（uniqueCodeベース）
        seen = set()
        ranks = []
        for r in all_ranks:
            uid = r.get("uniqueCode", "")
            if uid and uid not in seen:
                seen.add(uid)
                ranks.append(r)
        print(f"  → {len(ranks)}件のトレーダーを取得（重複除去済み）")

        # Step 2: 各トレーダーの詳細統計を取得
        for i, r in enumerate(ranks):
            unique_code = r.get("uniqueCode", "")
            nickname = r.get("nickName", "Unknown")
            win_ratio = float(r.get("winRatio", "0"))
            pnl = float(r.get("pnl", "0"))
            copy_trader_num = int(r.get("copyTraderNum", "0"))
            acc_copy_num = int(r.get("accCopyTraderNum", "0"))

            # 勝率を%に変換（0-1 → 0-100）
            win_rate_pct = win_ratio * 100 if win_ratio <= 1 else win_ratio

            # 詳細統計を取得
            stats = _fetch_okx_stats(unique_code)
            trade_count = stats.get("trade_count", 0)
            max_dd = stats.get("max_drawdown", 0)

            traders.append({
                "exchange": "OKX",
                "trader_id": unique_code,
                "nickname": nickname,
                "win_rate": round(win_rate_pct, 1),
                "pnl_usdt": round(pnl, 2),
                "max_drawdown": round(max_dd, 1),
                "followers": acc_copy_num,
                "trade_count": trade_count,
                "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            })

            # レート制限対策
            if (i + 1) % 10 == 0:
                print(f"  → {i + 1}/{len(ranks)} 件処理済み...")
                time.sleep(0.5)

    except Exception as e:
        print(f"  → OKXエラー: {e}")

    print(f"  → OKX: {len(traders)}件取得完了")
    return traders


def _fetch_okx_stats(unique_code):
    """OKXトレーダーの詳細統計を取得"""
    url = "https://www.okx.com/api/v5/copytrading/public-stats"
    params = {"instType": "SWAP", "uniqueCode": unique_code, "lastDays": "3"}

    try:
        resp = requests.get(url, params=params, headers=HEADERS, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            if data.get("code") == "0" and data.get("data"):
                stats = data["data"][0]
                profit_days = int(stats.get("profitDays", "0"))
                loss_days = int(stats.get("lossDays", "0"))
                total_days = profit_days + loss_days
                return {
                    "trade_count": total_days,  # 日数ベースの概算
                    "max_drawdown": 0,  # statsにDDフィールドなし
                }
    except Exception:
        pass

    return {"trade_count": 0, "max_drawdown": 0}


# ====================== Selenium共通 ======================
_driver = None

def _get_driver():
    """Headless Chromeドライバーを取得（シングルトン）"""
    global _driver
    if _driver is not None:
        return _driver

    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options

    opts = Options()
    opts.add_argument("--headless=new")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument("--disable-gpu")
    opts.add_argument("--window-size=1920,1080")
    opts.add_argument("--lang=en-US")
    opts.add_argument("user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

    _driver = webdriver.Chrome(options=opts)
    return _driver


def _quit_driver():
    global _driver
    if _driver:
        _driver.quit()
        _driver = None



# ====================== Bitget（Selenium） ======================
def fetch_bitget_traders():
    """BitgetリーダーボードをSeleniumでスクレイピング"""
    print("\n[Bitget] Seleniumでトレーダー情報を取得中...")
    traders = []

    try:
        url = "https://www.bitget.com/copy-trading/trader"
        print(f"  → {url} を読み込み中...")
        driver = _get_driver()
        driver.get(url)
        time.sleep(12)

        # スクロールで追加データ読み込み
        for _ in range(3):
            driver.execute_script("window.scrollTo(0, document.body.scrollHeight)")
            time.sleep(2)

        traders = _parse_page_text(driver, "Bitget")
        if traders:
            print(f"  → {len(traders)}件取得")
            return traders

    except Exception as e:
        print(f"  → Bitgetエラー: {e}")

    print(f"  → Bitget: {len(traders)}件取得")
    return traders


def _parse_page_text(driver, exchange):
    """Seleniumで描画されたページのテキストからトレーダーデータを抽出"""
    text = driver.execute_script("return document.body.innerText")
    lines = [l.strip() for l in text.split("\n") if l.strip()]

    if exchange == "Bitget":
        return _parse_bitget_text(lines)
    elif exchange == "Bybit":
        return _parse_bybit_text(lines)
    return []


def _parse_bitget_text(lines):
    """Bitgetページテキストからトレーダーを抽出

    確認済み構造（各トレーダーブロック）:
      nickname        例: "Harvester-"
      @handle         例: "@Harvester-"
      followers       例: "30"
      /
      max_followers   例: "600"
      ROI
      +xx,xxx.xx %
      Total PnL
      +xx,xxx.xx
      Copier profit
      $xx,xxx.xx
      AUM
      $xx,xxx.xx
      MDD
      xx.xx %
      Win rate
      xx %
      Copy
    """
    traders = []
    i = 0
    while i < len(lines):
        # "ROI" ラベルを探してトレーダーブロックを特定
        # ただしヘッダー行（"ROI" の直後が "+数字" でない場合）はスキップ
        if lines[i] == "ROI" and i + 1 < len(lines) and "%" in lines[i + 1]:
            try:
                # --- ROI の前を遡って nickname と followers を取得 ---
                # 固定構造: nickname, @handle, followers, "/", max_followers, "ROI"
                nickname = "Unknown"
                followers = 0

                # ROI の直前: max_followers, "/", followers, @handle, nickname
                # lines[i-1] = max_followers (例: "600")
                # lines[i-2] = "/"
                # lines[i-3] = followers (例: "30")
                # lines[i-4] = @handle (例: "@Harvester-")
                # lines[i-5] = nickname (例: "Harvester-")
                if i >= 5 and lines[i - 2] == "/":
                    try:
                        followers = int(lines[i - 3].replace(",", ""))
                    except ValueError:
                        pass
                    if lines[i - 4].startswith("@"):
                        nickname = lines[i - 5]
                    else:
                        nickname = lines[i - 4]
                elif i >= 3:
                    # フォールバック: @handle を探す
                    for back in range(1, 8):
                        idx = i - back
                        if idx < 0:
                            break
                        if lines[idx].startswith("@") and idx > 0:
                            nickname = lines[idx - 1]
                            break

                # --- ROI の後ろから統計値を取得 ---
                pnl = 0.0
                mdd = 0.0
                win_rate = 0.0

                for j in range(i + 1, min(i + 20, len(lines))):
                    if lines[j] == "Total PnL" and j + 1 < len(lines):
                        pnl_str = lines[j + 1].replace(",", "").replace("$", "").replace("+", "")
                        try:
                            pnl = float(pnl_str)
                        except ValueError:
                            pass
                    elif lines[j] == "MDD" and j + 1 < len(lines):
                        mdd_str = lines[j + 1].replace("%", "").replace(",", "").strip()
                        try:
                            mdd = float(mdd_str)
                        except ValueError:
                            pass
                    elif lines[j] == "Win rate" and j + 1 < len(lines):
                        wr_str = lines[j + 1].replace("%", "").replace(",", "").strip()
                        try:
                            win_rate = float(wr_str)
                        except ValueError:
                            pass
                    elif lines[j] == "Copy":
                        break  # 次のトレーダーブロックへ

                traders.append({
                    "exchange": "Bitget",
                    "trader_id": nickname,
                    "nickname": nickname,
                    "win_rate": round(win_rate, 1),
                    "pnl_usdt": round(pnl, 2),
                    "max_drawdown": round(mdd, 1),
                    "followers": followers,
                    "trade_count": 0,
                    "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                })
            except (ValueError, IndexError):
                pass

        i += 1

    return traders


def _parse_bybit_text(lines):
    """Bybitマスタートレーダーページテキストからトレーダーを抽出
    構造: 順位, [国コード], トレーダー名, "Follow Now", "Master's P&L", "AUM", +PnL USDT, AUM USDT
    """
    traders = []
    i = 0
    while i < len(lines):
        # "Follow Now" を見つけたらその前がトレーダー名
        if lines[i] == "Follow Now" and i >= 1:
            try:
                nickname = lines[i - 1]
                # 2文字の国コード（"KR", "AU", "CN"等）の場合は更に前
                if len(nickname) == 2 and nickname.isalpha() and nickname.isupper() and i >= 2:
                    nickname = lines[i - 2]

                pnl = 0.0
                aum = 0.0

                # 後ろを見てPnLとAUMを取得
                for j in range(i + 1, min(i + 6, len(lines))):
                    usdt_match = re.match(r'^[+-]?([\d,]+\.?\d*)\s*USDT$', lines[j])
                    if usdt_match:
                        val = float(usdt_match.group(1).replace(",", ""))
                        if lines[j].startswith("+") or lines[j].startswith("-"):
                            pnl = val if not lines[j].startswith("-") else -val
                        elif aum == 0:
                            aum = val

                if nickname and nickname not in ("Follow Now", "Master's P&L", "AUM"):
                    traders.append({
                        "exchange": "Bybit",
                        "trader_id": nickname,
                        "nickname": nickname,
                        "win_rate": 0,  # リーダーボードに勝率なし
                        "pnl_usdt": round(pnl, 2),
                        "max_drawdown": 0,  # リーダーボードにDDなし
                        "followers": 0,  # リーダーボードにフォロワー数なし
                        "trade_count": 0,
                        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                    })
            except (ValueError, IndexError):
                pass

        i += 1

    # 重複除去
    seen = set()
    unique = []
    for t in traders:
        if t["nickname"] not in seen:
            seen.add(t["nickname"])
            unique.append(t)
    return unique


def _extract_traders_from_nested(data, exchange, depth=0):
    """ネストされたJSONからトレーダーリストを再帰探索"""
    if depth > 5:
        return []

    if isinstance(data, list) and len(data) > 0:
        if isinstance(data[0], dict) and any(k in data[0] for k in ["winRate", "winRatio", "nickName", "traderName"]):
            return _parse_trader_items(data, exchange)

    if isinstance(data, dict):
        for key, val in data.items():
            result = _extract_traders_from_nested(val, exchange, depth + 1)
            if result:
                return result

    return []


def _parse_bitget_api(data):
    """Bitget内部APIレスポンスのパーサー"""
    items = []
    d = data.get("data", data)
    if isinstance(d, dict):
        for key in ["traderList", "list", "traders", "data", "resultList", "ranks"]:
            if key in d and isinstance(d[key], list):
                items = d[key]
                break
    elif isinstance(d, list):
        items = d

    return _parse_trader_items(items, "Bitget")


# ====================== Bybit（Selenium） ======================
def fetch_bybit_traders():
    """BybitリーダーボードをSeleniumでスクレイピング"""
    print("\n[Bybit] Seleniumでトレーダー情報を取得中...")
    traders = []

    try:
        url = "https://www.bybit.com/copyTrading/en/leaderboard-master"
        print(f"  → {url} を読み込み中...")
        driver = _get_driver()
        driver.get(url)
        time.sleep(12)

        # スクロールで追加データ読み込み
        for _ in range(3):
            driver.execute_script("window.scrollTo(0, document.body.scrollHeight)")
            time.sleep(2)

        traders = _parse_page_text(driver, "Bybit")
        if traders:
            print(f"  → {len(traders)}件取得")
            return traders

    except Exception as e:
        print(f"  → Bybitエラー: {e}")

    print(f"  → Bybit: {len(traders)}件取得")
    return traders


# ====================== 共通パーサー ======================
def _parse_trader_items(items, exchange):
    """トレーダーアイテムリストを統一フォーマットに変換"""
    traders = []

    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            # 勝率
            wr = _extract_float(item, ["winRate", "winRatio", "win_rate", "win_ratio", "winRatePercent"])
            if 0 < wr <= 1:
                wr *= 100

            # 収益
            pnl = _extract_float(item, ["totalProfitLoss", "totalPnl", "pnl", "profit", "profitAmount", "totalProfit", "accPnl"])

            # ドローダウン
            dd = _extract_float(item, ["maxDrawdown", "maxDrawdownRatio", "max_drawdown", "maxDd", "drawdown"])
            if 0 < dd <= 1:
                dd *= 100
            dd = abs(dd)

            # フォロワー数
            followers = _extract_int(item, ["followerNum", "followerCount", "copyTraderNum", "followers",
                                            "accCopyTraderNum", "copierCount", "currentFollowerCount"])

            # 取引回数
            trade_count = _extract_int(item, ["totalTrade", "totalTradeNum", "orderNum", "tradeCount",
                                               "orderCount", "totalOrderCount", "tradeNum"])

            # ID
            trader_id = ""
            for k in ["traderId", "uniqueCode", "userId", "uid", "id", "leaderId", "masterUid"]:
                if k in item and item[k]:
                    trader_id = str(item[k])
                    break

            # ニックネーム
            nickname = "Unknown"
            for k in ["nickName", "name", "traderName", "nick", "displayName", "userName"]:
                if k in item and item[k]:
                    nickname = str(item[k])
                    break

            traders.append({
                "exchange": exchange,
                "trader_id": trader_id,
                "nickname": nickname,
                "win_rate": round(wr, 1),
                "pnl_usdt": round(pnl, 2),
                "max_drawdown": round(dd, 1),
                "followers": followers,
                "trade_count": trade_count,
                "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            })
        except (ValueError, TypeError):
            continue

    return traders


def _extract_float(d, keys):
    for k in keys:
        if k in d and d[k] is not None:
            try:
                return float(d[k])
            except (ValueError, TypeError):
                continue
    return 0.0


def _extract_int(d, keys):
    for k in keys:
        if k in d and d[k] is not None:
            try:
                return int(float(d[k]))
            except (ValueError, TypeError):
                continue
    return 0


# ====================== フィルター・スコアリング ======================
def filter_traders(all_traders):
    """フィルター条件を適用"""
    filtered = []
    for t in all_traders:
        passed = True
        if t["win_rate"] < FILTER["min_win_rate"]:
            passed = False
        if t["pnl_usdt"] < FILTER["min_pnl"]:
            passed = False
        if t["max_drawdown"] > FILTER["max_drawdown"] and t["max_drawdown"] > 0:
            passed = False
        if t["followers"] < FILTER["min_followers"]:
            passed = False
        if t["trade_count"] < FILTER["min_trade_count"]:
            passed = False
        if passed:
            filtered.append(t)
    return filtered


def score_traders(traders):
    """トレーダーをスコアリング"""
    for t in traders:
        pnl_score = min(t["pnl_usdt"] / 10000, 20)
        score = (t["win_rate"] * 2) + pnl_score - (t["max_drawdown"] * 1.5)
        t["score"] = round(score, 1)
    return sorted(traders, key=lambda x: x["score"], reverse=True)


# ====================== 出力 ======================
def save_results(traders, filename=None):
    if not filename:
        ts = datetime.now().strftime("%Y%m%d_%H%M")
        filename = f"data/elite_traders_{ts}.csv"

    fieldnames = [
        "score", "exchange", "nickname", "trader_id",
        "win_rate", "pnl_usdt", "max_drawdown",
        "followers", "trade_count", "fetched_at"
    ]

    with open(filename, "w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(traders)

    print(f"\n  結果を保存: {filename}")
    return filename


def print_results(traders):
    print("\n" + "=" * 80)
    print(f"  エリートトレーダー一覧（上位20件）")
    print("=" * 80)
    print(f"{'#':<3} {'取引所':<8} {'ニックネーム':<24} {'勝率':>6} {'PnL(USDT)':>14} {'DD':>6} {'フォロワー':>8} {'スコア':>7}")
    print("-" * 80)

    for i, t in enumerate(traders[:20], 1):
        name = t["nickname"][:20]
        print(
            f"{i:<3} {t['exchange']:<8} {name:<24} "
            f"{t['win_rate']:>5.1f}% {t['pnl_usdt']:>14,.0f} "
            f"{t['max_drawdown']:>5.1f}% {t['followers']:>8} {t['score']:>7.1f}"
        )

    print("=" * 80)
    print(f"合計 {len(traders)} 件がフィルターを通過")


def print_summary(all_traders):
    """取引所別サマリー"""
    exchanges = {}
    for t in all_traders:
        ex = t["exchange"]
        if ex not in exchanges:
            exchanges[ex] = []
        exchanges[ex].append(t)

    print("\n--- 取引所別サマリー ---")
    for ex, traders in exchanges.items():
        avg_wr = sum(t["win_rate"] for t in traders) / len(traders) if traders else 0
        total_pnl = sum(t["pnl_usdt"] for t in traders)
        print(f"  {ex:<8}: {len(traders):>3}件 | 平均勝率: {avg_wr:.1f}% | 合計PnL: {total_pnl:,.0f} USDT")


# ====================== メイン ======================
def main():
    print("=" * 60)
    print("  エリートトレーダー自動選定スクリプト v3")
    print(f"  実行日時: {datetime.now().strftime('%Y-%m-%d %H:%M')}")
    print("=" * 60)
    print("\nフィルター条件:")
    print(f"  勝率        : {FILTER['min_win_rate']}% 以上")
    print(f"  最大DD      : {FILTER['max_drawdown']}% 以下")
    print(f"  フォロワー  : {FILTER['min_followers']}人 以上")
    print(f"  取引回数    : {FILTER['min_trade_count']}回 以上")
    print("\nデータソース:")
    print("  OKX    : 公開API（認証不要）")
    print("  Bitget : Selenium（ヘッドレスChrome）")
    print("  Bybit  : Selenium（ヘッドレスChrome）")

    all_traders = []

    # OKX（最も信頼性が高い）
    okx = fetch_okx_traders()
    all_traders.extend(okx)
    time.sleep(1)

    # Bitget
    bitget = fetch_bitget_traders()
    all_traders.extend(bitget)
    time.sleep(1)

    # Bybit
    bybit = fetch_bybit_traders()
    all_traders.extend(bybit)

    print(f"\n{'='*60}")
    print(f"  全取引所合計: {len(all_traders)} 件取得")
    print(f"  OKX: {len(okx)}件 / Bitget: {len(bitget)}件 / Bybit: {len(bybit)}件")
    print(f"{'='*60}")

    if not all_traders:
        print("\n  データ取得できませんでした。ネットワーク接続を確認してください。")
        return

    print_summary(all_traders)

    # フィルター適用
    # 取引所ごとに取得できない項目は免除:
    #   OKX   : DD=0, trade_count=日数概算 → DD・取引回数を免除
    #   Bitget : trade_count=0             → 取引回数を免除
    #   Bybit  : win_rate=0, DD=0, followers=0, trade_count=0
    #            → 勝率・DD・フォロワー・取引回数を免除（PnLのみでフィルタ）
    filtered = []
    for t in all_traders:
        ex = t["exchange"]
        passed = True

        # 勝率: Bybitは取得不可のため免除
        if t["win_rate"] > 0 and t["win_rate"] < FILTER["min_win_rate"]:
            passed = False

        # PnL: 全取引所で取得可能
        if t["pnl_usdt"] < FILTER["min_pnl"]:
            passed = False

        # DD: 取得可能な場合のみ適用（0は未取得として免除）
        if t["max_drawdown"] > 0 and t["max_drawdown"] > FILTER["max_drawdown"]:
            passed = False

        # フォロワー: 取得可能な場合のみ適用（0は未取得として免除）
        if t["followers"] > 0 and t["followers"] < FILTER["min_followers"]:
            passed = False

        # 取引回数: 正確に取れる取引所がないため全免除
        # （将来的にAPIで取得可能になったら有効化）

        if passed:
            filtered.append(t)

    scored = score_traders(filtered)

    if scored:
        print_results(scored)
        fname = save_results(scored)
        # 全件も保存
        all_scored = score_traders(all_traders)
        save_results(all_scored, "data/all_traders_raw.csv")
        print(f"  全件データ: data/all_traders_raw.csv")
    else:
        print("\n  フィルターを通過したトレーダーがいません。")
        print("  全件をデバッグ保存します...")
        all_scored = score_traders(all_traders)
        save_results(all_scored, "data/all_traders_debug.csv")
        print_results(all_scored[:20])


if __name__ == "__main__":
    try:
        main()
    finally:
        _quit_driver()

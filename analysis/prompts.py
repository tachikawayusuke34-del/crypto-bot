"""
Claude考察生成用プロンプトテンプレート
"""

SYSTEM_PROMPT = """\
あなたはプロの暗号資産トレーダー兼アナリストです。
短期デリバティブ取引（先物・スワップ）で高い利益を狙う視点で考察を行います。
具体的な価格帯・数値を必ず含め、曖昧な表現を避けてください。
レバレッジ取引前提で、エントリー精度とリスクリワード比を重視します。
"""


def technical_prompt(symbol: str, timeframe: str, elite_signals: str) -> str:
    return f"""\
## タスク
{symbol}USDTの{timeframe}足テクニカル分析を行ってください。

## 分析項目（すべて含めること）
1. **EMA** (10/21/50/200) — トレンド方向・クロス・乖離率
2. **RSI** (14) — 過買/過売・ダイバージェンス
3. **MACD** — シグナルクロス・ヒストグラム方向
4. **OI (建玉)** — 増減トレンドと価格との関係
5. **資金調達率** — ファンディングレートの偏り
6. **CVD (累積出来高デルタ)** — 買い/売り圧力の実態

## エリートトレーダー参考データ
以下は優秀トレーダーの最新ポジション動向です。考察の参考にしてください:
{elite_signals}

## 出力形式
各項目を見出し付きで簡潔に（各3-5行）。
最後に「総合判断」として方向性（強気/弱気/中立）とその根拠を1段落で。
"""


def fundamental_prompt(symbol: str, elite_signals: str,
                       macro_news: str = "", crypto_news: str = "") -> str:
    news_section = ""
    if macro_news or crypto_news:
        news_section = "\n## 最新ニュース（リアルタイム取得）\n"
        news_section += "以下は各ニュースサイトから取得した最新ヘッドラインです。\n"
        news_section += "これらの情報を踏まえて各項目を分析してください。\n\n"
        if macro_news:
            news_section += "### マクロ経済ニュース\n"
            news_section += f"{macro_news}\n\n"
        if crypto_news:
            news_section += "### 暗号資産ニュース\n"
            news_section += f"{crypto_news}\n\n"

    return f"""\
## タスク
{symbol}USDTに影響するファンダメンタル要因を分析してください。
{news_section}
## 分析項目（すべて含めること）
1. **地政学リスク** — 中東情勢・戦争リスク・制裁動向
2. **DXY (ドル指数)** — ドル強弱と暗号資産との逆相関
3. **米国債金利** — 10年債利回りの動向と資金フロー
4. **BTC Dominance** — BTC支配率の変動とアルト資金循環
5. **Fear & Greed指数** — 市場心理の極端値
6. **クジラ動向** — 大口アドレスの資金移動・取引所入出金

## エリートトレーダー参考データ
{elite_signals}

## 出力形式
各項目を見出し付きで分析（各2-4行）。
ニュースを引用する際は必ず **[ソース名]** を明記してください。
最後に「ファンダ総合」として現在の環境がリスクオン/オフか判断。

## ニュースソース一覧（参照元として表示）
Bloomberg / Reuters / CNBC / CNN / Financial Times / CoinDesk / Cointelegraph / The Block / CoinPost
"""


def economic_prompt(symbol: str, upcoming_events: str, today_events: str,
                    price_data: dict | None = None, recent_results: str = "") -> str:
    today_section = ""
    if today_events:
        today_section = f"""
## 本日発表の指標
{today_events}
上記指標の予想値と、各シナリオ（上振れ/一致/下振れ）での{symbol}への影響を具体的に分析してください。
"""
    price_section = ""
    if price_data:
        last = price_data.get("last", "?")
        high = price_data.get("high24h", "?")
        low = price_data.get("low24h", "?")
        open24 = price_data.get("open24h", "?")
        try:
            chg = (float(last) - float(open24)) / float(open24) * 100
            chg_str = f"{chg:+.2f}%"
        except (ValueError, ZeroDivisionError):
            chg_str = "N/A"
        price_section = f"""
## {symbol}USDT リアルタイム価格（考察生成時点）
- **現在価格**: {last} USDT
- **24h高値**: {high} USDT
- **24h安値**: {low} USDT
- **24h変動率**: {chg_str}

上記の現在価格を基準に、各指標発表後の具体的な価格シナリオ（上昇/下落ターゲット）を提示してください。
"""
    results_section = ""
    if recent_results and recent_results != "(直近の発表結果データなし)":
        results_section = f"""
## 直近の発表済み指標結果（実績データ）
{recent_results}

上記の発表結果をもとに以下を分析してください:
- 各指標の結果が予想に対して上振れ/下振れ/一致だったか
- これらの結果から読み取れる **米国経済の現状**（景気過熱/減速/安定 等）
- その経済状況が **暗号資産市場に与える影響**（利上げ/利下げ期待の変化、リスクオン/オフの転換 等）
"""

    return f"""\
## タスク
米国経済指標の発表結果と今後の予定を踏まえ、{symbol}USDTへの影響を総合分析してください。
{price_section}
{results_section}
## 今後の発表予定
{upcoming_events}
{today_section}
## 分析内容
1. **直近の指標結果の総括** — 発表済み指標から見える米経済の全体像（インフレ動向・雇用・消費・成長）
2. **米経済の現状判断** — 景気サイクルのどの局面か（拡大/ピーク/減速/底打ち）
3. **FRBの政策見通し** — 利上げ/据え置き/利下げの確率と時期
4. **暗号資産への影響** — 上記を踏まえた{symbol}への具体的な影響経路
5. **今後の注目指標** — 各指標の市場コンセンサスと{symbol}への影響シナリオ
6. **指標発表前後のポジション戦略** — 発表前にポジション縮小すべきか等

## 出力形式
各項目を見出し付きで分析。最後に「週間戦略メモ」として要点を3行で。
"""


def entry_prompt(symbol: str, technical_summary: str, fundamental_summary: str,
                 economic_summary: str, elite_signals: str) -> str:
    return f"""\
## タスク
以下の分析を総合し、{symbol}USDTの具体的なエントリー・決済プランを提案してください。

## テクニカル分析サマリー
{technical_summary}

## ファンダメンタル分析サマリー
{fundamental_summary}

## 経済指標分析サマリー
{economic_summary}

## エリートトレーダーのポジション動向
{elite_signals}

## 出力形式（JSON + 解説）
まず以下のJSON形式で提案を出力し、その後に根拠を解説してください:

```json
{{
  "direction": "LONG or SHORT",
  "confidence": "HIGH / MEDIUM / LOW",
  "entry_price": 具体的な価格,
  "entry_zone": [下限価格, 上限価格],
  "take_profit_1": 価格 (部分利確),
  "take_profit_2": 価格 (最終TP),
  "stop_loss": 価格,
  "leverage": 推奨レバレッジ (1-20),
  "risk_reward_ratio": R:R比,
  "timeframe": "推奨保有期間",
  "invalidation": "シナリオ無効化条件"
}}
```

## 根拠解説
- なぜこの方向か（テクニカル・ファンダ・トレーダー動向の一致点）
- リスク要因と対策
- エントリータイミングの注意点
"""

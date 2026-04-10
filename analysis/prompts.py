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


def fundamental_prompt(symbol: str, elite_signals: str) -> str:
    return f"""\
## タスク
{symbol}USDTに影響するファンダメンタル要因を分析してください。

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
最後に「ファンダ総合」として現在の環境がリスクオン/オフか判断。
"""


def economic_prompt(symbol: str, upcoming_events: str, today_events: str) -> str:
    today_section = ""
    if today_events:
        today_section = f"""
## 本日発表の指標
{today_events}
上記指標の予想値と、各シナリオ（上振れ/一致/下振れ）での{symbol}への影響を具体的に分析してください。
"""
    return f"""\
## タスク
今後の米国経済指標が{symbol}USDTに与える影響を分析してください。

## 今後の発表予定
{upcoming_events}
{today_section}
## 分析内容
1. 各指標の市場コンセンサスと前回値（わかる範囲で）
2. {symbol}への影響経路（例: CPI上振れ→利上げ期待→ドル高→BTC下落）
3. 指標発表前後のポジション戦略（発表前にポジション縮小すべきか等）
4. 最も注目すべき指標とその理由

## 出力形式
指標ごとに見出し付きで分析。最後に「週間戦略メモ」として要点を3行で。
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

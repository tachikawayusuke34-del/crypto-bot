"""TradingView Webhook受信エンドポイント。

既存のFastAPIアプリ (main.py) にマウントして使用する。
受信したシグナルを place_demo_order() に渡す。

使い方:
  main.py に以下を追加:
    from bot.webhook import router as webhook_router
    app.include_router(webhook_router)
"""

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from auth import check_webhook_secret
from bot.demo_trader import place_demo_order

logger = logging.getLogger("bot")

router = APIRouter()


@router.post("/webhook/tradingview")
async def tradingview_webhook(request: Request):
    """TradingViewからのWebhookを受信してデモ注文を出す。

    受信フォーマット:
        {"secret": "<WEBHOOK_SECRET>", "symbol": "BTC", "action": "buy", "price": 83000}

    secret が環境変数 WEBHOOK_SECRET と一致しないリクエストは拒否する。
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "invalid JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "invalid JSON"}, status_code=400)

    # 合言葉はここで取り出し、ログには残さない
    authorized = check_webhook_secret(body.pop("secret", None))
    if authorized is None:
        return JSONResponse({"error": "webhook is disabled"}, status_code=503)
    if not authorized:
        logger.warning("Webhook拒否: 合言葉が一致しません")
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    symbol = body.get("symbol")
    action = body.get("action")

    if not symbol or not action:
        return JSONResponse(
            {"error": "symbol and action are required"},
            status_code=400,
        )

    # action → side 変換
    if action in ("buy", "long"):
        side = "long"
    elif action in ("sell", "short"):
        side = "short"
    else:
        return JSONResponse(
            {"error": f"unknown action: {action}"},
            status_code=400,
        )

    signal = {
        "side": side,
        "symbol": symbol.upper(),
        "reason": f"tradingview/{action}",
    }

    logger.info("Webhook受信: %s", body)
    success = await place_demo_order(signal)

    return JSONResponse({"status": "ok"})

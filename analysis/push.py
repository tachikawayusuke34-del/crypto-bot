"""
Web Push 通知管理
サブスクリプション保存 + プッシュ送信
"""
import json
import logging
import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger("analysis")

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SUBSCRIPTIONS_FILE = DATA_DIR / "push_subscriptions.json"

VAPID_PUBLIC_KEY = os.getenv("VAPID_PUBLIC_KEY", "")
VAPID_PRIVATE_KEY = os.getenv("VAPID_PRIVATE_KEY", "")
VAPID_EMAIL = os.getenv("VAPID_EMAIL", "mailto:admin@example.com")


def get_vapid_public_key() -> str:
    return VAPID_PUBLIC_KEY


def _load_subscriptions() -> list[dict]:
    if SUBSCRIPTIONS_FILE.exists():
        try:
            return json.loads(SUBSCRIPTIONS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return []


def _save_subscriptions(subs: list[dict]):
    DATA_DIR.mkdir(exist_ok=True)
    SUBSCRIPTIONS_FILE.write_text(
        json.dumps(subs, indent=2, ensure_ascii=False), encoding="utf-8"
    )


def add_subscription(sub_info: dict) -> bool:
    """Push サブスクリプションを保存"""
    subs = _load_subscriptions()
    # 重複チェック (endpoint で判定)
    endpoint = sub_info.get("endpoint", "")
    if any(s.get("endpoint") == endpoint for s in subs):
        return False
    subs.append(sub_info)
    _save_subscriptions(subs)
    logger.info(f"Push購読追加: {endpoint[:60]}...")
    return True


def remove_subscription(endpoint: str):
    """サブスクリプション削除"""
    subs = _load_subscriptions()
    subs = [s for s in subs if s.get("endpoint") != endpoint]
    _save_subscriptions(subs)


def send_push_all(title: str, body: str, url: str = "/analysis", tag: str = ""):
    """全購読者にPush通知を送信"""
    if not VAPID_PRIVATE_KEY:
        logger.warning("VAPID_PRIVATE_KEY未設定、Push送信スキップ")
        return 0

    try:
        from pywebpush import webpush, WebPushException
    except ImportError:
        logger.warning("pywebpush未インストール")
        return 0

    subs = _load_subscriptions()
    if not subs:
        return 0

    payload = json.dumps({
        "title": title,
        "body": body,
        "url": url,
        "tag": tag or f"entry-{__import__('time').time():.0f}",
    })

    # VAPID private keyをPEM形式に復元
    private_key = VAPID_PRIVATE_KEY
    if not private_key.startswith("-----"):
        # DER base64 → PEM変換
        private_key = (
            "-----BEGIN PRIVATE KEY-----\n"
            + private_key
            + "\n-----END PRIVATE KEY-----"
        )

    vapid_claims = {"sub": VAPID_EMAIL}
    sent = 0
    failed_endpoints = []

    for sub in subs:
        try:
            webpush(
                subscription_info=sub,
                data=payload,
                vapid_private_key=private_key,
                vapid_claims=vapid_claims,
            )
            sent += 1
        except WebPushException as e:
            logger.warning(f"Push送信失敗: {e}")
            if "410" in str(e) or "404" in str(e):
                failed_endpoints.append(sub.get("endpoint", ""))
        except Exception as e:
            logger.warning(f"Push送信エラー: {e}")

    # 無効なサブスクリプションを削除
    if failed_endpoints:
        subs = [s for s in subs if s.get("endpoint") not in failed_endpoints]
        _save_subscriptions(subs)
        logger.info(f"無効購読{len(failed_endpoints)}件削除")

    logger.info(f"Push送信: {sent}/{len(subs)}件成功")
    return sent

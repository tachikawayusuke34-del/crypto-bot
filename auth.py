"""ログイン認証。

方針は「原則すべて拒否」。PUBLIC_PATHS と /static/ 以外は、ログインしていないと使えない。
新しいエンドポイントを追加しても、自動で認証がかかる。

環境変数:
  APP_PASSWORD    画面にログインするパスワード (12文字以上)
  WEBHOOK_SECRET  TradingView Webhook の合言葉 (16文字以上)
どちらも未設定・短すぎる場合は、通さずに 503 を返す。
"""

import asyncio
import hashlib
import hmac
import logging
import os
import re
import time
from functools import lru_cache
from urllib.parse import parse_qs, quote, urlsplit

from dotenv import load_dotenv
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

load_dotenv()
logger = logging.getLogger("bot")
router = APIRouter()
templates = Jinja2Templates(directory="templates")

COOKIE_NAME = "session"
SESSION_SECONDS = 30 * 24 * 60 * 60
MIN_PASSWORD_LENGTH = 12
MIN_WEBHOOK_SECRET_LENGTH = 16

# ログインなしで届くパス。Webhook は受信側で合言葉を確認する。
PUBLIC_PATHS = {"/login", "/sw.js", "/webhook/tradingview"}
PUBLIC_PREFIX = "/static/"

# ログイン失敗の回数制限。送信元IPは偽装できるため、全体で数える。
MAX_FAILURES = 10
FAILURE_WINDOW_SECONDS = 15 * 60
_failures: list[float] = []


def _password() -> str:
    value = os.getenv("APP_PASSWORD", "")
    return value if len(value) >= MIN_PASSWORD_LENGTH else ""


def check_webhook_secret(received) -> bool | None:
    """合言葉を照合する。サーバー側が未設定なら None。"""
    expected = os.getenv("WEBHOOK_SECRET", "")
    if len(expected) < MIN_WEBHOOK_SECRET_LENGTH:
        return None
    if not isinstance(received, str):
        return False
    return _same(received, expected)


def _same(a: str, b: str) -> bool:
    return hmac.compare_digest(
        a.encode("utf-8", "surrogatepass"), b.encode("utf-8", "surrogatepass")
    )


# ---------------- セッション ----------------
@lru_cache(maxsize=4)
def _signing_key(password: str) -> bytes:
    # パスワードを変えると、発行済みのセッションはすべて無効になる
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), b"crypto-bot-session", 200_000
    )


def _sign(expires: str, password: str) -> str:
    return hmac.new(_signing_key(password), expires.encode(), hashlib.sha256).hexdigest()


def _create_session(password: str) -> str:
    expires = str(int(time.time()) + SESSION_SECONDS)
    return f"{expires}.{_sign(expires, password)}"


def _valid_session(token: str, password: str) -> bool:
    expires, _, signature = token.partition(".")
    if not re.fullmatch(r"[0-9]{1,12}", expires) or int(expires) < time.time():
        return False
    return _same(signature, _sign(expires, password))


# ---------------- 判定 ----------------
def _safe_next(path: str) -> str:
    """ログイン後の移動先。このアプリ内のパスだけを許可する。"""
    if re.fullmatch(r"/(?!/)[A-Za-z0-9_\-./]*", path or ""):
        return path
    return "/"


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    if origin is None:
        return True
    return urlsplit(origin).netloc == request.headers.get("host")


def _is_https(request: Request) -> bool:
    return (
        bool(os.getenv("RENDER"))
        or request.url.scheme == "https"
        or request.headers.get("x-forwarded-proto") == "https"
    )


def _deny(request: Request) -> Response:
    path = request.scope["path"]
    if request.headers.get("hx-request"):
        current = urlsplit(request.headers.get("hx-current-url", "")).path
        target = "/login?next=" + quote(_safe_next(current))
        return Response(status_code=401, headers={"HX-Redirect": target})
    if request.method in ("GET", "HEAD") and "/api/" not in path:
        return RedirectResponse("/login?next=" + quote(_safe_next(path)), status_code=303)
    return JSONResponse({"error": "認証が必要です"}, status_code=401)


async def auth_middleware(request: Request, call_next):
    path = request.scope["path"]

    # 他サイトからの書き込み操作を拒否 (CSRF対策)
    if (request.method not in ("GET", "HEAD", "OPTIONS")
            and path != "/webhook/tradingview"
            and not _same_origin(request)):
        return JSONResponse({"error": "不正な送信元です"}, status_code=403)

    if path in PUBLIC_PATHS or path.startswith(PUBLIC_PREFIX):
        return await call_next(request)

    password = _password()
    if not password:
        return HTMLResponse(
            f"<p>APP_PASSWORD（{MIN_PASSWORD_LENGTH}文字以上）が未設定のため、利用できません。</p>",
            status_code=503,
        )

    if not _valid_session(request.cookies.get(COOKIE_NAME, ""), password):
        return _deny(request)

    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


# ---------------- ログイン画面 ----------------
def _login_page(request: Request, next_path: str, error: str = "", status: int = 200):
    return templates.TemplateResponse(
        "login.html",
        {"request": request, "next": next_path, "error": error},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


@router.get("/login", response_class=HTMLResponse)
async def login_form(request: Request, next: str = "/"):
    return _login_page(request, _safe_next(next))


@router.post("/login")
async def login(request: Request):
    form = parse_qs((await request.body()).decode("utf-8", "replace"))
    next_path = _safe_next(form.get("next", ["/"])[0])
    entered = form.get("password", [""])[0]

    password = _password()
    if not password:
        return _login_page(request, next_path, "サーバーに APP_PASSWORD が設定されていません。", 503)

    now = time.time()
    _failures[:] = [t for t in _failures if now - t < FAILURE_WINDOW_SECONDS]
    if len(_failures) >= MAX_FAILURES:
        return _login_page(request, next_path, "失敗が続いたため、15分ほど待ってください。", 429)

    if not _same(entered, password):
        _failures.append(now)
        logger.warning("ログイン失敗 (%d/%d)", len(_failures), MAX_FAILURES)
        await asyncio.sleep(1)
        return _login_page(request, next_path, "パスワードが違います。", 401)

    response = RedirectResponse(next_path, status_code=303)
    response.set_cookie(
        COOKIE_NAME, _create_session(password), max_age=SESSION_SECONDS,
        httponly=True, samesite="lax", secure=_is_https(request), path="/",
    )
    return response

"""
英語の見出しと抜粋を日本語にする (Google Apps Script 経由・料金なし)。

利用者が自分の Google アカウントで docs/translate.gs をウェブアプリとして公開し、
次の環境変数を設定すると有効になる。未設定なら原文のまま表示する。
  TRANSLATE_URL    ウェブアプリのURL (https://script.google.com/macros/s/.../exec)
  TRANSLATE_TOKEN  スクリプト内の TOKEN と同じ合言葉 (16文字以上)

送るのは公開されている見出しと抜粋だけ。
"""
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import requests

logger = logging.getLogger("analysis")

URL_PREFIX = "https://script.google.com/macros/s/"
CHUNK = 20          # 1回の依頼で送る件数 (docs/translate.gs の上限以下にする)
TIMEOUT = 40
RETRY_AFTER = 60    # 失敗した後、次に試すまでの秒数
CACHE_LIMIT = 3000

_cache: dict[str, str] = {}
_lock = threading.Lock()
_failed_until = 0.0


def _settings() -> tuple[str, str] | None:
    url = os.getenv("TRANSLATE_URL", "").strip()
    token = os.getenv("TRANSLATE_TOKEN", "").strip()
    if url.startswith(URL_PREFIX) and len(token) >= 16:
        return url, token
    return None


def _send(url: str, token: str, texts: list[str]) -> None:
    resp = requests.post(url, json={"token": token, "texts": texts}, timeout=TIMEOUT)
    resp.raise_for_status()
    results = resp.json().get("translations")
    if (not isinstance(results, list) or len(results) != len(texts)
            or not all(isinstance(r, str) for r in results)):
        raise ValueError("翻訳の応答が想定外です")
    for source, result in zip(texts, results):
        if result.strip():
            _cache[source] = result.strip()[:1000]


def _translate(url: str, token: str, texts: list[str]) -> None:
    global _failed_until
    with _lock:  # 同じ文章を同時に何度も送らない
        missing = [t for t in dict.fromkeys(texts) if t not in _cache]
        if not missing or time.time() < _failed_until:
            return
        chunks = [missing[i:i + CHUNK] for i in range(0, len(missing), CHUNK)]
        try:
            with ThreadPoolExecutor(max_workers=3) as pool:
                list(pool.map(lambda c: _send(url, token, c), chunks))
        except Exception as e:
            # URLや合言葉をログに残さないため、例外の種類だけを記録する
            logger.warning("翻訳に失敗: %s", type(e).__name__)
            _failed_until = time.time() + RETRY_AFTER
        while len(_cache) > CACHE_LIMIT:
            del _cache[next(iter(_cache))]


def apply(items: list[dict], fetch: bool) -> str:
    """英語の項目 (en=True) に ja_title / ja_summary を付ける。

    fetch=False なら翻訳済みのものだけを使い、待たずに返す。
    戻り値: none (英語なし) / off (未設定) / ok / pending (これから翻訳) / failed
    """
    english = [i for i in items if i.get("en")]
    if not english:
        return "none"
    texts = [t for i in english for t in (i["title"], i.get("summary")) if t]
    settings = _settings()
    if settings and fetch:
        _translate(*settings, texts)

    for item in english:
        title = _cache.get(item["title"])
        if title:
            item["ja_title"] = title
            item["ja_summary"] = _cache.get(item.get("summary") or "", "")

    if not settings:
        return "off"
    if all(t in _cache for t in texts):
        return "ok"
    return "failed" if fetch or time.time() < _failed_until else "pending"

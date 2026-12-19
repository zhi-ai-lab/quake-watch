"""HMAC-signed webhook delivery with retries."""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import urllib.request

log = logging.getLogger("quake_watch.webhook")


def sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def verify(body: bytes, secret: str, header: str) -> bool:
    return hmac.compare_digest(sign(body, secret), header or "")


def deliver(url: str, payload: dict, secret: str | None,
            attempts: int = 4, timeout: float = 10.0) -> bool:
    body = json.dumps(payload, default=str).encode()
    headers = {"Content-Type": "application/json",
               "User-Agent": "quake-watch/0.1 (+https://github.com/zhi-ai-lab/quake-watch)"}
    if secret:
        headers["X-Quake-Watch-Signature"] = sign(body, secret)
    delay = 1.0
    for attempt in range(1, attempts + 1):
        try:
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if 200 <= resp.status < 300:
                    return True
                log.warning("webhook %s -> HTTP %s", url, resp.status)
        except Exception as exc:  # noqa: BLE001 - retry any delivery failure
            log.warning("webhook %s attempt %d failed: %s", url, attempt, exc)
        if attempt < attempts:
            import time
            time.sleep(delay)
            delay *= 2
    return False


def secret_for(hook: dict) -> str | None:
    env = hook.get("secret_env")
    return os.environ.get(env) if env else None

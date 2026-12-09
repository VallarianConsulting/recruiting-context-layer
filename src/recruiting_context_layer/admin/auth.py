"""One admin password, a signed httponly session cookie, and a CSRF token per session.

The cookie value is ``<expiry>.<nonce>.<signature>`` (HMAC-SHA256 over the first two parts with the server secret).
It is httponly and SameSite=Strict; every POST also carries a token derived from the cookie. With no password
configured nothing can log in, so every screen answers 503 instead of opening.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time

COOKIE = "rcl_admin"
MAX_FAILURES = 5
WINDOW_SECONDS = 60


def _sig(secret: bytes, msg: str) -> str:
    return hmac.new(secret, msg.encode(), hashlib.sha256).hexdigest()


def password_ok(configured: str, given: str) -> bool:
    if not configured:
        return False
    return hmac.compare_digest(hashlib.sha256(configured.encode()).digest(), hashlib.sha256(given.encode()).digest())


def make_session(secret: bytes, hours: int, now: float | None = None) -> str:
    expiry = int((now if now is not None else time.time()) + hours * 3600)
    body = f"{expiry}.{secrets.token_hex(8)}"
    return f"{body}.{_sig(secret, body)}"


def session_valid(secret: bytes, value: str | None, now: float | None = None) -> bool:
    if not value:
        return False
    parts = value.split(".")
    if len(parts) != 3:
        return False
    body = f"{parts[0]}.{parts[1]}"
    if not hmac.compare_digest(_sig(secret, body), parts[2]):
        return False
    try:
        return int(parts[0]) > (now if now is not None else time.time())
    except ValueError:
        return False


def csrf_token(secret: bytes, session: str) -> str:
    return _sig(secret, "csrf:" + session)[:32]


def csrf_ok(secret: bytes, session: str | None, token: str | None) -> bool:
    return bool(session and token) and hmac.compare_digest(csrf_token(secret, session), token or "")


class LoginLimiter:
    """At most MAX_FAILURES wrong passwords per client per minute."""

    def __init__(self) -> None:
        self._fails: dict[str, list[float]] = {}

    def blocked(self, who: str, now: float | None = None) -> bool:
        t = now if now is not None else time.time()
        recent = [x for x in self._fails.get(who, []) if t - x < WINDOW_SECONDS]
        self._fails[who] = recent
        return len(recent) >= MAX_FAILURES

    def fail(self, who: str, now: float | None = None) -> None:
        self._fails.setdefault(who, []).append(now if now is not None else time.time())

    def clear(self, who: str) -> None:
        self._fails.pop(who, None)

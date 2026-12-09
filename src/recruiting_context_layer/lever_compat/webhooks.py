"""Webhook registry, signing and delivery (Lever: "Webhooks" section)."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import httpx

# Events Lever documents. Source-origin conditions apply to these four only.
EVENTS = (
    "applicationCreated", "candidateHired", "candidateStageChange", "candidateArchiveChange",
    "candidateDeleted", "interviewCreated", "interviewUpdated", "interviewDeleted",
    "contactCreated", "contactUpdated",
)
CONDITIONAL_EVENTS = {"applicationCreated", "candidateHired", "candidateStageChange", "candidateArchiveChange"}


def sign(signature_token: str, token: str, triggered_at: int) -> str:
    """HMAC-SHA256 hexdigest of token+triggeredAt keyed by the signing token."""
    return hmac.new(signature_token.encode(), f"{token}{triggered_at}".encode(), hashlib.sha256).hexdigest()


def verify_signature(signature_token: str, body: dict) -> bool:
    """Receiver-side check, as documented by Lever."""
    try:
        expected = sign(signature_token, str(body["token"]), body["triggeredAt"])
        return hmac.compare_digest(expected, str(body["signature"]))
    except (KeyError, TypeError, ValueError):
        return False


Sender = Callable[[str, dict], int]


def http_sender(url: str, body: dict) -> int:
    r = httpx.post(url, json=body, headers={"User-Agent": "Lever-Webhooks"}, timeout=10, follow_redirects=False)
    return r.status_code


class Webhooks:
    """Registered targets plus delivery. 2xx acknowledges; anything else retries (max 5 attempts)."""

    def __init__(self, sender: Sender | None = None, synchronous: bool = False,
                 attempts: int = 5, retry_delay: float = 1.0):
        self.sender = sender or http_sender
        self.synchronous = synchronous
        self.attempts, self.retry_delay = attempts, retry_delay
        self.hooks: dict[str, dict] = {}
        self.history: list[dict] = []
        self._pool = None if synchronous else ThreadPoolExecutor(max_workers=4)
        self._lock = threading.Lock()

    def register(self, url: str, event: str, conditions: dict | None = None,
                 signature_token: str | None = None, now_ms: int = 0) -> dict:
        if event not in EVENTS:
            raise ValueError(f"unknown event {event!r}")
        hook = {
            "id": secrets.token_hex(16), "url": url, "event": event, "createdAt": now_ms, "updatedAt": now_ms,
            "configuration": {"conditions": conditions or {}},
            "_signatureToken": signature_token or secrets.token_hex(24),
        }
        with self._lock:
            self.hooks[hook["id"]] = hook
        return hook

    @staticmethod
    def public(hook: dict, with_token: bool = False) -> dict:
        out = {k: v for k, v in hook.items() if not k.startswith("_")}
        out["configuration"] = dict(hook["configuration"])
        if with_token:
            out["configuration"]["signatureToken"] = hook["_signatureToken"]
        return out

    def remove(self, hook_id: str) -> bool:
        with self._lock:
            return self.hooks.pop(hook_id, None) is not None

    def fire(self, event: str, data: dict, origin: str | None, triggered_at: int) -> None:
        with self._lock:
            targets = [h for h in self.hooks.values() if h["event"] == event]
        for h in targets:
            origins = h["configuration"].get("conditions", {}).get("origins")
            if origins and event in CONDITIONAL_EVENTS and origin not in origins:
                continue
            token = secrets.token_hex(24)  # 48 characters
            body = {"id": secrets.token_hex(16), "event": event, "triggeredAt": triggered_at,
                    "data": data, "token": token,
                    "signature": sign(h["_signatureToken"], token, triggered_at)}
            if self.synchronous:
                self._deliver(h["url"], body)
            else:
                self._pool.submit(self._deliver, h["url"], body)

    def _deliver(self, url: str, body: dict) -> None:
        status: int | str = "error"
        n = 0
        for n in range(1, self.attempts + 1):
            try:
                status = self.sender(url, body)
            except Exception as exc:  # network failure counts as not received
                status = f"error: {type(exc).__name__}"
            if isinstance(status, int) and 200 <= status < 300:
                break
            if n < self.attempts and self.retry_delay:
                time.sleep(self.retry_delay * n)
        with self._lock:
            self.history.append({"url": url, "event": body["event"], "id": body["id"],
                                 "status": status, "attempts": n})

    def close(self) -> None:
        if self._pool:
            self._pool.shutdown(wait=True)

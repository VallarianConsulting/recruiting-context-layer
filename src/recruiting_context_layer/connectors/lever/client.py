"""Thin Lever REST client: Basic auth, keyset paging, 429 handling with Retry-After."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator

import httpx

MAX_ATTEMPTS = 5


class LeverError(Exception):
    """Base class for errors the sync reports to the operator."""


class LeverAuthError(LeverError):
    pass


class LeverUnavailable(LeverError):
    pass


class LeverRateLimited(LeverError):
    def __init__(self, path: str, attempts: int):
        super().__init__(f"rate limited on {path}: gave up after {attempts} attempts")
        self.path, self.attempts = path, attempts


class LeverClient:
    """`http` is an httpx.Client already configured with base_url (tests pass a TestClient or a
    MockTransport client); `sleeper` is called with the Retry-After seconds."""

    def __init__(self, http: httpx.Client, *, sleeper: Callable[[float], None] = time.sleep,
                 max_attempts: int = MAX_ATTEMPTS):
        self.http, self.sleeper, self.max_attempts = http, sleeper, max_attempts

    @classmethod
    def from_config(cls, base_url: str, api_key: str, **kw) -> "LeverClient":
        return cls(httpx.Client(base_url=base_url, auth=(api_key, ""), timeout=30), **kw)

    def get(self, path: str, params: dict | None = None) -> dict:
        for attempt in range(1, self.max_attempts + 1):
            try:
                r = self.http.get(path, params=params)
            except httpx.TransportError as exc:
                raise LeverUnavailable(f"cannot reach Lever at {self.http.base_url}: {exc}") from exc
            if r.status_code == 429:
                if attempt == self.max_attempts:
                    raise LeverRateLimited(path, attempt)
                try:
                    wait = float(r.headers.get("Retry-After", "1"))
                except ValueError:
                    wait = 1.0
                self.sleeper(wait)
                continue
            if r.status_code == 401:
                raise LeverAuthError("Lever rejected the API key (401); check LEVER_API_KEY")
            if r.status_code >= 400:
                raise LeverError(f"Lever returned {r.status_code} for {path}: {r.text[:200]}")
            return r.json()
        raise AssertionError("unreachable")

    def pages(self, path: str, params: dict | None = None, *, offset: str | None = None,
              limit: int = 100) -> Iterator[tuple[list[dict], str | None]]:
        """Yield (items, next_token) per page; next_token is None on the last page."""
        while True:
            q = dict(params or {}, limit=limit)
            if offset:
                q["offset"] = offset
            body = self.get(path, q)
            offset = body.get("next") if body.get("hasNext") else None
            yield body.get("data", []), offset
            if offset is None:
                return

    def all(self, path: str, params: dict | None = None, limit: int = 100) -> list[dict]:
        return [i for items, _ in self.pages(path, params, limit=limit) for i in items]

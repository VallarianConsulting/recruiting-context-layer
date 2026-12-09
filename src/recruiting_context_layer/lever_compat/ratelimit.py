"""Per-API-key token bucket (Lever: "Rate Limits" section)."""

from __future__ import annotations

import math
import threading
from collections.abc import Callable

# Lever documents a steady state of 10 requests/second per key with bursts up to 20.
DEFAULT_RATE = 10.0
DEFAULT_BURST = 20


class TokenBuckets:
    def __init__(self, now: Callable[[], float], rate: float = DEFAULT_RATE, burst: int = DEFAULT_BURST):
        if rate <= 0 or burst < 1:
            raise ValueError("rate must be > 0 and burst >= 1")
        self._now, self.rate, self.burst = now, rate, burst
        self._state: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def take(self, key: str) -> tuple[bool, int]:
        """Return (allowed, retry_after_seconds). retry_after is 0 when allowed."""
        with self._lock:
            now = self._now()
            tokens, last = self._state.get(key, (float(self.burst), now))
            tokens = min(float(self.burst), tokens + max(0.0, now - last) * self.rate)
            if tokens >= 1.0:
                self._state[key] = (tokens - 1.0, now)
                return True, 0
            self._state[key] = (tokens, now)
            return False, max(1, math.ceil((1.0 - tokens) / self.rate))

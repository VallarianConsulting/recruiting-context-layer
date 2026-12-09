"""Connector configuration. Pointing at Lever's own sandbox is a change of these two variables."""

from __future__ import annotations

import os
from collections.abc import Mapping


def from_env(env: Mapping[str, str] | None = None) -> tuple[str, str]:
    env = os.environ if env is None else env
    base, key = env.get("LEVER_BASE_URL", ""), env.get("LEVER_API_KEY", "")
    missing = [n for n, v in (("LEVER_BASE_URL", base), ("LEVER_API_KEY", key)) if not v]
    if missing:
        raise ValueError(f"missing environment variable(s): {', '.join(missing)}")
    return base.rstrip("/"), key

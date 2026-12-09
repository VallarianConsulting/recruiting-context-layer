"""Settings, read from the environment.

    DATABASE_URL             Postgres the admin screens read and write (a login that may SET ROLE admin / recruiter)
    RCL_ADMIN_PASSWORD       the one admin password; with none set, every screen refuses to open
    RCL_ADMIN_SECRET         optional: key that signs the session cookie (default: random per process)
    RCL_ADMIN_SECURE_COOKIE  "1" marks the cookie Secure (set it behind https)
    RCL_ADMIN_STALE_MINUTES  one limit for every source: older than this shows "Slow" (default: Lever, Gmail, Calendar 30,
                             transcripts 45, scores 120)
    LEVER_BASE_URL, LEVER_API_KEY, TRANSCRIPTS_DIR   where "Run now" syncs from (the connectors' own settings)
    RCL_EMBEDDER             "stub" for the deterministic test embedder; default is bge-small on CPU
"""

from __future__ import annotations

import os
import secrets
from collections.abc import Mapping
from dataclasses import dataclass, field

READ_ROLE = "recruiter"
WRITE_ROLE = "admin"


@dataclass
class Settings:
    database_url: str = ""
    password: str = ""
    secret: bytes = field(default_factory=lambda: secrets.token_bytes(32))
    secure_cookie: bool = False
    stale_minutes: int | None = None     # None: each source's own limit (about 1.5 to 2 schedule periods)
    session_hours: int = 12
    transcripts_dir: str = ""
    run_inline: bool = False     # run "Run now" in the request (tests); otherwise in a background thread

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        env = os.environ if env is None else env
        secret = env.get("RCL_ADMIN_SECRET", "")
        return cls(
            database_url=env.get("DATABASE_URL", ""),
            password=env.get("RCL_ADMIN_PASSWORD", ""),
            secret=secret.encode() if secret else secrets.token_bytes(32),
            secure_cookie=env.get("RCL_ADMIN_SECURE_COOKIE", "") == "1",
            stale_minutes=int(env["RCL_ADMIN_STALE_MINUTES"]) if env.get("RCL_ADMIN_STALE_MINUTES") else None,
            transcripts_dir=env.get("TRANSCRIPTS_DIR", ""),
        )

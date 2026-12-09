"""Database access for the MCP server.

Every connection is opened and then immediately switched to the
`agent_readonly` role. That role has SELECT grants and SELECT policies only,
so any INSERT, UPDATE or DELETE issued through this connection is refused by
Postgres with a permission error. The server adds no write-blocking logic of
its own on purpose: the database is the single point of enforcement.
"""

from __future__ import annotations

import os
from collections.abc import Callable

import psycopg
from psycopg.rows import dict_row

AGENT_ROLE = "agent_readonly"
DSN_ENV = "RCL_MCP_DATABASE_URL"

Connect = Callable[[], psycopg.Connection]


def dsn_from_env() -> str:
    dsn = os.environ.get(DSN_ENV, "")
    if not dsn:
        raise RuntimeError(f"{DSN_ENV} is not set; point it at the context-layer Postgres")
    return dsn


def connect_readonly(dsn: str | None = None) -> psycopg.Connection:
    """Open a connection that runs as agent_readonly (autocommit, dict rows)."""
    conn = psycopg.connect(dsn or dsn_from_env(), autocommit=True, row_factory=dict_row)
    try:
        conn.execute(f"set role {AGENT_ROLE}")
    except Exception:
        conn.close()
        raise
    return conn

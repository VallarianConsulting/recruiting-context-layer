"""Connections. Reads run as ``recruiter``, writes as ``admin``: the database, not this app, is what enforces it."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row, tuple_row

from .config import READ_ROLE, WRITE_ROLE


@contextmanager
def connect(dsn: str, role: str, *, dicts: bool = True) -> Iterator[Any]:
    """A connection switched to ``role``; commits on success, rolls back on an error.

    ``dicts=False`` gives plain tuple rows, which the existing pipeline and identity code expect."""
    if role not in (READ_ROLE, WRITE_ROLE):
        raise ValueError(f"unknown role {role!r}")
    conn = psycopg.connect(dsn, row_factory=dict_row if dicts else tuple_row, connect_timeout=10, autocommit=True)
    try:
        # Set in autocommit so the role is part of the session: a later rollback (the pipeline rolls back a failed
        # stage) must not quietly put the connection back to the login role.
        conn.execute(f"set role {role}")
        conn.autocommit = False
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def read(dsn: str):
    return connect(dsn, READ_ROLE)


def write(dsn: str, *, dicts: bool = True):
    return connect(dsn, WRITE_ROLE, dicts=dicts)


def q(conn: Any, sql: str, params: Any = None) -> list[dict]:
    """Rows as dicts whatever row factory the connection uses."""
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchall() if cur.description else []


def q1(conn: Any, sql: str, params: Any = None) -> dict | None:
    rows = q(conn, sql, params)
    return rows[0] if rows else None

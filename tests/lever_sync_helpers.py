"""Shared pieces for the Lever sync tests: scratch databases and an in-process Lever-compatible server."""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path

import psycopg

from tests.paths import MIGRATIONS_DIR
from tests.test_rls_live import _scratch_dsn

FIXTURE = Path(__file__).parent / "fixtures" / "lever_compat" / "lever_compat_small.json"
KEY = "sync-test-key"
TABLES = "raw_records, sync_state, dead_letter, documents, interactions, identities"


def create_scratch_db(database_url: str, tag: str) -> tuple[str, str]:
    name = f"rcl_lever_{tag}_{os.getpid()}"
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{name}" with (force)')
        conn.execute(f'create database "{name}"')
    dsn = _scratch_dsn(database_url, name)
    with psycopg.connect(dsn, autocommit=True) as conn:
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            try:
                conn.execute(path.read_text())
            except psycopg.Error:
                if path.name != "0005_vector.sql":
                    raise
    return name, dsn


def drop_scratch_db(database_url: str, name: str) -> None:
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{name}" with (force)')


def reset(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(f"truncate {TABLES} cascade")


def snapshot(dsn: str) -> dict:
    """Everything a run lands, in comparable form (no ids or timestamps)."""
    with psycopg.connect(dsn, autocommit=True) as c:
        q = lambda s: c.execute(s).fetchall()  # noqa: E731
        return {
            "raw": q("select record_type, source_record_id, payload_hash, deleted_at is null from raw_records order by 1,2"),
            "identities": q("select source_record_id, email, display_name from identities order by 1"),
            "interactions": q("select source_record_id, kind, subject from interactions order by 1"),
            "documents": q("select source_record_id, content from documents order by 1"),
            "dupes": q("select source_record_id from raw_records group by source, source_record_id, record_type "
                       "having count(*) > 1 union all select source_record_id from identities group by source, "
                       "source_record_id having count(*) > 1 union all select source_record_id from interactions "
                       "group by source, source_record_id having count(*) > 1"),
        }


def make_server():
    from fastapi.testclient import TestClient

    from recruiting_context_layer.lever_compat import Store, create_app
    from recruiting_context_layer.lever_compat.webhooks import Webhooks

    store = Store.from_file(FIXTURE, lambda: int(time.time() * 1000), Webhooks(sender=lambda *a: 200, synchronous=True))
    app = create_app(store, [KEY], rate=10_000, burst=10_000)
    http = TestClient(app, base_url="http://lever.test")  # direct calls, full /v1 paths
    http.auth = (KEY, "")
    api = TestClient(app, base_url="http://lever.test/v1")  # what the connector uses: LEVER_BASE_URL
    api.auth = (KEY, "")
    return store, http, api

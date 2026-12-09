"""Live checks for 0007 (the M2 landing zone). Gated on RCL_TEST_DATABASE_URL like the RLS tests."""

from __future__ import annotations

import os

import psycopg
import pytest

from tests.paths import MIGRATIONS_DIR
from tests.test_rls_live import _scratch_dsn

MIGRATIONS = sorted(MIGRATIONS_DIR.glob("*.sql"))


@pytest.fixture(scope="module")
def dsn(database_url):
    name = f"rcl_landing_{os.getpid()}"
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{name}"')
        conn.execute(f'create database "{name}"')
    scratch = _scratch_dsn(database_url, name)
    with psycopg.connect(scratch, autocommit=True) as conn:
        for path in MIGRATIONS:
            try:
                conn.execute(path.read_text())
            except psycopg.Error:
                if path.name != "0005_vector.sql":
                    raise
        conn.execute(
            "insert into raw_records (source, source_record_id, record_type, payload, payload_hash) "
            "values ('lever', 'opp-1', 'opportunity', '{}'::jsonb, 'h1')"
        )
    yield scratch
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{name}" with (force)')


def test_raw_record_is_unique_per_source_record(dsn):
    with psycopg.connect(dsn, autocommit=True) as conn:
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(
                "insert into raw_records (source, source_record_id, record_type, payload, payload_hash) "
                "values ('lever', 'opp-1', 'opportunity', '{}'::jsonb, 'h2')"
            )


def test_agent_readonly_cannot_read_raw_landing(dsn):
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("set role agent_readonly")
        for table in ("raw_records", "sync_state", "dead_letter"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(f"select count(*) from {table}")


def test_recruiter_reads_but_cannot_write_raw_landing(dsn):
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("set role recruiter")
        assert conn.execute("select count(*) from raw_records").fetchone()[0] == 1
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("update sync_state set cursor = 'x'")


def test_meet_is_an_allowed_identity_source(dsn):
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "insert into identities (source, source_record_id, kind) "
            "values ('meet', 'participants/1', 'transcript_speaker')"
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "insert into identities (source, source_record_id, kind) "
                "values ('teams', 'x', 'transcript_speaker')"
            )


def test_document_reingest_cannot_duplicate(dsn):
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("insert into documents (source, source_record_id, format, content) values ('zoom', 'rec-1', 'vtt', 'a')")
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute("insert into documents (source, source_record_id, format, content) values ('zoom', 'rec-1', 'vtt', 'b')")

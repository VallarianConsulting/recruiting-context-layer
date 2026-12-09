"""Live checks: tagging, the no-blur proof, idempotency, cascade, and the agent-role OFF state.
Gated on RCL_TEST_DATABASE_URL like the other live tests."""

from __future__ import annotations

import json
import os
import uuid

import psycopg
import pytest

from recruiting_context_layer.chunking import chunks_for_person, write_document_chunks
from tests.paths import MIGRATIONS_DIR
from tests.test_rls_live import _scratch_dsn

MIGRATIONS = sorted(MIGRATIONS_DIR.glob("*.sql"))


@pytest.fixture(scope="module")
def dsn(database_url):
    name = f"rcl_chunking_{os.getpid()}"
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
    yield scratch
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{name}" with (force)')


@pytest.fixture
def conn(dsn):
    with psycopg.connect(dsn, autocommit=True) as c:
        yield c


def _person(conn, code):
    return conn.execute(
        "insert into people (id_code, display_name) values (%s, %s) returning id", (code, code)).fetchone()[0]


def _identity(conn, source, srid, kind, person_id=None):
    conn.execute("insert into identities (source, source_record_id, kind, person_id) values (%s,%s,%s,%s) "
                 "on conflict (source, source_record_id) do update set person_id = excluded.person_id",
                 (source, srid, kind, person_id))


def _doc(conn, kind, source, srid, fmt, content, participants=(), subject=None, search_id=None):
    iid = conn.execute(
        "insert into interactions (kind, search_id, occurred_at, subject, participants, source, source_record_id) "
        "values (%s,%s,'2026-03-01T10:00:00Z',%s,%s,%s,%s) returning id",
        (kind, search_id, subject, json.dumps(list(participants)), source, srid)).fetchone()[0]
    return conn.execute(
        "insert into documents (interaction_id, source, source_record_id, format, content, occurred_at) "
        "values (%s,%s,%s,%s,%s,'2026-03-01T10:00:00Z') returning id", (iid, source, srid, fmt, content)).fetchone()[0]


def _turns(*pairs):
    return json.dumps([{"turn_index": i, "speaker": s, "start": i, "end": i + 1, "text": t}
                       for i, (s, t) in enumerate(pairs)])


def test_email_three_messages_three_chunks_tagged(conn):
    a, b = _person(conn, "C-100001"), _person(conn, "C-100002")
    _identity(conn, "gmail", "ann@x.test", "message_participant", a)
    _identity(conn, "gmail", "bob@x.test", "message_participant", b)
    parts = [{"source": "gmail", "source_record_id": "ann@x.test"}, {"source": "gmail", "source_record_id": "bob@x.test"}]
    conn.execute("insert into raw_records (source, source_record_id, record_type, payload, payload_hash) "
                 "values ('gmail','m1','message','{\"threadId\": \"th-9\"}','h')")
    ids = [_doc(conn, "email", "gmail", f"m{i}", "plain", f"body {i}", parts, f"Subj {i}") for i in (1, 2, 3)]
    for d in ids:
        assert write_document_chunks(conn, d) == 1
    rows = conn.execute("select source, thread_id, resolved, person_ids from chunks where document_id = any(%s) "
                        "order by thread_id", (ids,)).fetchall()
    assert len(rows) == 3
    assert {r[1] for r in rows} == {"th-9", "m2", "m3"}  # threadId from the raw record, else its own id
    assert all(r[0] == "gmail" and r[2] and set(r[3]) == {a, b} for r in rows)


def test_transcript_turns_one_chunk_each_with_speaker(conn):
    d = _doc(conn, "transcript", "zoom", "tr-turns", "json", _turns(("Ann", "one"), ("Ann", "two"), ("Bob", "three")))
    assert write_document_chunks(conn, d) == 3
    rows = conn.execute("select seq, speaker, content, thread_id, token_count from chunks where document_id=%s order by seq", (d,)).fetchall()
    assert [(r[0], r[1]) for r in rows] == [(0, "Ann"), (1, "Ann"), (2, "Bob")]
    assert rows[2][2] == "Bob: three" and rows[0][3] == "tr-turns" and rows[0][4] > 0


def test_no_blur_two_candidates_in_one_transcript(conn):
    a, b = _person(conn, "C-200001"), _person(conn, "C-200002")
    _identity(conn, "zoom", "tr-blur#Alice", "transcript_speaker", a)
    _identity(conn, "zoom", "tr-blur#Bob", "transcript_speaker", b)
    d = _doc(conn, "transcript", "zoom", "tr-blur", "json",
             _turns(("Alice", "I led payments."), ("Bob", "I led infra."), ("Alice", "Ten years."), ("Bob", "Five years.")))
    write_document_chunks(conn, d)
    for pids in conn.execute("select person_ids from chunks where document_id=%s", (d,)).fetchall():
        assert len(pids[0]) == 1  # no chunk carries both candidates
    got_a = chunks_for_person(conn, a)
    got_b = chunks_for_person(conn, b)
    assert [r["speaker"] for r in got_a] == ["Alice", "Alice"]
    assert not any("infra" in r["content"] or "Five" in r["content"] for r in got_a)
    assert [r["speaker"] for r in got_b] == ["Bob", "Bob"]


def test_unresolved_speaker_is_excluded_until_resolved(conn):
    a = _person(conn, "C-300001")
    _identity(conn, "zoom", "tr-unres#Carol", "transcript_speaker", a)
    _identity(conn, "zoom", "tr-unres#Dan", "transcript_speaker", None)
    d = _doc(conn, "transcript", "zoom", "tr-unres", "json", _turns(("Carol", "mine"), ("Dan", "unknown man"), (None, "who")))
    write_document_chunks(conn, d)
    rows = conn.execute("select speaker, person_ids, resolved from chunks where document_id=%s order by seq", (d,)).fetchall()
    assert [(r[0], r[1], r[2]) for r in rows] == [("Carol", [a], True), ("Dan", [], False), (None, [], False)]
    assert [r["speaker"] for r in chunks_for_person(conn, a)] == ["Carol"]
    # M3 resolves Dan later: a re-run picks it up.
    dan = _person(conn, "C-300002")
    _identity(conn, "zoom", "tr-unres#Dan", "transcript_speaker", dan)
    write_document_chunks(conn, d)
    assert [r["speaker"] for r in chunks_for_person(conn, dan)] == ["Dan"]


def test_note_unresolved_candidate_not_in_person_search(conn):
    _identity(conn, "lever", "opp-9", "candidate_record", None)
    d = _doc(conn, "call_note", "lever", "opp-9/n1", "plain", "great call",
             [{"source": "lever", "source_record_id": "opp-9"}])
    write_document_chunks(conn, d)
    assert conn.execute("select resolved, person_ids, thread_id from chunks where document_id=%s", (d,)).fetchone() == (False, [], "opp-9")


def test_rerun_is_idempotent_and_shrinks(conn):
    a = _person(conn, "C-400001")
    _identity(conn, "zoom", "tr-idem#Eve", "transcript_speaker", a)
    d = _doc(conn, "transcript", "zoom", "tr-idem", "json", _turns(("Eve", "x"), ("Eve", "y"), ("Eve", "z")))
    write_document_chunks(conn, d)
    first = conn.execute("select id, seq, content, person_ids, resolved from chunks where document_id=%s order by seq", (d,)).fetchall()
    write_document_chunks(conn, d)
    assert conn.execute("select id, seq, content, person_ids, resolved from chunks where document_id=%s order by seq", (d,)).fetchall() == first
    conn.execute("update documents set content=%s where id=%s", (_turns(("Eve", "x")), d))
    write_document_chunks(conn, d)
    assert conn.execute("select count(*) from chunks where document_id=%s", (d,)).fetchone()[0] == 1


def test_deleting_document_cascades_chunks(conn):
    d = _doc(conn, "transcript", "zoom", "tr-del", "json", _turns(("Fay", "x")))
    write_document_chunks(conn, d)
    conn.execute("delete from documents where id=%s", (d,))
    assert conn.execute("select count(*) from chunks where document_id=%s", (d,)).fetchone()[0] == 0


def test_deleted_person_returns_nothing(conn):
    a = _person(conn, "C-500001")
    _identity(conn, "zoom", "tr-gone#Gus", "transcript_speaker", a)
    write_document_chunks(conn, _doc(conn, "transcript", "zoom", "tr-gone", "json", _turns(("Gus", "x"))))
    assert len(chunks_for_person(conn, a)) == 1
    conn.execute("update people set deleted_at = now() where id=%s", (a,))
    assert chunks_for_person(conn, a) == []


def test_bad_inputs_error_clearly(conn):
    with pytest.raises(Exception, match="does not exist"):
        write_document_chunks(conn, uuid.uuid4())
    d = _doc(conn, "transcript", "zoom", "tr-bad", "json", "not json")
    with pytest.raises(ValueError, match="not JSON"):
        write_document_chunks(conn, d)


def test_agent_readonly_cannot_insert_chunks_but_can_select(conn):
    d = _doc(conn, "transcript", "zoom", "tr-agent", "json", _turns(("Hal", "x")))
    write_document_chunks(conn, d)
    conn.execute("set role agent_readonly")
    try:
        assert conn.execute("select count(*) from chunks").fetchone()[0] >= 1
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("insert into chunks (document_id, seq, content, person_ids, resolved) "
                         "values (%s, 99, 'x', '{}', false)", (d,))
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("update chunks set resolved = true")
    finally:
        conn.execute("reset role")

"""Live-database tests for the extraction store. Skip with a named reason when RCL_TEST_DATABASE_URL is unset."""

from __future__ import annotations

import os

import pytest

pytest.importorskip("pydantic")
psycopg = pytest.importorskip("psycopg")

from recruiting_context_layer.extraction import Extractor, LLMResponse, Usage  # noqa: E402
from recruiting_context_layer.extraction.store import load_thread, review_queue, save_result  # noqa: E402
from recruiting_context_layer.chunking import write_document_chunks  # noqa: E402
from tests.paths import MIGRATIONS_DIR  # noqa: E402
from tests.test_rls_live import _scratch_dsn  # noqa: E402

import json  # noqa: E402


@pytest.fixture(scope="module")
def dsn(database_url):
    name = f"rcl_extraction_{os.getpid()}"
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{name}"')
        conn.execute(f'create database "{name}"')
    scratch = _scratch_dsn(database_url, name)
    with psycopg.connect(scratch, autocommit=True) as conn:
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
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


class Stub:
    def __init__(self, text):
        self.text = text

    def complete(self, system, user, schema):
        return LLMResponse(self.text, Usage(1, 1, 0.0))


def _setup(conn, tag):
    ann = conn.execute("insert into people (id_code, display_name) values (%s,'Ann') returning id", (f"C-9{tag}001",)).fetchone()[0]
    rec = conn.execute("insert into people (id_code, display_name) values (%s,'Rec') returning id", (f"C-9{tag}002",)).fetchone()[0]
    for who, pid in (("ann", ann), ("rec", rec)):
        conn.execute("insert into identities (source, source_record_id, kind, person_id) values ('zoom',%s,'transcript_speaker',%s)",
                     (f"tr-{tag}#{who}", pid))
    turns = [{"turn_index": 0, "speaker": "rec", "start": 0, "end": 1, "text": "How soon could you start?"},
             {"turn_index": 1, "speaker": "ann", "start": 1, "end": 2, "text": "My notice period is 6 weeks."}]
    iid = conn.execute("insert into interactions (kind, occurred_at, participants, source, source_record_id) "
                       "values ('transcript','2026-03-01T10:00:00Z','[]','zoom',%s) returning id", (f"tr-{tag}",)).fetchone()[0]
    doc = conn.execute("insert into documents (interaction_id, source, source_record_id, format, content, occurred_at) "
                       "values (%s,'zoom',%s,'json',%s,'2026-03-01T10:00:00Z') returning id",
                       (iid, f"tr-{tag}", json.dumps(turns))).fetchone()[0]
    write_document_chunks(conn, doc)
    return ann, rec, f"tr-{tag}"


def _answer(conn, ann_chunk, conf):
    return json.dumps({"notice_period": {"amount": 6, "unit": "weeks", "citations": [ann_chunk], "confidence": conf,
                                         "evidence": "My notice period is 6 weeks."}})


def test_thread_marks_subject_and_rows_route_by_confidence(conn):
    ann, rec, tid = _setup(conn, "01")
    thread, docs = load_thread(conn, str(ann), tid)
    assert [c.by_subject for c in thread.chunks] == [False, True]  # the recruiter's turn is never the subject's
    ann_chunk = thread.chunks[1].chunk_id
    res = Extractor(Stub(_answer(conn, ann_chunk, 0.4))).extract(thread)
    assert save_result(conn, res, str(ann), docs) == 1
    q = review_queue(conn)
    assert len(q) == 1 and q[0]["field"] == "notice_period" and q[0]["value"]["citations"] == [ann_chunk]
    # Re-run with high confidence replaces the queued row, no duplicate.
    res = Extractor(Stub(_answer(conn, ann_chunk, 0.95))).extract(thread)
    save_result(conn, res, str(ann), docs)
    states = conn.execute("select review_state from extractions where person_id=%s", (ann,)).fetchall()
    assert states == [("auto",)]


def test_reviewed_rows_survive_a_rerun(conn):
    ann, rec, tid = _setup(conn, "02")
    thread, docs = load_thread(conn, str(ann), tid)
    cid = thread.chunks[1].chunk_id
    save_result(conn, Extractor(Stub(_answer(conn, cid, 0.3))).extract(thread), str(ann), docs)
    conn.execute("update extractions set review_state='approved' where person_id=%s", (ann,))
    save_result(conn, Extractor(Stub(_answer(conn, cid, 0.9))).extract(thread), str(ann), docs)
    assert sorted(r[0] for r in conn.execute("select review_state from extractions where person_id=%s", (ann,))) == ["approved", "auto"]


def test_agent_readonly_cannot_write_extractions(conn):
    ann, rec, tid = _setup(conn, "03")
    thread, docs = load_thread(conn, str(ann), tid)
    with conn.transaction():
        conn.execute("set local role agent_readonly")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("insert into extractions (document_id, field, value) values (%s,'x','{}')", (next(iter(docs.values())),))

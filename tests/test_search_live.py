"""Live Postgres checks for hybrid search. Skip, naming the reason, when RCL_TEST_DATABASE_URL is unset."""
from __future__ import annotations

import os

import psycopg
import pytest

from recruiting_context_layer.search import StubEmbedder, to_pgvector
from recruiting_context_layer.search.db import embed_pending_chunks, hybrid_search, rank_people
from recruiting_context_layer.search.mcp import HybridRetriever
from tests.paths import MIGRATIONS_DIR
from tests.test_rls_live import _scratch_dsn

EMB = StubEmbedder(dim=384)


@pytest.fixture(scope="module")
def dsn(database_url):
    name = f"rcl_search_{os.getpid()}"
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
        has_vec = conn.execute("select 1 from pg_attribute where attrelid = 'chunks'::regclass "
                               "and attname = 'embedding_model'").fetchone()
    if not has_vec:
        pytest.skip("pgvector extension not available in this Postgres — vector search tests skipped")
    yield scratch
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{name}" with (force)')


@pytest.fixture
def conn(dsn):
    with psycopg.connect(dsn, autocommit=True) as c:
        yield c


def _person(conn, code):
    return conn.execute("insert into people (id_code, display_name) values (%s, %s) returning id", (code, code)).fetchone()[0]


def _chunk(conn, text, people, resolved=True, embed=True):
    doc = conn.execute("insert into documents (source, format, content) values ('gmail','plain',%s) returning id", (text,)).fetchone()[0]
    return conn.execute(
        "insert into chunks (document_id, seq, content, person_ids, resolved, source, embedding) "
        "values (%s, 0, %s, %s, %s, 'gmail', %s::vector) returning id",
        (doc, text, people, resolved, to_pgvector(EMB.encode([text])[0]) if embed else None)).fetchone()[0]


def test_person_scoped_hybrid_search_cites_chunks(conn):
    a, b = _person(conn, "C-300001"), _person(conn, "C-300002")
    ca = _chunk(conn, "alpha comp expectation two hundred base", [a])
    _chunk(conn, "alpha comp expectation three hundred base", [b])
    hits = hybrid_search(conn, EMB, "alpha comp base", person_id=str(a))
    assert [h.chunk_id for h in hits] == [str(ca)]
    assert hits[0].vector_rank == 1 and hits[0].fts_rank == 1 and hits[0].citation.document_id
    assert [p.person_id for p in rank_people(hits)] == [str(a)]


def test_unresolved_and_deleted_people_return_nothing(conn):
    a = _person(conn, "C-300003")
    _chunk(conn, "bravo unresolved chunk about nothing", [a], resolved=False)
    c = _chunk(conn, "bravo resolved chunk about nothing", [a])
    assert [h.chunk_id for h in hybrid_search(conn, EMB, "bravo nothing", person_id=str(a))] == [str(c)]
    conn.execute("update people set deleted_at = now() where id = %s", (a,))
    assert hybrid_search(conn, EMB, "bravo nothing", person_id=str(a)) == []
    assert all(str(a) not in h.person_ids for h in hybrid_search(conn, EMB, "bravo nothing", limit=50))


def test_merged_person_id_redirects(conn):
    old, new = _person(conn, "C-300004"), _person(conn, "C-300005")
    conn.execute("insert into person_redirects (old_person_id, new_person_id) values (%s, %s)", (old, new))
    cid = _chunk(conn, "charlie survivor chunk", [new])
    assert [h.chunk_id for h in hybrid_search(conn, EMB, "charlie survivor", person_id=str(old))] == [str(cid)]


def test_embed_pending_fills_vectors_and_model(conn):
    a = _person(conn, "C-300006")
    cid = _chunk(conn, "delta pending chunk", [a], embed=False)
    assert embed_pending_chunks(conn, EMB, batch_size=8) >= 1
    row = conn.execute("select embedding is not null, embedding_model from chunks where id = %s", (cid,)).fetchone()
    assert row == (True, EMB.name)


def test_mcp_retriever_returns_hits_with_dict_row_connection(dsn):
    from psycopg.rows import dict_row

    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as c:
        a = c.execute("insert into people (id_code, display_name) values ('C-300007','x') returning id").fetchone()["id"]
        doc = c.execute("insert into documents (source, format, content) values ('gmail','plain','echo seen') returning id").fetchone()["id"]
        c.execute("insert into chunks (document_id, seq, content, person_ids, resolved, embedding) values (%s,0,'echo seen',%s,true,%s::vector)",
                  (doc, [a], to_pgvector(EMB.encode(["echo seen"])[0])))
        hits = HybridRetriever(EMB).search_chunks(c, "echo", str(a), 5)
    assert len(hits) == 1 and hits[0].content == "echo seen" and hits[0].document_id == str(doc)


def test_agent_readonly_cannot_write_profiles_or_embeddings(conn):
    a = _person(conn, "C-300008")
    conn.execute("insert into person_profiles (person_id, profile_text, model) values (%s, 'p', 'm')", (a,))
    with conn.transaction():
        conn.execute("set local role agent_readonly")
        assert conn.execute("select count(*) from person_profiles").fetchone()[0] >= 1
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("set local role agent_readonly")
            conn.execute("insert into person_profiles (person_id, profile_text, model) values (gen_random_uuid(), 'x', 'm')")
    with pytest.raises(psycopg.Error):
        with conn.transaction():
            conn.execute("set local role agent_readonly")
            conn.execute("update person_profiles set profile_text = 'y'")
    assert conn.execute("select profile_text from person_profiles where person_id = %s", (a,)).fetchone()[0] == "p"

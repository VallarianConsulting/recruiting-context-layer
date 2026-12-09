"""Migration 0011 against a real Postgres: four domain vectors with HNSW indexes on person_profiles, read-only for the agent role.

Skips, naming the reason, when RCL_TEST_DATABASE_URL is unset (the ``database_url`` fixture) or pgvector is absent.
"""
from __future__ import annotations

import os
import re

import psycopg
import pytest

from recruiting_context_layer.matching import DOMAINS
from recruiting_context_layer.matching.store import domain_scores_sql, nearest_by_domain, upsert_domain_profile
from recruiting_context_layer.search import StubEmbedder
from tests.paths import MIGRATIONS_DIR
from tests.test_rls_live import _scratch_dsn

EMB = StubEmbedder(dim=384)
SQL = (MIGRATIONS_DIR / "0011_domain_profiles.sql").read_text()


def test_migration_text_adds_four_vectors_indexes_and_keeps_agent_select_only():
    """Static: holds even where the live tests skip."""
    for d in DOMAINS:
        assert f"add column if not exists {d}_embedding" in re.sub(r"\s+", " ", SQL)
        assert re.search(rf"hnsw \({d}_embedding vector_cosine_ops\)", SQL)
    assert "force row level security" in SQL
    agent = re.findall(r"create policy \w+ on person_profiles for (\w+) to agent_readonly", SQL)
    assert agent == ["select"]
    assert "grant select on person_profiles to agent_readonly" in SQL


@pytest.fixture(scope="module")
def conn(database_url):
    name = f"rcl_domains_{os.getpid()}"
    with psycopg.connect(database_url, autocommit=True) as c:
        c.execute(f'drop database if exists "{name}"')
        c.execute(f'create database "{name}"')
    scratch = _scratch_dsn(database_url, name)
    with psycopg.connect(scratch, autocommit=True) as c:
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            try:
                c.execute(path.read_text())
            except psycopg.Error:
                if path.name != "0005_vector.sql":
                    raise
        if not c.execute("select 1 from information_schema.columns where table_name = 'person_profiles' "
                         "and column_name = 'skills_embedding'").fetchone():
            pytest.skip("pgvector extension not available in this Postgres — domain profile tests skipped")
        yield c
    with psycopg.connect(database_url, autocommit=True) as c:
        c.execute(f'drop database if exists "{name}" with (force)')


def _person(conn, code):
    return conn.execute("insert into people (id_code, display_name) values (%s, 'x') returning id", (code,)).fetchone()[0]


def _vecs(**texts):
    return {d: EMB.encode([t])[0] for d, t in texts.items()}


def test_columns_and_hnsw_indexes_exist(conn):
    cols = {r[0] for r in conn.execute("select column_name from information_schema.columns where table_name = 'person_profiles'")}
    assert {f"{d}_{k}" for d in DOMAINS for k in ("text", "embedding")} <= cols
    idx = {r[0]: r[1] for r in conn.execute("select indexname, indexdef from pg_indexes where tablename = 'person_profiles'")}
    for d in DOMAINS:
        assert f"hnsw ({d}_embedding vector_cosine_ops)" in idx[f"person_profiles_{d}_idx"]


def test_upsert_then_per_domain_cosine_and_nearest(conn):
    a, b = _person(conn, "C-910001"), _person(conn, "C-910002")
    ta = {"skills": "treasury and M&A integration", "experience": "VP of Finance at Meridian", "wants": "open to relocating, $200k base"}
    tb = {"skills": "product roadmaps", "experience": "Director of Product at Harbor", "wants": "not relocating"}
    upsert_domain_profile(conn, a, "pa", ta, _vecs(**ta), EMB.name)
    upsert_domain_profile(conn, b, "pb", tb, _vecs(**tb), EMB.name)
    upsert_domain_profile(conn, a, "pa2", ta, _vecs(**ta), EMB.name)       # second write updates, never duplicates
    assert conn.execute("select count(*), max(profile_text) from person_profiles where person_id = %s", (a,)).fetchone() == (1, "pa2")
    q = _vecs(skills="treasury M&A integration", wants="open to relocating $200k base")
    s = domain_scores_sql(conn, q, a)
    assert s["skills"] > 0.7 and s["wants"] > 0.7
    assert domain_scores_sql(conn, _vecs(evidence="anything"), a) == {"evidence": None}      # a domain with no data is null
    assert nearest_by_domain(conn, "skills", q["skills"], limit=2)[0][0] == str(a)
    assert nearest_by_domain(conn, "wants", q["wants"], limit=2)[0][0] == str(a)
    with pytest.raises(ValueError):
        nearest_by_domain(conn, "hobbies", q["skills"])


def test_agent_readonly_reads_but_cannot_insert_or_update_domain_columns(conn):
    a = _person(conn, "C-910003")
    upsert_domain_profile(conn, a, "p", {"skills": "s"}, _vecs(skills="s"), "m")
    v = "[" + ",".join(["0.1"] * 384) + "]"
    with conn.transaction():
        conn.execute("set local role agent_readonly")
        assert conn.execute("select count(skills_embedding) from person_profiles where person_id = %s", (a,)).fetchone()[0] == 1
    with pytest.raises(psycopg.Error) as ins:
        with conn.transaction():
            conn.execute("set local role agent_readonly")
            conn.execute("insert into person_profiles (person_id, profile_text, model, wants_embedding) "
                         "values (gen_random_uuid(), 'x', 'm', %s::vector)", (v,))
    assert "permission denied" in str(ins.value) or "row-level security" in str(ins.value)
    with pytest.raises(psycopg.Error) as upd:
        with conn.transaction():
            conn.execute("set local role agent_readonly")
            conn.execute("update person_profiles set evidence_embedding = %s::vector, evidence_text = 'y'", (v,))
    assert "permission denied" in str(upd.value) or "row-level security" in str(upd.value)
    assert conn.execute("select evidence_text, evidence_embedding is null from person_profiles where person_id = %s", (a,)).fetchone() == (None, True)


def test_rls_is_on_and_forced_for_person_profiles(conn):
    assert conn.execute("select relrowsecurity, relforcerowsecurity from pg_class where relname = 'person_profiles'").fetchone() == (True, True)
    pols = conn.execute("select polname, polcmd, pg_get_userbyid(unnest(polroles)) from pg_policy "
                        "where polrelid = 'person_profiles'::regclass").fetchall()
    assert [p[1] for p in pols if p[2] == "agent_readonly"] == ["r"]

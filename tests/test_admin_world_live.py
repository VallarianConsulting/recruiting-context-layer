"""Delete-everywhere on a whole generated world, after the real pipeline ran (the same world the pipeline end-to-end
test builds): the person is in every table the pipeline fills, and afterwards in none of them. Nobody else changes.

Skips, naming the reason, when RCL_TEST_DATABASE_URL is unset or pgvector / splink are absent.
"""

from __future__ import annotations

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("jinja2")
pytest.importorskip("multipart")
pytest.importorskip("splink")

import psycopg  # noqa: E402

from recruiting_context_layer.admin import db as admin_db_mod  # noqa: E402
from recruiting_context_layer.admin import erase  # noqa: E402
from recruiting_context_layer.pipeline import run_downstream  # noqa: E402
from recruiting_context_layer.search.db import hybrid_search  # noqa: E402
from tests.admin_support import EMB, q  # noqa: E402
from tests.test_pipeline_world import (RuleLLM, build_world, drop_db, has_pgvector, land, scratch_db,  # noqa: E402
                                       seed_searches)


@pytest.fixture(scope="module")
def world_db(database_url, tmp_path_factory):
    name, dsn = scratch_db(database_url, "adminworld")
    if not has_pgvector(dsn):
        drop_db(database_url, name)
        pytest.skip("pgvector extension not available in this Postgres: the pipeline's vectors need it")
    world = build_world(tmp_path_factory.mktemp("adminworld"))
    land(dsn, world)
    with psycopg.connect(dsn) as conn:
        seed_searches(conn, world)
    with psycopg.connect(dsn) as conn:
        result = run_downstream(conn, embedder=EMB, llm=RuleLLM())
    assert result.ok, result.errors
    yield dsn
    drop_db(database_url, name)


def totals(dsn: str) -> dict:
    tables = ("people", "identities", "documents", "chunks", "extractions", "scores", "person_profiles", "raw_records", "interactions")
    return {t: q(dsn, f"select count(*) from {t}")[0][0] for t in tables}


def test_delete_everywhere_on_a_pipeline_built_world(world_db):
    dsn = world_db
    # someone who has a Lever record, was scored, spoke on a call and has facts
    row = q(dsn, "select p.id::text from people p where exists (select 1 from scores s where s.person_id = p.id) "
                 "and exists (select 1 from extractions e where e.person_id = p.id) "
                 "and exists (select 1 from identities i where i.person_id = p.id and i.source in ('zoom','corecruit')) "
                 "and exists (select 1 from identities i where i.person_id = p.id and i.source = 'lever') order by p.id_code limit 1")
    assert row, "the generated world should contain a scored candidate who spoke on a call"
    victim = row[0][0]
    name = q(dsn, "select display_name from people where id = %s", victim)[0][0]
    all_before = totals(dsn)
    with admin_db_mod.write(dsn) as conn:
        scope = erase.build_scope(conn, victim)
        before = erase.footprint(conn, scope)
    print("WORLD DELETE BEFORE", {k: v for k, v in before.items() if v})
    assert before["people"] >= 1 and before["identities (source records)"] >= 2 and before["chunks"] > 0
    assert before["chunk vectors"] > 0 and before["extractions"] > 0 and before["scores"] > 0 and before["profile vectors"] > 0
    assert before["landed raw records"] > 0 and before["documents"] > 0
    with admin_db_mod.write(dsn) as conn:
        res = erase.delete_everywhere(conn, victim, actor="test")
    print("WORLD DELETE AFTER ", res["after"])
    assert all(v == 0 for v in res["after"].values()), res["after"]
    # an independent recount, not the function's own scope
    ids = res["scope"].person_ids
    assert q(dsn, "select count(*) from people where id = any(%s::uuid[])", ids)[0][0] == 0
    assert q(dsn, "select count(*) from chunks where person_ids && %s::uuid[]", ids)[0][0] == 0
    assert q(dsn, "select count(*) from extractions where person_id = any(%s::uuid[])", ids)[0][0] == 0
    assert q(dsn, "select count(*) from scores where person_id = any(%s::uuid[])", ids)[0][0] == 0
    assert q(dsn, "select count(*) from person_profiles where person_id = any(%s::uuid[])", ids)[0][0] == 0
    assert q(dsn, "select count(*) from identities where person_id = any(%s::uuid[])", ids)[0][0] == 0
    assert q(dsn, "select count(*) from chunks where content ilike %s", f"%{name}%")[0][0] == 0
    for email in res["scope"].emails:
        assert q(dsn, "select count(*) from raw_records where payload::text ilike %s", f"%{email}%")[0][0] == 0
        assert q(dsn, "select count(*) from chunks where content ilike %s", f"%{email}%")[0][0] == 0
    # the rest of the world is intact: only rows that belonged to them went
    after = totals(dsn)
    assert after["people"] == all_before["people"] - len(ids)
    assert all_before["chunks"] - after["chunks"] == before["chunks"]
    assert after["people"] > 100
    # search cannot return them, by the library's own function
    with psycopg.connect(dsn) as conn:
        hits = hybrid_search(conn, EMB, name, limit=50)
        assert not [h for h in hits if set(h.person_ids) & set(ids)]
    # the pipeline run again does not bring them back (nothing new landed)
    with psycopg.connect(dsn) as conn:
        again = run_downstream(conn, embedder=EMB, llm=RuleLLM())
    assert again.ok, again.errors
    assert q(dsn, "select count(*) from people where id = any(%s::uuid[])", ids)[0][0] == 0
    assert q(dsn, "select count(*) from person_profiles where person_id = any(%s::uuid[])", ids)[0][0] == 0

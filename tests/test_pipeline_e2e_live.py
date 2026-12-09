"""End to end on a small generated world: land it through the real connectors, run the downstream pipeline once, and
check every stage's output; then run it again and check nothing changes.

Identity resolution is the real one (Splink), the chunkers, the extractor, the embedding SQL, the profile builder and
the matcher are the real ones. Only the two network-bound pieces are stubbed: the model (a rule-based stand-in that
answers the extraction schema) and the embedder (the deterministic hashing embedder).

Skips, naming the reason, when RCL_TEST_DATABASE_URL is unset (the `database_url` fixture) or pgvector is absent.
"""

from __future__ import annotations

import psycopg
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("splink")

from recruiting_context_layer.matching import StubReranker  # noqa: E402
from recruiting_context_layer.pipeline import load_open_searches, match_search, run_downstream  # noqa: E402
from recruiting_context_layer.search import MODEL_DIM, StubEmbedder  # noqa: E402
from tests.test_pipeline_world import (RuleLLM, build_world, drop_db, has_pgvector, land,  # noqa: E402
                                       scratch_db, seed_searches)

EMB = StubEmbedder(dim=MODEL_DIM)

SNAPSHOT = {
    "people": "select id, id_code, display_name from people order by id_code",
    "identities": "select source, source_record_id, person_id from identities order by 1, 2",
    "chunks": "select id, document_id, seq, content, person_ids, resolved, md5(embedding::text), embedding_model from chunks order by id",
    "extractions": "select id, person_id, field, value, review_state from extractions order by id",
    "profiles": "select person_id, profile_text, md5(embedding::text), md5(skills_embedding::text), updated_at from person_profiles order by person_id",
    "scores": "select person_id, search_id, score, model_version, rationale, scored_at from scores order by 1, 2",
    "state": "select stage, key, signature, status, updated_at from pipeline_state order by 1, 2",
    "audit": "select count(*) from audit_log",
    "review": "select count(*) from identity_review",
}


def snapshot(dsn: str) -> dict:
    with psycopg.connect(dsn, autocommit=True) as c:
        return {k: c.execute(q).fetchall() for k, q in SNAPSHOT.items()}


@pytest.fixture(scope="module")
def pipeline_db(database_url, tmp_path_factory):
    name, dsn = scratch_db(database_url, "e2e")
    if not has_pgvector(dsn):
        drop_db(database_url, name)
        pytest.skip("pgvector extension not available in this Postgres: embeddings, profiles and matching need it")
    world = build_world(tmp_path_factory.mktemp("world"))
    land(dsn, world)
    with psycopg.connect(dsn) as conn:
        seed_searches(conn, world)
    yield dsn, world
    drop_db(database_url, name)


@pytest.fixture(scope="module")
def first_run(pipeline_db):
    dsn, _ = pipeline_db
    llm = RuleLLM()
    with psycopg.connect(dsn) as conn:
        result = run_downstream(conn, embedder=EMB, llm=llm)
    return result, llm, snapshot(dsn)


def q(dsn: str, sql: str, *args):
    with psycopg.connect(dsn, autocommit=True) as c:
        return c.execute(sql, args or None).fetchall()


def test_every_stage_ran_without_error(first_run):
    result, _llm, _ = first_run
    assert result.ok, result.errors
    assert {n: r.processed > 0 for n, r in result.stages.items()} == {
        "identity": True, "chunks": True, "extraction": True, "embeddings": True, "profiles": True, "rescore": True}
    assert result.stages["identity"].details["scorer"] == "splink"


def test_identity_links_every_record_and_transcript_speakers_join_candidates(pipeline_db, first_run):
    dsn, world = pipeline_db
    assert q(dsn, "select count(*) from identities where person_id is null and display_name is not null")[0][0] == 0
    assert q(dsn, "select count(*) from people")[0][0] > 0
    # at least some transcript speakers were merged into a person who also has a Lever record
    assert q(dsn, "select count(distinct x.person_id) from identities x join identities l on l.person_id = x.person_id "
                  "and l.source = 'lever' where x.source in ('zoom', 'corecruit')")[0][0] > 0
    assert q(dsn, "select count(*) from audit_log where action = 'person.created'")[0][0] > 0


def test_chunks_exist_with_person_ids(pipeline_db, first_run):
    dsn, world = pipeline_db
    assert q(dsn, "select count(*) from documents")[0][0] > world.n_transcripts   # transcripts plus the Lever notes
    n, tagged, resolved = q(dsn, "select count(*), count(*) filter (where cardinality(person_ids) > 0), "
                                 "count(*) filter (where resolved) from chunks")[0]
    assert n > 0 and tagged == n and resolved > 0
    assert q(dsn, "select count(*) from chunks where source = 'zoom' or source = 'corecruit'")[0][0] > 0
    # every document has a chunk-stage signature
    assert q(dsn, "select count(*) from documents d where not exists "
                  "(select 1 from pipeline_state s where s.stage = 'chunk' and s.key = d.id::text)")[0][0] == 0


def test_extraction_rows_exist_and_cite_chunks(pipeline_db, first_run):
    dsn, _ = pipeline_db
    _result, llm, _ = first_run
    assert llm.calls > 0
    rows = q(dsn, "select field, value, chunk_id is not null, person_id is not null from extractions")
    assert rows and all(r[2] and r[3] for r in rows)
    assert {"current_company", "current_title"} <= {r[0] for r in rows}
    # a person extraction only comes from threads they spoke in: nothing about the recruiter
    assert q(dsn, "select count(*) from extractions e where not exists (select 1 from identities l "
                  "where l.person_id = e.person_id and l.source = 'lever')")[0][0] == 0


def test_embeddings_exist(pipeline_db, first_run):
    dsn, _ = pipeline_db
    n, embedded = q(dsn, "select count(*) filter (where resolved), count(*) filter (where resolved and embedding is not null) from chunks")[0]
    assert n > 0 and embedded == n
    assert q(dsn, "select distinct embedding_model from chunks where embedding is not null") == [(EMB.name,)]


def test_person_profiles_exist_from_extraction_facts(pipeline_db, first_run):
    dsn, _ = pipeline_db
    n, with_vec = q(dsn, "select count(*), count(*) filter (where embedding is not null and skills_embedding is not null "
                         "or experience_embedding is not null) from person_profiles")[0]
    assert n > 0 and with_vec == n
    text = q(dsn, "select profile_text from person_profiles where profile_text ilike '%Current employer:%' limit 1")
    assert text, "profile text should carry facts read from the extraction rows"


def test_a_match_for_a_search_returns_ranked_candidates(pipeline_db, first_run):
    dsn, _ = pipeline_db
    with psycopg.connect(dsn) as conn:
        search = load_open_searches(conn)[0]
        matches = match_search(conn, EMB, search, limit=10, reranker=None)
    assert 1 < len(matches) <= 10
    # stored rank follows the list order; scores never exceed the best
    stored = q(dsn, "select person_id::text, (rationale->>'rank')::int from scores where search_id = %s::uuid order by 2", search.search_id)
    assert [p for p, _ in stored][:len(matches)] == [m.person_id for m in matches]
    scores = q(dsn, "select score, rationale->>'summary', jsonb_array_length(rationale->'facts') from scores "
                    "where search_id = %s::uuid order by (rationale->>'rank')::int", search.search_id)
    assert all(0 <= float(s[0]) <= 100 for s in scores)
    assert scores[0][1]   # the self-explaining summary
    cos = [float(r[0]) for r in q(dsn, "select rationale->>'cosine' from scores where search_id = %s::uuid "
                                       "order by (rationale->>'rank')::int", search.search_id)]
    flagged = q(dsn, "select count(*) from scores where search_id = %s::uuid and jsonb_array_length(rationale->'flags') > 0", search.search_id)[0][0]
    if not flagged:
        assert cos == sorted(cos, reverse=True)   # no hard-rule flag moved anyone: rank order is cosine order


def test_every_open_search_is_scored(pipeline_db, first_run):
    dsn, world = pipeline_db
    assert q(dsn, "select count(distinct search_id) from scores")[0][0] == len(world.searches)


def test_rerunning_changes_nothing(pipeline_db, first_run):
    dsn, _ = pipeline_db
    _result, llm, before = first_run
    calls = llm.calls
    with psycopg.connect(dsn) as conn:
        again = run_downstream(conn, embedder=EMB, llm=llm)
    assert again.ok, again.errors
    assert not again.changed, {n: r.as_dict() for n, r in again.stages.items() if r.changed}
    assert llm.calls == calls, "an unchanged thread must not call the model again"
    assert snapshot(dsn) == before


def test_new_data_is_picked_up_incrementally(pipeline_db, first_run):
    """A new Lever note lands: only its document is chunked, and the pipeline does the rest by itself."""
    dsn, world = pipeline_db
    before = snapshot(dsn)
    with psycopg.connect(dsn, autocommit=True) as c:
        opp = c.execute("select source_record_id from identities where source = 'lever' order by 1 limit 1").fetchone()[0]
        iid = c.execute("insert into interactions (kind, occurred_at, subject, participants, source, source_record_id) "
                        "values ('call_note', now(), 'Follow-up', %s::jsonb, 'lever', %s) returning id",
                        ('[{"source": "lever", "source_record_id": "%s"}]' % opp, f"{opp}/late-note")).fetchone()[0]
        c.execute("insert into documents (interaction_id, source, source_record_id, format, title, content, occurred_at) "
                  "values (%s, 'lever', %s, 'plain', 'Follow-up', 'Called back, still interested.', now())", (iid, f"{opp}/late-note"))
    llm = RuleLLM()
    with psycopg.connect(dsn) as conn:
        res = run_downstream(conn, embedder=EMB, llm=llm)
    assert res.ok, res.errors
    assert res.stages["chunks"].processed == 1
    assert res.stages["embeddings"].processed == 1
    assert res.stages["identity"].processed == 0 and llm.calls == 0
    after = snapshot(dsn)
    assert len(after["chunks"]) == len(before["chunks"]) + 1
    assert after["extractions"] == before["extractions"]

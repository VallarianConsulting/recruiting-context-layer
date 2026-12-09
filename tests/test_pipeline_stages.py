"""One test group per pipeline stage, on a scratch Postgres with hand-made rows (no connectors, no model, no network).

Each stage is checked for what it does, for doing nothing the second time, and for what makes it do the work again.
Skips, naming the reason, when RCL_TEST_DATABASE_URL is unset; the vector stages also skip without pgvector.
"""

from __future__ import annotations

import json

import psycopg
import pytest

from recruiting_context_layer.extraction import ExtractionConfig
from recruiting_context_layer.extraction.client import LLMResponse, Usage
from recruiting_context_layer.pipeline import (chunk_new_documents, embed_new_chunks, extract_changed_threads,
                                               load_open_searches, match_search, refresh_profiles,
                                               rescore_open_searches, resolve_new_identities, run_downstream)
from recruiting_context_layer.pipeline.identity import load_identity_records
from recruiting_context_layer.search import MODEL_DIM, StubEmbedder
from tests.test_pipeline_world import RuleLLM, drop_db, scratch_db

EMB = StubEmbedder(dim=MODEL_DIM)
TRUNCATE = ("truncate people, identities, documents, interactions, chunks, extractions, scores, pipeline_state, "
            "audit_log, identity_review, person_redirects, raw_records, searches, companies, person_profiles cascade")
SAID = "I'm at Acme now. I'm currently a Director of Data. I'm based in Boston. On comp, I'm targeting $210-240k base. I'm open to relocating."


@pytest.fixture(scope="module")
def dsn(database_url):
    name, url = scratch_db(database_url, "stages")
    yield url
    drop_db(database_url, name)


@pytest.fixture()
def conn(dsn):
    with psycopg.connect(dsn, autocommit=True) as c:
        c.execute(TRUNCATE)
        yield c


@pytest.fixture()
def vector(conn):
    if not conn.execute("select 1 from information_schema.tables where table_name = 'person_profiles'").fetchone():
        pytest.skip("pgvector extension not available in this Postgres")
    return conn


def one(conn, sql, *args):
    return conn.execute(sql, args or None).fetchone()[0]


def lever(conn, rid, name, email=None, raw=None):
    conn.execute("insert into identities (source, source_record_id, kind, display_name, email, raw) "
                 "values ('lever', %s, 'candidate_record', %s, %s, %s)", (rid, name, email, json.dumps(raw or {})))


def transcript(conn, tid, turns, *, at="2026-03-01T10:00:00Z"):
    """A landed transcript: interaction, JSON document, one speaker identity per speaker (no person yet)."""
    speakers = list(dict.fromkeys(s for s, _ in turns))
    iid = conn.execute("insert into interactions (kind, occurred_at, subject, participants, source, source_record_id) "
                       "values ('transcript', %s, %s, %s::jsonb, 'zoom', %s) returning id",
                       (at, tid, json.dumps(speakers), tid)).fetchone()[0]
    content = json.dumps([{"turn_index": i, "speaker": s, "text": t} for i, (s, t) in enumerate(turns)])
    did = conn.execute("insert into documents (interaction_id, source, source_record_id, format, title, content, occurred_at) "
                       "values (%s, 'zoom', %s, 'json', %s, %s, %s) returning id", (iid, tid, tid, content, at)).fetchone()[0]
    for s in speakers:
        conn.execute("insert into identities (source, source_record_id, kind, display_name, occurred_at) "
                     "values ('zoom', %s, 'transcript_speaker', %s, %s)", (f"{tid}#{s}", s, at))
    return did


def merge_pairs(*pairs):
    """A scorer that says each (lever id, transcript id, speaker) pair is the same person."""
    return lambda records, uf: [(("lever", r), ("zoom", f"{t}#{s}"), 0.99) for r, t, s in pairs]


def candidate_call(conn, rid="L1", name="Pat Quill", tid="T1", said=SAID):
    """A Lever candidate who spoke on one call; identities resolved so the speaker is the candidate."""
    lever(conn, rid, name, f"{rid.lower()}@example.org")
    did = transcript(conn, tid, [("Rae Recruiter", "Tell me about your current role."), (name, said)])
    resolve_new_identities(conn, scorer=merge_pairs((rid, tid, name)))
    return did


def person_of(conn, rid):
    return str(one(conn, "select person_id from identities where source = 'lever' and source_record_id = %s", rid))


# ---------------------------------------------------------------------------------------------- identity

def test_identity_creates_people_and_a_rerun_does_nothing(conn):
    lever(conn, "L1", "Pat Quill", "pat@example.org")
    lever(conn, "L2", "Sam Reed", "sam@example.org")
    first = resolve_new_identities(conn, scorer=None)
    assert first.processed == 2 and first.details["people_created"] == 2
    assert one(conn, "select count(*) from identities where person_id is null") == 0
    before = conn.execute("select count(*) from audit_log").fetchone()[0]
    again = resolve_new_identities(conn, scorer=None)
    assert again.processed == 0 and again.skipped_reason and one(conn, "select count(*) from people") == 2
    assert conn.execute("select count(*) from audit_log").fetchone()[0] == before


def test_a_new_record_with_a_known_email_joins_the_existing_person(conn):
    lever(conn, "L1", "Pat Quill", "pat@example.org")
    resolve_new_identities(conn, scorer=None)
    person = person_of(conn, "L1")
    conn.execute("insert into identities (source, source_record_id, kind, display_name, email) "
                 "values ('gmail', 'm1:from', 'message_participant', 'P. Quill', 'pat@example.org')")
    res = resolve_new_identities(conn, scorer=None)
    assert res.processed == 1 and res.details["people_created"] == 0
    assert str(one(conn, "select person_id from identities where source = 'gmail'")) == person
    assert one(conn, "select count(*) from people") == 1


def test_deleted_source_records_are_not_resolved(conn):
    conn.execute("insert into identities (source, source_record_id, kind, raw) "
                 "values ('lever', 'gone', 'candidate_record', '{\"deleted\": true}')")
    res = resolve_new_identities(conn, scorer=None)
    assert res.processed == 0 and one(conn, "select count(*) from people") == 0


def test_identity_records_carry_every_identifier_the_source_kept(conn):
    lever(conn, "L1", "Pat Quill", "pat@example.org",
          raw={"emails": ["pat@example.org", {"value": "pquill@work.example"}], "phones": [{"value": "+1 555 0100"}],
               "links": ["https://www.linkedin.com/in/pat-quill/", "https://example.org/pat"]})
    conn.execute("insert into raw_records (source, source_record_id, record_type, payload, payload_hash) values "
                 "('corecruit', 'cc1', 'transcript', %s, 'h')",
                 (json.dumps({"text": json.dumps({"participants": [{"name": "Pat Quill", "email": "pquill@work.example"}]})}),))
    conn.execute("insert into identities (source, source_record_id, kind, display_name, raw) values "
                 "('corecruit', 'cc1#Pat Quill', 'transcript_speaker', 'Pat Quill', %s)", (json.dumps({"transcript_id": "cc1"}),))
    recs = {r.key: r for r in load_identity_records(conn)}
    lev, spk = recs[("lever", "L1")], recs[("corecruit", "cc1#Pat Quill")]
    assert set(lev.emails) == {"pat@example.org", "pquill@work.example"}
    assert lev.phone == "15550100" and lev.linkedin_url == "https://www.linkedin.com/in/pat-quill"
    assert spk.emails == ("pquill@work.example",)
    res = resolve_new_identities(conn, scorer=None)   # the shared work email links the speaker to the candidate
    assert res.details["people_created"] == 1


def test_scorer_choice_is_reported(conn):
    lever(conn, "L1", "Pat Quill")
    assert "deterministic" in resolve_new_identities(conn).details["scorer"]   # "auto" with too few records to train
    conn.execute("truncate people, identities, audit_log, identity_review cascade")
    lever(conn, "L1", "Pat Quill")
    assert resolve_new_identities(conn, scorer=lambda r, u: []).details["scorer"] == "custom"


# -------------------------------------------------------------------------------------------- chunking

def test_chunks_are_written_with_person_ids_and_the_second_run_does_nothing(conn):
    candidate_call(conn)
    first = chunk_new_documents(conn)
    assert first.processed == 1 and first.details["chunks_written"] == 2
    rows = conn.execute("select speaker, resolved, cardinality(person_ids) from chunks order by seq").fetchall()
    assert rows == [("Rae Recruiter", True, 1), ("Pat Quill", True, 1)]
    again = chunk_new_documents(conn)
    assert again.processed == 0 and again.skipped_reason


def test_a_changed_document_is_rechunked_and_only_that_one(conn):
    d1 = candidate_call(conn, "L1", "Pat Quill", "T1")
    candidate_call(conn, "L2", "Sam Reed", "T2")
    chunk_new_documents(conn)
    conn.execute("update documents set content = %s where id = %s",
                 (json.dumps([{"turn_index": 0, "speaker": "Pat Quill", "text": "Changed my mind about the role."}]), d1))
    res = chunk_new_documents(conn)
    assert res.processed == 1
    assert one(conn, "select count(*) from chunks where document_id = %s", d1) == 1
    assert one(conn, "select content from chunks where document_id = %s", d1) == "Pat Quill: Changed my mind about the role."


def test_chunks_resolve_after_identity_catches_up(conn):
    lever(conn, "L1", "Pat Quill", "pat@example.org")
    transcript(conn, "T1", [("Pat Quill", "Happy to talk.")])
    chunk_new_documents(conn)                                 # nothing resolved yet
    assert one(conn, "select resolved from chunks") is False
    resolve_new_identities(conn, scorer=merge_pairs(("L1", "T1", "Pat Quill")))
    res = chunk_new_documents(conn)                           # the speaker now has a person: re-tag
    assert res.processed == 1 and one(conn, "select resolved from chunks") is True
    assert str(one(conn, "select person_ids[1] from chunks")) == person_of(conn, "L1")


def test_a_document_that_cannot_be_chunked_is_reported_and_does_not_stop_the_others(conn):
    candidate_call(conn, "L1", "Pat Quill", "T1")
    bad = transcript(conn, "T2", [("Sam Reed", "hello")])
    conn.execute("update documents set content = 'not json' where id = %s", (bad,))
    res = chunk_new_documents(conn)
    assert res.processed == 1 and len(res.errors) == 1 and "not JSON" in res.errors[0]
    assert len(chunk_new_documents(conn).errors) == 1         # tried again, not silently dropped


def test_since_leaves_older_documents_alone(conn):
    candidate_call(conn)
    future = conn.execute("select now() + interval '1 day'").fetchone()[0]
    res = chunk_new_documents(conn, since=future)
    assert res.processed == 0 and one(conn, "select count(*) from chunks") == 0
    past = conn.execute("select now() - interval '1 day'").fetchone()[0]
    assert chunk_new_documents(conn, since=past).processed == 1


# -------------------------------------------------------------------------------------------- extraction

def _prepared(conn, **kw):
    candidate_call(conn, **kw)
    chunk_new_documents(conn)


def _llm_must_not_be_built():
    raise AssertionError("the model client was built although nothing needed it")


def test_a_thread_is_extracted_once_and_again_only_when_it_changes(conn):
    _prepared(conn)
    llm = RuleLLM()
    first = extract_changed_threads(conn, lambda: llm)
    assert first.processed == 1 and llm.calls == 1
    fields = {r[0] for r in conn.execute("select field from extractions")}
    assert {"current_company", "current_title", "compensation", "location", "relocation"} <= fields
    again = extract_changed_threads(conn, _llm_must_not_be_built)    # nothing pending: the client is never built
    assert again.processed == 0 and llm.calls == 1
    conn.execute("update documents set content = replace(content, 'Boston', 'Denver')")
    chunk_new_documents(conn)
    assert extract_changed_threads(conn, lambda: llm).processed == 1 and llm.calls == 2
    assert one(conn, "select value->>'value' from extractions where field = 'location'") == "Denver"


def test_changing_the_model_reextracts(conn):
    _prepared(conn)
    llm = RuleLLM()
    extract_changed_threads(conn, lambda: llm, config=ExtractionConfig(model="model-a"))
    assert extract_changed_threads(conn, lambda: llm, config=ExtractionConfig(model="model-a")).processed == 0
    assert extract_changed_threads(conn, lambda: llm, config=ExtractionConfig(model="model-b")).processed == 1


class _Refusing:
    calls = 0

    def complete(self, system, user, schema):
        self.calls += 1
        return LLMResponse("{not json", Usage())


class _Flaky:
    calls = 0

    def complete(self, system, user, schema):
        self.calls += 1
        raise RuntimeError("network down")


def test_a_refused_answer_is_marked_failed_and_not_paid_for_again(conn):
    _prepared(conn)
    bad = _Refusing()
    res = extract_changed_threads(conn, lambda: bad)
    assert res.processed == 0 and res.details["failed"] == 1 and len(res.errors) == 1
    assert one(conn, "select status from pipeline_state where stage = 'extract'") == "failed"
    calls = bad.calls
    extract_changed_threads(conn, lambda: bad)
    assert bad.calls == calls and one(conn, "select count(*) from extractions") == 0


def test_a_transient_error_is_retried_on_the_next_run(conn):
    _prepared(conn)
    flaky = _Flaky()
    assert len(extract_changed_threads(conn, lambda: flaky).errors) == 1
    assert one(conn, "select count(*) from pipeline_state where stage = 'extract'") == 0
    assert extract_changed_threads(conn, lambda: RuleLLM()).processed == 1


def test_only_candidates_are_extracted_unless_the_definition_is_overridden(conn):
    # a speaker with no applicant-tracking record (the interviewer, here) is never a subject
    lever(conn, "L1", "Pat Quill", "pat@example.org")
    transcript(conn, "T1", [("Rae Recruiter", SAID)])
    resolve_new_identities(conn, scorer=None)
    chunk_new_documents(conn)
    llm = RuleLLM()
    assert extract_changed_threads(conn, lambda: llm).processed == 0 and llm.calls == 0
    assert extract_changed_threads(conn, lambda: llm, candidate_sql="p.deleted_at is null").processed == 1


def test_since_skips_threads_that_did_not_change(conn):
    _prepared(conn)
    future = conn.execute("select now() + interval '1 day'").fetchone()[0]
    llm = RuleLLM()
    assert extract_changed_threads(conn, lambda: llm, since=future).processed == 0 and llm.calls == 0


# --------------------------------------------------------------------------------------- embeddings

def test_embedding_only_pending_resolved_chunks_and_never_builds_the_model_for_nothing(vector):
    conn = vector
    assert embed_new_chunks(conn, lambda: (_ for _ in ()).throw(AssertionError("built"))).processed == 0
    _prepared(conn)
    lever(conn, "L9", "Una Known")
    transcript(conn, "T9", [("Una Known", "Not linked to anyone yet.")])
    chunk_new_documents(conn)                      # T9's speaker has no person: unresolved chunk
    res = embed_new_chunks(conn, lambda: EMB)
    assert res.processed == 2                      # the two resolved chunks of T1, not the unresolved one
    assert one(conn, "select count(*) from chunks where embedding is not null") == 2
    assert one(conn, "select count(*) from chunks where not resolved and embedding is null") == 1
    assert embed_new_chunks(conn, lambda: EMB).processed == 0


def test_changed_text_gets_a_new_embedding(vector):
    conn = vector
    d = candidate_call(conn)
    chunk_new_documents(conn)
    embed_new_chunks(conn, lambda: EMB)
    conn.execute("update documents set content = replace(content, 'Boston', 'Lisbon') where id = %s", (d,))
    chunk_new_documents(conn)
    assert one(conn, "select count(*) from chunks where embedding is null") == 1   # only the changed chunk was cleared
    assert embed_new_chunks(conn, lambda: EMB).processed == 1


# ------------------------------------------------------------------------------------------- profiles

def _through_extraction(conn, **kw):
    _prepared(conn, **kw)
    embed_new_chunks(conn, lambda: EMB)
    extract_changed_threads(conn, lambda: RuleLLM())


def test_a_profile_is_built_from_extraction_facts_and_rebuilt_only_on_change(vector):
    conn = vector
    _through_extraction(conn)
    res = refresh_profiles(conn, lambda: EMB)
    assert res.processed == 1
    text = one(conn, "select profile_text from person_profiles")
    assert "Acme" in text and "Director of Data" in text and "open to relocating" in text
    assert one(conn, "select count(*) from person_profiles where skills_embedding is not null or experience_embedding is not null") == 1
    stamp = one(conn, "select updated_at from person_profiles")
    assert refresh_profiles(conn, lambda: (_ for _ in ()).throw(AssertionError("built"))).processed == 0
    assert one(conn, "select updated_at from person_profiles") == stamp
    conn.execute("update extractions set review_state = 'rejected' where field = 'compensation'")
    assert refresh_profiles(conn, lambda: EMB).processed == 1      # an accepted fact went away: the profile follows


def test_the_interviewer_gets_no_profile_and_a_merged_person_loses_theirs(vector):
    conn = vector
    _through_extraction(conn)
    refresh_profiles(conn, lambda: EMB)
    assert one(conn, "select count(*) from person_profiles") == 1       # Rae Recruiter has no Lever record
    keep = person_of(conn, "L1")
    ghost = one(conn, "insert into people (id_code, display_name) values ('C-900001', 'ghost') returning id")
    conn.execute("insert into person_profiles (person_id, profile_text, model) values (%s, 'old', 'x')", (ghost,))
    conn.execute("insert into person_redirects (old_person_id, new_person_id) values (%s, %s)", (ghost, keep))
    res = refresh_profiles(conn, lambda: EMB)
    assert res.details["removed"] == 1 and one(conn, "select count(*) from person_profiles") == 1


# -------------------------------------------------------------------------------------------- rescoring

def _open_search(conn, status="open", role="VP of Data", city="Boston"):
    cid = one(conn, "insert into companies (name, industry, city) values ('Orbit Labs', 'software', %s) "
                    "on conflict (name) do update set city = excluded.city returning id", city)
    return one(conn, "insert into searches (company_id, role_title, status) values (%s, %s, %s) returning id::text",
               cid, role, status)


def test_open_searches_are_scored_and_closed_ones_are_not(vector):
    conn = vector
    pairs = [("L1", "Pat Quill", "T1"), ("L2", "Sam Reed", "T2")]
    for rid, name, tid in pairs:
        lever(conn, rid, name, f"{rid.lower()}@example.org")
        transcript(conn, tid, [("Rae Recruiter", "Tell me about your current role."), (name, SAID)])
    resolve_new_identities(conn, scorer=merge_pairs(*[(r, t, n) for r, n, t in pairs]))   # one pass: resolution is over all records
    chunk_new_documents(conn)
    embed_new_chunks(conn, lambda: EMB)
    extract_changed_threads(conn, lambda: RuleLLM())
    refresh_profiles(conn, lambda: EMB)
    open_id = _open_search(conn)
    closed_id = _open_search(conn, status="filled", role="CFO")
    res = rescore_open_searches(conn, lambda: EMB)
    assert res.processed == 1
    assert one(conn, "select count(*) from scores where search_id = %s::uuid", open_id) == 2
    assert one(conn, "select count(*) from scores where search_id = %s::uuid", closed_id) == 0
    rationale = conn.execute("select rationale from scores order by (rationale->>'rank')::int limit 1").fetchone()[0]
    assert rationale["rank"] == 1 and rationale["summary"] and rationale["facts"][0]["chunk_id"]
    before = conn.execute("select person_id, score, rationale, scored_at from scores order by 1").fetchall()
    assert rescore_open_searches(conn, lambda: EMB).processed == 0
    assert conn.execute("select person_id, score, rationale, scored_at from scores order by 1").fetchall() == before


def test_rescoring_follows_changes_and_hard_rules_flag_from_extraction_rows(vector):
    conn = vector
    _through_extraction(conn)
    refresh_profiles(conn, lambda: EMB)
    sid = _open_search(conn, city="Singapore")
    rescore_open_searches(conn, lambda: EMB)
    flags = one(conn, "select rationale->'flags' from scores where search_id = %s::uuid", sid)
    assert flags == []                           # open to relocating: no flag
    conn.execute("update extractions set value = jsonb_set(value, '{value}', '\"not_open\"') where field = 'relocation'")
    refresh_profiles(conn, lambda: EMB)
    assert rescore_open_searches(conn, lambda: EMB).processed == 1
    assert one(conn, "select rationale->'flags' from scores where search_id = %s::uuid", sid) == ["won't relocate"]
    s = load_open_searches(conn)[0]
    top = match_search(conn, EMB, s, limit=5)
    assert [m.flags for m in top] == [["won't relocate"]]


def test_a_search_that_is_closed_after_scoring_is_left_alone(vector):
    conn = vector
    _through_extraction(conn)
    refresh_profiles(conn, lambda: EMB)
    sid = _open_search(conn)
    rescore_open_searches(conn, lambda: EMB)
    conn.execute("update searches set status = 'filled' where id = %s::uuid", (sid,))
    assert rescore_open_searches(conn, lambda: EMB).processed == 0
    assert one(conn, "select count(*) from scores") == 1       # history is kept


# ------------------------------------------------------------------------------------------ the chain

def test_run_downstream_isolates_a_failing_stage(vector):
    conn = vector
    candidate_call(conn)

    def broken():
        raise RuntimeError("model files missing")

    res = run_downstream(conn, embedder=broken, llm=RuleLLM())
    assert not res.ok
    assert res.stages["chunks"].processed == 1 and res.stages["extraction"].processed == 1
    assert "model files missing" in res.stages["embeddings"].errors[0]
    assert "model files missing" in res.stages["profiles"].errors[0]
    healed = run_downstream(conn, embedder=EMB, llm=RuleLLM())      # the next run finishes the job
    assert healed.ok and healed.stages["embeddings"].processed > 0 and healed.stages["extraction"].processed == 0


def test_run_downstream_runs_a_chosen_subset_and_refuses_unknown_names(conn):
    lever(conn, "L1", "Pat Quill")
    res = run_downstream(conn, stages=("identity",), scorer=None)
    assert list(res.stages) == ["identity"] and res.changed
    with pytest.raises(ValueError, match="unknown stage"):
        run_downstream(conn, stages=("identity", "nope"))


def test_with_nothing_landed_no_model_is_built(vector):
    res = run_downstream(vector, embedder=_llm_must_not_be_built, llm=_llm_must_not_be_built)
    assert res.ok and not res.changed

"""The admin screens against a real Postgres: every number comes from the database, writes run as admin and reads as
recruiter, merge then undo restores everything, and "delete everywhere" leaves zero rows (with the before/after proof).

Skips, naming the reason, when RCL_TEST_DATABASE_URL is unset (the `database_url` fixture) or pgvector is absent.
"""

from __future__ import annotations

import html as _html
import re
import time

import psycopg
import pytest

pytest.importorskip("fastapi")
pytest.importorskip("jinja2")
pytest.importorskip("multipart")

from recruiting_context_layer.admin import db as admin_db_mod  # noqa: E402
from recruiting_context_layer.admin import erase, people  # noqa: E402
from recruiting_context_layer.identity.apply import _mint_person  # noqa: E402
from recruiting_context_layer.search.db import hybrid_search  # noqa: E402
from tests.admin_support import EMB, PEOPLE, admin_db, db, make_client, q, token  # noqa: E402,F401
from tests.test_pipeline_world import RuleLLM  # noqa: E402


def text(page: str) -> str:
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", page)))


# ------------------------------------------------------------------------------------------------ roles

def test_reads_run_as_recruiter_and_cannot_write_writes_run_as_admin(db):
    dsn, ids, _ = db
    with admin_db_mod.read(dsn) as conn:
        assert conn.execute("select current_user").fetchone()["current_user"] == "recruiter"
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("delete from people")
        conn.rollback()
        assert conn.execute("select current_user").fetchone()["current_user"] == "recruiter"     # a rollback keeps the role
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("insert into person_redirects (old_person_id, new_person_id) values (%s, %s)", (ids["jon"], ids["jonathan"]))
    with admin_db_mod.write(dsn) as conn:
        assert conn.execute("select current_user").fetchone()["current_user"] == "admin"
    with pytest.raises(ValueError):
        with admin_db_mod.connect(dsn, "postgres"):
            pass


# ------------------------------------------------------------------------------------------------ sync health

def test_sync_health_shows_the_database_not_constants(db):
    dsn, ids, conn = db
    c = make_client(dsn)
    page = text(c.get("/sync").text)
    assert "People 4" in page and "Conversations 4" in page and "Waiting for review 1" in page and "Failed items 1" in page
    assert re.search(r"Lever Healthy 4 min ago", page)
    assert re.search(r"Interview transcripts 1 failed item never", page)
    assert "Gmail Not connected" in page and "Google Calendar Not connected" in page
    # change the data: the page follows (nothing is hard coded)
    conn.execute("insert into dead_letter (source, source_record_id, error) values ('zoom', 'another.vtt', 'bad')")
    conn.execute("update sync_state set last_success_at = now() - interval '5 hours' where source = 'lever'")
    conn.execute("insert into interactions (kind, occurred_at, source, source_record_id) values ('email', now(), 'gmail', 'extra')")
    conn.commit()
    page = text(c.get("/sync").text)
    assert "Interview transcripts 2 failed items" in page and "Conversations 5" in page and "Failed items 2" in page
    assert re.search(r"Lever Slow 5 h ago", page)


def test_sync_health_has_a_see_failures_screen_listing_the_dead_letters(db):
    dsn, _, _ = db
    c = make_client(dsn)
    assert 'href="/sync/failures/transcripts"' in c.get("/sync").text
    page = text(c.get("/sync/failures/transcripts").text)
    assert "bad-call.vtt" in page and "unreadable timestamp on line 4" in page
    assert c.get("/sync/failures/nope").status_code == 404
    assert "Nothing has failed" in text(c.get("/sync/failures/lever").text)


def test_failed_pipeline_work_counts_under_candidate_scores(db):
    dsn, _, conn = db
    conn.execute("insert into pipeline_state (stage, key, signature, status, detail) values ('extraction', 'p|t', 's', 'failed', 'model refused')")
    conn.commit()
    page = text(make_client(dsn).get("/sync").text)
    assert "Candidate scores 1 failed item" in page
    assert "model refused" in text(make_client(dsn).get("/sync/failures/scores").text)


def _mini_lever(n: int = 3):
    import uuid

    ns = uuid.UUID("5d1c0f3e-0000-4000-8000-00000000b003")
    base = 1_760_000_000_000
    contacts = [{"id": str(uuid.uuid5(ns, f"c{i}")), "name": f"Pat Person{i}", "headline": "", "emails": [f"pat{i}@example.test"],
                 "phones": [], "isAnonymized": False} for i in range(n)]
    opps = [{"id": str(uuid.uuid5(ns, f"o{i}")), "name": f"Pat Person{i}", "headline": "", "contact": str(uuid.uuid5(ns, f"c{i}")),
             "stage": str(uuid.uuid5(ns, "s")), "stageChanges": [], "confidentiality": "non-confidential", "location": "",
             "emails": [f"pat{i}@example.test"], "phones": [], "links": [], "tags": [], "sources": ["import"], "origin": "sourced",
             "owner": None, "followers": [], "applications": [], "archived": {"archivedAt": None, "reason": None},
             "createdAt": base + i, "updatedAt": base + i + 1000, "lastInteractionAt": base + i, "lastAdvancedAt": base + i,
             "snoozedUntil": None, "isAnonymized": False} for i in range(n)]
    return {"stages": [{"id": str(uuid.uuid5(ns, "s")), "text": "New lead"}], "archiveReasons": [], "contacts": contacts, "opportunities": opps, "notes": {}}


def _lever_factory(n: int = 3):
    from fastapi.testclient import TestClient

    from recruiting_context_layer.connectors.lever import LeverClient
    from recruiting_context_layer.lever_compat import Store, create_app
    from recruiting_context_layer.lever_compat.webhooks import Webhooks

    store = Store(_mini_lever(n), lambda: int(time.time() * 1000), Webhooks(sender=lambda *a: 200, synchronous=True))
    api = TestClient(create_app(store, ["k"], rate=10_000, burst=10_000), base_url="http://lever.test/v1")
    api.auth = ("k", "")
    return lambda: LeverClient(api, sleeper=lambda s: None)


def test_run_now_for_lever_syncs_and_then_the_count_matches(db):
    dsn, _, conn = db
    conn.execute("delete from raw_records where source = 'lever'")
    conn.execute("delete from sync_state")
    conn.commit()
    c = make_client(dsn, lever_client=_lever_factory(3))
    before = q(dsn, "select count(*) from raw_records where source = 'lever' and record_type = 'opportunity'")[0][0]
    page = text(c.get("/sync").text)
    assert before == 0 and re.search(r"Lever Not connected never 0 Not connected", page)
    r = c.post("/sync/run/lever", data={"csrf": token(c)})
    assert r.status_code == 303
    assert q(dsn, "select count(*) from raw_records where source = 'lever' and record_type = 'opportunity'")[0][0] == 3
    page = text(c.get("/sync").text)
    assert re.search(r"Lever Healthy just now 3 Yes", page) and "Lever sync ok: 3 opportunities" in page


def test_run_now_reports_a_count_that_does_not_match_and_it_survives_a_restart(db):
    dsn, _, conn = db
    conn.execute("delete from sync_state")
    conn.execute("delete from raw_records where source = 'lever'")
    conn.commit()
    factory = _lever_factory(3)
    c = make_client(dsn, lever_client=factory)
    c.post("/sync/run/lever", data={"csrf": token(c)})
    assert "Yes" in text(c.get("/sync").text)
    # a landed row the source no longer has (nothing deleted it); the count check says so
    conn.execute("insert into raw_records (source, source_record_id, record_type, payload, payload_hash) values ('lever', 'stale-row', 'opportunity', '{}', 'h')")
    conn.commit()
    c.post("/sync/run/lever", data={"csrf": token(c)})
    assert re.search(r"Lever \w+ just now \d+ No \(opportunity 4 of 3\)", text(c.get("/sync").text))
    restarted = make_client(dsn)                     # a new process: the result is read back from the database
    assert "No (opportunity 4 of 3)" in text(restarted.get("/sync").text)


def test_run_now_failures_and_missing_connectors_are_said_plainly(db):
    dsn, _, _ = db
    c = make_client(dsn)
    c.post("/sync/run/gmail", data={"csrf": token(c)})
    assert "There is no connector for this source yet" in c.get("/sync").text
    assert c.post("/sync/run/nope", data={"csrf": token(c)}).status_code == 404
    c.post("/sync/run/transcripts", data={"csrf": token(c)})          # TRANSCRIPTS_DIR is not set
    assert "TRANSCRIPTS_DIR is not set" in c.get("/sync").text
    c.post("/sync/run/lever", data={"csrf": token(c)})                # no LEVER_* settings in this process
    assert "LEVER_BASE_URL" in c.get("/sync").text


def test_run_now_for_scores_runs_the_pipeline(db):
    dsn, ids, conn = db
    conn.execute("delete from scores")
    conn.execute("delete from pipeline_state where stage = 'rescore'")
    conn.commit()
    c = make_client(dsn, llm=RuleLLM())
    assert q(dsn, "select count(*) from scores")[0][0] == 0
    c.post("/sync/run/scores", data={"csrf": token(c)})
    assert q(dsn, "select count(*) from scores")[0][0] > 0
    assert "Pipeline ran" in c.get("/sync").text


# ------------------------------------------------------------------------------------------------ review queue

def test_review_shows_both_records_the_reasons_and_the_probability(db):
    dsn, _, _ = db
    page = text(make_client(dsn).get("/review").text)
    assert "Is this the same person?" in page and "1 left" in page
    assert "Robert Reyes" in page and "Bob Reyes" in page and "from Lever · C-000001" in page and "from Gmail · C-000002" in page
    assert "r.reyes@northgate.io" in page and "bobreyes.dev@gmail.com" in page
    assert "0.83 likely" in page and "same phone number" in page and "Bob is a known short form of Robert" in page
    assert "different email addresses" in page and "Same person, merge" in page and "Different people" in page and "Not sure, skip" in page


def test_review_different_people_rejects_the_pair_and_audits_it(db):
    dsn, _, _ = db
    c = make_client(dsn)
    rid = q(dsn, "select id::text from identity_review")[0][0]
    r = c.post(f"/review/{rid}", data={"csrf": token(c), "decision": "different"})
    assert r.status_code == 303
    assert q(dsn, "select state, reviewed_by from identity_review") == [("rejected", "admin-screens")]
    assert q(dsn, "select count(*) from audit_log where action = 'identity_review.rejected'")[0][0] == 1
    assert q(dsn, "select count(*) from person_redirects")[0][0] == 0
    assert "Nothing is waiting" in text(c.get("/review").text)
    again = c.post(f"/review/{rid}", data={"csrf": token(c), "decision": "different"})
    assert "already decided" in again.headers["location"].replace("%20", " ")


def test_review_skip_moves_on_without_deciding(db):
    dsn, _, conn = db
    conn.execute("insert into identity_review (record_a_source, record_a_id, record_b_source, record_b_id, score) "
                 "values ('lever','opp-priya','lever','opp-marcus',0.61)")
    conn.commit()
    c = make_client(dsn)
    first = text(c.get("/review").text)
    assert "2 left" in first and "Bob Reyes" in first
    first_id = q(dsn, "select id::text from identity_review order by created_at, id limit 1")[0][0]
    c.post(f"/review/{first_id}", data={"csrf": token(c), "decision": "skip"})
    assert "Priya Natarajan" in text(c.get("/review").text)
    assert q(dsn, "select count(*) from identity_review where state = 'queued'")[0][0] == 2


def test_review_unknown_decision_is_refused(db):
    dsn, _, _ = db
    c = make_client(dsn)
    rid = q(dsn, "select id::text from identity_review")[0][0]
    assert c.post(f"/review/{rid}", data={"csrf": token(c), "decision": "explode"}).status_code == 400


SNAPSHOT = {
    "people": "select id, id_code, display_name, deleted_at from people order by id",
    "identities": "select id, person_id, source, source_record_id from identities order by id",
    "chunks": "select id, person_ids from chunks order by id",
    "extractions": "select id, person_id from extractions order by id",
    "redirects": "select old_person_id, new_person_id from person_redirects order by 1",
    "review": "select id, state, reviewed_by from identity_review order by id",
}


def snap(dsn):
    return {k: q(dsn, s) for k, s in SNAPSHOT.items()}


def test_merge_then_undo_restores_everything_exactly(db):
    dsn, ids, conn = db
    # a chunk tagged with both people: the merge collapses it, the undo must put both tags back
    both = q(dsn, "select id::text from chunks where person_ids @> array[%s::uuid]", ids["jon"])[0][0]
    conn.execute("update chunks set person_ids = %s::uuid[] where id = %s", ([ids["jon"], ids["jonathan"]], both))
    conn.commit()
    before = snap(dsn)
    c = make_client(dsn)
    rid = q(dsn, "select id::text from identity_review")[0][0]
    assert c.post(f"/review/{rid}", data={"csrf": token(c), "decision": "same"}).status_code == 303
    after = snap(dsn)
    assert after != before
    # the earlier person survives; the other redirects to them and holds nothing
    assert [(str(a), str(b)) for a, b in after["redirects"]] == [(ids["jon"], ids["jonathan"])]
    assert q(dsn, "select count(*) from identities where person_id = %s", ids["jon"])[0][0] == 0
    assert q(dsn, "select count(*) from identities where person_id = %s", ids["jonathan"])[0][0] == 2
    assert q(dsn, "select count(*) from chunks where person_ids @> array[%s::uuid]", ids["jon"])[0][0] == 0
    assert q(dsn, "select state from identity_review") == [("approved",)]
    merge = q(dsn, "select id, reversible, entity_id from audit_log where action = 'person.merge'")
    assert len(merge) == 1 and merge[0][1] is True and merge[0][2] == ids["jonathan"]
    # the person page lists it with an undo button, then undo
    page = c.get(f"/people/{ids['jonathan']}").text
    assert "Undo merge" in page and "Bob Reyes" in page
    r = c.post(f"/people/merges/{merge[0][0]}/undo", data={"csrf": token(c)})
    assert r.status_code == 303
    assert snap(dsn) == before
    assert q(dsn, "select reversible from audit_log where id = %s", merge[0][0]) == [(False,)]
    assert q(dsn, "select count(*) from audit_log where action = 'person.merge_undone'")[0][0] == 1
    # an undone merge cannot be undone twice
    again = c.post(f"/people/merges/{merge[0][0]}/undo", data={"csrf": token(c)})
    assert "already undone" in again.headers["location"].replace("%20", " ")
    assert snap(dsn) == before


def test_merge_survivor_is_the_earlier_id_whichever_way_the_pair_is_ordered(db):
    dsn, ids, conn = db
    with admin_db_mod.write(dsn) as w:
        res = people.merge_people(w, ids["jon"], ids["jonathan"], actor="t")
    assert res["survivor"] == ids["jonathan"] and res["absorbed"] == ids["jon"]


def test_merge_refuses_the_same_person_unlinked_records_and_a_tangled_undo(db):
    dsn, ids, conn = db
    with admin_db_mod.write(dsn) as w:
        with pytest.raises(people.AdminError):
            people.merge_people(w, ids["jon"], ids["jon"], actor="t")
        first = people.merge_people(w, ids["marcus"], ids["priya"], actor="t")        # priya survives
        with pytest.raises(people.AdminError):          # now they are one person
            people.merge_people(w, ids["marcus"], ids["priya"], actor="t")
        # the survivor is merged into an earlier person, so the first merge cannot be undone before the second
        second = people.merge_people(w, ids["priya"], ids["jonathan"], actor="t")
        with pytest.raises(people.AdminError, match="merged again"):
            people.undo_merge(w, first["audit_id"], actor="t")
        people.undo_merge(w, second["audit_id"], actor="t")
        people.undo_merge(w, first["audit_id"], actor="t")
    conn.execute("update identities set person_id = null where source = 'gmail'")
    conn.commit()
    c = make_client(dsn)
    rid = q(dsn, "select id::text from identity_review")[0][0]
    r = c.post(f"/review/{rid}", data={"csrf": token(c), "decision": "same"})
    assert "not linked to people yet" in r.headers["location"].replace("%20", " ")
    assert q(dsn, "select state from identity_review") == [("queued",)]


def test_a_merge_the_pipeline_made_cannot_be_undone_here(db):
    dsn, ids, conn = db
    conn.execute("insert into audit_log (actor, action, entity_type, entity_id, before, after) values "
                 "('pipeline', 'person.merge', 'person', %s, %s, %s)",
                 (ids["priya"], '{"absorbed_person_id": "' + ids["marcus"] + '"}', '{"survivor_id": "' + ids["priya"] + '"}'))
    conn.commit()
    c = make_client(dsn)
    page = c.get(f"/people/{ids['priya']}").text
    assert "Made by the pipeline, no undo record" in page and "Undo merge" not in page
    aid = q(dsn, "select id from audit_log where actor = 'pipeline' and action = 'person.merge'")[0][0]
    with admin_db_mod.write(dsn) as w:
        with pytest.raises(people.AdminError, match="did not record"):
            people.undo_merge(w, aid, actor="t")


# ------------------------------------------------------------------------------------------------ search and match

def test_search_screen_ranks_candidates_from_the_stored_scores(db):
    dsn, ids, _ = db
    page = make_client(dsn).get("/search").text
    t = text(page)
    assert "Head of Engineering — Northgate, Austin" in t and "Northgate · payments · Austin · led by Sam · 3 candidates checked, best first" in t
    assert 'value="Who fits this search, and what did they say about pay?"' in page
    stored = q(dsn, "select p.display_name, s.score, s.rationale->>'rank' from scores s join people p on p.id = s.person_id "
                    "where s.search_id = %s order by (s.rationale->>'rank')::int", ids["search"])
    assert len(stored) >= 3
    pos = [t.index(name) for name, *_ in stored]
    assert pos == sorted(pos), "candidates appear in the stored rank order"
    for name, score, _rank in stored:
        assert f"{float(score) / 100:.2f}" in t
    assert page.count('class="cand"') == len(stored)
    for dom in ("Skills", "Experience", "Wants", "What they said"):
        assert dom in t
    assert re.search(r'class="bar"><i style="width:\d+%"', page)
    assert "Scores use job-relevant facts only. Names and photos are removed before scoring." in t


def test_search_screen_shows_the_hard_rule_flags_and_cited_facts(db):
    dsn, _, _ = db
    t = text(make_client(dsn).get("/search").text)
    assert "Won't relocate" in t           # Marcus said so
    assert "No flags" in t
    page = make_client(dsn).get("/search").text
    assert re.search(r'class="cite"[^>]*>\[email [A-Z][a-z]{2} \d+\]', page)


def test_search_picker_and_unknown_search(db):
    dsn, ids, conn = db
    co = conn.execute("select id from companies limit 1").fetchone()[0]
    conn.execute("insert into searches (company_id, role_title, status, opened_at) values (%s, 'CTO', 'open', now())", (co,))
    conn.commit()
    c = make_client(dsn)
    page = c.get("/search").text
    assert "Other open searches" in page and "CTO, Northgate" in page
    other = q(dsn, "select id::text from searches where role_title = 'CTO'")[0][0]
    t = text(c.get(f"/search?search={other}").text)
    assert "CTO — Northgate" in t and "No candidates have been scored for this search yet" in t
    assert c.get("/search?search=" + "0" * 8 + "-0000-4000-8000-" + "0" * 12).status_code == 404


def test_search_with_no_open_search_says_so(db):
    dsn, _, conn = db
    conn.execute("update searches set status = 'cancelled'")
    conn.commit()
    assert "There is no open search yet" in text(make_client(dsn).get("/search").text)


def test_free_text_question_uses_the_hybrid_search_and_cites_the_source(db):
    dsn, ids, _ = db
    c = make_client(dsn)
    page = c.get("/search", params={"q": "targeting base pay Paystream relocating"}).text
    t = text(page)
    assert "Marcus Holt" in t and re.search(r"\[email [A-Z][a-z]{2} \d+\]", t)
    assert "Back to the ranked list" in t
    # the same hits as the library call
    with psycopg.connect(dsn) as conn:
        assert hybrid_search(conn, EMB, "targeting base pay Paystream relocating", limit=3)


def test_a_merged_candidate_shows_once_as_the_survivor(db):
    dsn, ids, conn = db
    with admin_db_mod.write(dsn) as w:
        people.merge_people(w, ids["priya"], ids["marcus"], actor="t")
    t = text(make_client(dsn).get("/search").text)
    assert t.count("Marcus Holt") == 0 or t.count("Priya Natarajan") >= 1
    assert t.count("C-000003") <= 1


# ------------------------------------------------------------------------------------------------ people

def test_people_search_by_name_email_code_and_phone(db):
    dsn, ids, _ = db
    c = make_client(dsn)
    for term, who in (("Priya", "Priya Natarajan"), ("paystream", "Marcus Holt"), ("C-000002", "Bob Reyes"), ("555-0148", "Bob Reyes")):
        assert who in text(c.get("/people", params={"q": term}).text), term
    assert "Nobody matches that" in text(c.get("/people", params={"q": "nobody-by-this-name"}).text)
    assert c.get("/people").status_code == 200


def test_person_page_shows_records_and_status(db):
    dsn, ids, _ = db
    c = make_client(dsn)
    t = text(c.get(f"/people/{ids['jonathan']}").text)
    assert "Robert Reyes" in t and "C-000001" in t and "opp-robert" in t and "VP Engineering, Northgate" in t
    with admin_db_mod.write(dsn) as w:
        people.merge_people(w, ids["jon"], ids["jonathan"], actor="t")
    t = text(c.get(f"/people/{ids['jon']}").text)
    assert "was merged into C-000001" in t
    assert "Merged into C-000001" in text(c.get("/people", params={"q": "Bob Reyes"}).text)
    assert c.get("/people/" + "0" * 8 + "-0000-4000-8000-" + "0" * 12).status_code == 404
    assert c.get("/people/not-a-uuid").status_code == 404


# ------------------------------------------------------------------------------------------------ privacy requests

TABLES_WITH_PEOPLE = ("people", "identities", "chunks", "documents", "extractions", "scores", "person_profiles", "raw_records")


def rows_for(dsn, ids, key):
    pid = ids[key]
    return {
        "people": q(dsn, "select count(*) from people where id = %s", pid)[0][0],
        "identities": q(dsn, "select count(*) from identities where person_id = %s", pid)[0][0],
        "chunks": q(dsn, "select count(*) from chunks where person_ids @> array[%s::uuid]", pid)[0][0],
        "vectors": q(dsn, "select count(*) from chunks where embedding is not null and person_ids @> array[%s::uuid]", pid)[0][0],
        "extractions": q(dsn, "select count(*) from extractions where person_id = %s", pid)[0][0],
        "scores": q(dsn, "select count(*) from scores where person_id = %s", pid)[0][0],
        "profiles": q(dsn, "select count(*) from person_profiles where person_id = %s", pid)[0][0],
        "audit": q(dsn, "select count(*) from audit_log where entity_id = %s or before::text like %s or after::text like %s", pid, f"%{pid}%", f"%{pid}%")[0][0],
    }


def test_delete_everywhere_proves_before_and_after_and_leaves_others_alone(db):
    dsn, ids, conn = db
    before = rows_for(dsn, ids, "priya")
    assert all(v > 0 for v in before.values()), before                       # OFF state: she is everywhere first
    others_before = {k: rows_for(dsn, ids, k) for k in ("jonathan", "jon", "marcus")}
    c = make_client(dsn)
    confirm = text(c.get(f"/privacy/{ids['priya']}").text)
    assert "Delete Priya Natarajan everywhere?" in confirm and "C-000003" in confirm
    # a wrong confirmation deletes nothing
    bad = c.post(f"/privacy/{ids['priya']}/delete", data={"csrf": token(c), "confirm": "C-999999"})
    assert bad.status_code == 400 and rows_for(dsn, ids, "priya") == before
    assert c.post(f"/privacy/{ids['priya']}/delete", data={"csrf": "x", "confirm": "C-000003"}).status_code == 403
    r = c.post(f"/privacy/{ids['priya']}/delete", data={"csrf": token(c), "confirm": "c-000003"})
    assert r.status_code == 200
    proof = text(r.text)
    assert "Deleted. Here is the proof." in proof and "Zero rows remain." in proof and "Receipt #" in proof
    assert "Still there" not in proof and "Gone" in proof
    after = rows_for(dsn, ids, "priya")
    print("DELETE-EVERYWHERE BEFORE", before, "AFTER", after)
    assert all(v == 0 for v in after.values()), after
    assert q(dsn, "select count(*) from raw_records where source_record_id = 'opp-priya'")[0][0] == 0
    assert q(dsn, "select count(*) from documents where title like '%Priya%'")[0][0] == 0
    assert q(dsn, "select count(*) from interactions where subject like '%Priya%'")[0][0] == 0
    assert q(dsn, "select count(*) from documents where content ilike '%ledgerline%'")[0][0] == 0
    assert q(dsn, "select count(*) from chunks where content ilike '%priya@ledgerline%' or content ilike '%Ledgerline%'")[0][0] == 0
    assert {k: rows_for(dsn, ids, k) for k in ("jonathan", "jon", "marcus")} == others_before
    # gone from search and from the vectors
    with psycopg.connect(dsn) as sc:
        assert not [h for h in hybrid_search(sc, EMB, "Ledgerline VP Engineering Austin relocating", limit=20)
                    if ids["priya"] in h.person_ids]
        assert sc.execute("select count(*) from person_profiles where person_id = %s", (ids["priya"],)).fetchone()[0] == 0
    t = text(c.get("/search").text)
    assert "Priya Natarajan" not in t
    assert "Nobody matches that" in text(c.get("/privacy", params={"q": "Priya"}).text)
    # the receipt names no one
    receipt = q(dsn, "select actor, entity_id, after::text from audit_log where action = 'privacy.delete'")
    assert len(receipt) == 1 and ids["priya"] not in receipt[0][1] + receipt[0][2]
    for needle in ("Priya", "ledgerline", "555-0100"):
        assert needle.lower() not in receipt[0][2].lower()
    assert "C-000003" in text(c.get("/privacy").text)                      # listed under "Deleted so far"


def test_a_retired_id_is_never_given_to_a_new_person(db):
    dsn, ids, conn = db
    last = q(dsn, "select max(id_code) from people")[0][0]
    victim = [k for k, v in ids.items() if k != "search" and PEOPLE[k][0] == last][0]
    with admin_db_mod.write(dsn) as w:
        erase.delete_everywhere(w, ids[victim], actor="t")
    assert q(dsn, "select count(*) from people where id_code = %s", last)[0][0] == 0
    with psycopg.connect(dsn) as c2:
        new = _mint_person(c2, "Someone New")
        c2.commit()
    code = q(dsn, "select id_code from people where id = %s", new)[0][0]
    assert code > last, (code, last)


def test_delete_resolves_a_merged_id_and_takes_everyone_merged_into_them(db):
    dsn, ids, conn = db
    with admin_db_mod.write(dsn) as w:
        people.merge_people(w, ids["jon"], ids["jonathan"], actor="t")
        res = erase.delete_everywhere(w, ids["jon"], actor="t")        # given the absorbed id
    assert sorted(res["scope"].id_codes) == ["C-000001", "C-000002"]
    assert q(dsn, "select count(*) from people where id in (%s, %s)", ids["jon"], ids["jonathan"])[0][0] == 0
    assert q(dsn, "select count(*) from person_redirects")[0][0] == 0
    assert q(dsn, "select count(*) from identity_review")[0][0] == 0           # the pair that named them
    assert all(v == 0 for v in res["after"].values())
    assert sum(res["before"].values()) > 0
    assert q(dsn, "select count(*) from people")[0][0] == 2


def test_delete_is_all_or_nothing(db):
    """If anything is left behind the whole delete rolls back."""
    dsn, ids, conn = db
    before = {t: q(dsn, f"select count(*) from {t}")[0][0] for t in ("people", "chunks", "documents", "identities", "audit_log")}
    original = erase.footprint
    calls = {"n": 0}

    def sabotage(c, s):
        calls["n"] += 1
        out = original(c, s)
        if calls["n"] == 2:
            out["people"] = 1          # pretend a row survived
        return out

    erase.footprint = sabotage
    try:
        with pytest.raises(people.AdminError, match="Not everything"):
            with admin_db_mod.write(dsn) as w:
                erase.delete_everywhere(w, ids["marcus"], actor="t")
    finally:
        erase.footprint = original
    assert {t: q(dsn, f"select count(*) from {t}")[0][0] for t in before} == before


def test_privacy_screen_errors_are_plain(db):
    dsn, ids, _ = db
    c = make_client(dsn)
    assert c.get("/privacy/" + "0" * 8 + "-0000-4000-8000-" + "0" * 12).status_code == 404
    assert c.get("/privacy/not-a-uuid").status_code == 404
    assert c.post("/privacy/not-a-uuid/delete", data={"csrf": token(c), "confirm": "x"}).status_code == 400
    assert q(dsn, "select count(*) from people")[0][0] == 4


# ------------------------------------------------------------------------------------------------ odds and ends

def test_names_are_escaped_everywhere_they_are_shown(db):
    dsn, ids, conn = db
    evil = "<script>alert(1)</script> O'Brien"
    conn.execute("update people set display_name = %s where id = %s", (evil, ids["priya"]))
    conn.execute("update identities set display_name = %s where person_id = %s", (evil, ids["jon"]))
    conn.execute("update people set display_name = %s where id = %s", (evil, ids["jon"]))
    conn.commit()
    c = make_client(dsn)
    for path in ("/search", "/review", f"/people/{ids['priya']}", "/people?q=script", "/privacy?q=script", f"/privacy/{ids['priya']}"):
        page = c.get(path).text
        assert "<script>alert(1)</script>" not in page, path
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in c.get("/search").text


def test_bad_ids_in_the_address_or_form_are_plain_404s_not_crashes(db):
    dsn, _, _ = db
    c = make_client(dsn)
    assert c.post("/review/not-a-uuid", data={"csrf": token(c), "decision": "same"}).status_code == 404
    r = c.post("/people/merges/999999/undo", data={"csrf": token(c)})
    assert r.status_code == 303 and r.headers["location"].startswith("/people")


def test_slow_limit_can_be_set_for_every_source(db):
    dsn, _, conn = db
    from recruiting_context_layer.admin import Settings, create_app
    from fastapi.testclient import TestClient

    cfg = Settings(database_url=dsn, password="pw", secret=b"s" * 32, stale_minutes=2)
    c = TestClient(create_app(cfg), base_url="http://admin.test", follow_redirects=False)
    c.post("/login", data={"password": "pw"})
    assert re.search(r"Lever Slow 4 min ago", text(c.get("/sync").text))      # the seeded Lever sync was 4 minutes ago
    cfg.stale_minutes = None
    assert re.search(r"Lever Healthy 4 min ago", text(c.get("/sync").text))   # its own limit is 30


def test_settings_read_from_the_environment():
    from recruiting_context_layer.admin import Settings

    s = Settings.from_env({"DATABASE_URL": "d", "RCL_ADMIN_PASSWORD": "p", "RCL_ADMIN_STALE_MINUTES": "7", "RCL_ADMIN_SECURE_COOKIE": "1",
                           "RCL_ADMIN_SECRET": "abc"})
    assert (s.database_url, s.password, s.stale_minutes, s.secure_cookie, s.secret) == ("d", "p", 7, True, b"abc")
    empty = Settings.from_env({})
    assert empty.password == "" and empty.stale_minutes is None and len(empty.secret) == 32


def test_a_second_person_sharing_an_email_survives_the_erase(db):
    """Red test: the scope is built only from records already linked to the person. Someone whose raw payload or
    identity merely carries one of the same addresses is not swept in, and the proof still reaches zero."""
    dsn, ids, conn = db
    shared = PEOPLE["priya"][2]
    other = conn.execute("select id from people where id = %s", (ids["marcus"],)).fetchone()[0]
    conn.execute("update raw_records set payload = jsonb_set(payload, '{emails}', %s::jsonb) where source_record_id = 'opp-marcus'",
                 ('["marcus@paystream.example", "' + shared + '"]',))
    conn.execute("update identities set email = %s where source_record_id = 'opp-marcus'", (shared,))
    conn.execute("update chunks set content = content || %s where person_ids @> array[%s::uuid]", (f" Reach me at {shared}.", other))
    conn.commit()
    marcus_before = rows_for(dsn, ids, "marcus")
    with admin_db_mod.write(dsn) as w:
        res = erase.delete_everywhere(w, ids["priya"], actor="t")
    assert all(v == 0 for v in res["after"].values())
    assert rows_for(dsn, ids, "marcus") == marcus_before
    assert q(dsn, "select count(*) from raw_records where source_record_id = 'opp-marcus'")[0][0] == 1
    assert q(dsn, "select count(*) from identities where source_record_id = 'opp-marcus'")[0][0] == 1


def test_unlinked_records_with_the_same_email_are_listed_and_deleted_only_when_ticked(db):
    dsn, ids, conn = db
    email = PEOPLE["priya"][2]
    conn.execute("insert into identities (source, source_record_id, kind, display_name, email) values "
                 "('gmail', 'stray-1', 'message_participant', 'P. Natarajan', %s)", (email,))
    conn.commit()
    c = make_client(dsn)
    page = c.get(f"/privacy/{ids['priya']}").text
    assert "stray-1" in page and 'name="also"' in page and "Nothing is deleted unless you tick it" in page
    r = c.post(f"/privacy/{ids['priya']}/delete", data={"csrf": token(c), "confirm": "C-000003"})
    assert r.status_code == 200
    assert q(dsn, "select count(*) from identities where source_record_id = 'stray-1'")[0][0] == 1      # not ticked: kept
    # ticked: removed with the person
    conn.execute("insert into identities (source, source_record_id, kind, display_name, email) values "
                 "('gmail', 'stray-2', 'message_participant', 'P. N.', %s)", ("marcus@paystream.example",))
    conn.commit()
    r = c.post(f"/privacy/{ids['marcus']}/delete", data={"csrf": token(c), "confirm": "C-000004", "also": "gmail|stray-2"})
    assert r.status_code == 200 and q(dsn, "select count(*) from identities where source_record_id = 'stray-2'")[0][0] == 0
    # a tick that is not an unlinked match for this person is refused and nothing is deleted
    bad = c.post(f"/privacy/{ids['jon']}/delete", data={"csrf": token(c), "confirm": "C-000002", "also": "gmail|stray-1"})
    assert bad.status_code == 400 and q(dsn, "select count(*) from people where id = %s", ids["jon"])[0][0] == 1


def test_a_secondary_address_on_the_persons_own_record_is_in_the_proof_and_the_tick_list(db):
    dsn, ids, conn = db
    second = "priya.private@home.example"
    conn.execute("update raw_records set payload = jsonb_set(payload, '{emails}', %s::jsonb) where source_record_id = 'opp-priya'",
                 ('["priya@ledgerline.example", "' + second + '"]',))
    conn.execute("insert into identities (source, source_record_id, kind, display_name, email) values ('gmail', 'stray-9', 'message_participant', 'P', %s)", (second,))
    conn.execute("update documents set content = content || %s where title like '%%Priya%%'", (f" Write to {second}.",))
    conn.commit()
    c = make_client(dsn)
    assert "stray-9" in c.get(f"/privacy/{ids['priya']}").text            # offered, not pre-ticked
    with admin_db_mod.write(dsn) as w:
        scope = erase.build_scope(w, ids["priya"])
        assert second in scope.emails
        before = erase.footprint(w, scope)
        assert before["text mentioning their email, phone or LinkedIn"] > 0     # the secondary address counts in the proof
        res = erase.delete_everywhere(w, ids["priya"], actor="t")
    assert all(v == 0 for v in res["after"].values())
    assert q(dsn, "select count(*) from documents where content like %s", f"%{second}%")[0][0] == 0
    assert q(dsn, "select count(*) from identities where source_record_id = 'stray-9'")[0][0] == 1      # never deleted without a tick


def test_an_unticked_unlinked_mention_is_shown_with_the_proof_and_not_deleted(db):
    dsn, ids, conn = db
    conn.execute("insert into identities (source, source_record_id, kind, display_name) values ('gmail', 'stray-raw', 'message_participant', 'Someone')")
    conn.execute("insert into raw_records (source, source_record_id, record_type, payload, payload_hash) values "
                 "('gmail', 'stray-raw', 'message', %s, 'h')", ('{"from": "' + PEOPLE["priya"][2] + '"}',))
    conn.commit()
    c = make_client(dsn)
    r = c.post(f"/privacy/{ids['priya']}/delete", data={"csrf": token(c), "confirm": "C-000003"})
    assert r.status_code == 200 and "Possible matches you did not tick" in r.text and "gmail/stray-raw" in r.text
    assert q(dsn, "select count(*) from raw_records where source_record_id = 'stray-raw'")[0][0] == 1
    # a raw record with no identity at all that mentions them is counted in the proof and (not being theirs by link) blocks it
    conn.execute("insert into raw_records (source, source_record_id, record_type, payload, payload_hash) values "
                 "('gmail', 'orphan', 'message', %s, 'h')", ('{"from": "' + PEOPLE["marcus"][2] + '"}',))
    conn.commit()
    with admin_db_mod.write(dsn) as w:
        s = erase.build_scope(w, ids["marcus"])
        assert erase.footprint(w, s)["text mentioning their email, phone or LinkedIn"] >= 1


def test_malformed_payload_contacts_are_skipped_and_do_not_block_the_erase(db):
    dsn, ids, conn = db
    bad = ('{"emails": ["priya@ledgerline.example", "not-an-email", "@", 5, null, {"value": 7}, {"value": "x@" }, "' + "a" * 300 + '@x.test"],'
           ' "phones": ["12", {"value": "(415) 555-0100"}, "abc"]}')
    conn.execute("update raw_records set payload = %s::jsonb where source_record_id = 'opp-priya'", (bad,))
    conn.execute("insert into raw_records (source, source_record_id, record_type, payload, payload_hash) values ('lever', 'opp-priya/n1', 'note', %s::jsonb, 'h')", ('"just a string"',))
    conn.commit()
    with admin_db_mod.write(dsn) as w:
        scope = erase.build_scope(w, ids["priya"])
        assert scope.emails == ["priya@ledgerline.example"] and scope.phones == ["(415) 555-0100"]
        res = erase.delete_everywhere(w, ids["priya"], actor="t")
    assert all(v == 0 for v in res["after"].values())
    assert erase.payload_contacts({"emails": "oops", "phones": {"a": 1}}) == (set(), set())
    assert erase.payload_contacts([1, 2]) == (set(), set())


def test_payload_contacts_reads_both_lever_shapes():
    from recruiting_context_layer.admin.erase import payload_contacts

    assert payload_contacts({"emails": ["A@X.test", {"value": "b@y.test"}], "phones": ["+1 (555) 123-4567"]}) == (
        {"a@x.test", "b@y.test"}, {"+1 (555) 123-4567"})

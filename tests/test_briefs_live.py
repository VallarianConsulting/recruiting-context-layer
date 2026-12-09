"""Live-database tests for briefs and playbooks. Skip with a named reason when RCL_TEST_DATABASE_URL is unset."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("pydantic")
psycopg = pytest.importorskip("psycopg")

from recruiting_context_layer.briefs import calibration, trigger  # noqa: E402
from recruiting_context_layer.briefs.config import BriefConfig, SpendTracker  # noqa: E402
from recruiting_context_layer.briefs.generate import build_candidate_brief  # noqa: E402
from recruiting_context_layer.briefs.loaders import load_bundle  # noqa: E402
from recruiting_context_layer.briefs.playbook import MatchView, SearchView, build_playbook  # noqa: E402
from recruiting_context_layer.briefs.store import save_brief, save_playbook, tracker_from_db  # noqa: E402
from recruiting_context_layer.extraction.client import LLMResponse, Usage  # noqa: E402
from recruiting_context_layer.mcp_server.db import connect_readonly  # noqa: E402
from recruiting_context_layer.mcp_server.server import build_server  # noqa: E402
from tests.paths import MIGRATIONS_DIR  # noqa: E402
from tests.test_rls_live import _scratch_dsn  # noqa: E402

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


@pytest.fixture(scope="module")
def dsn(database_url):
    name = f"rcl_briefs_{os.getpid()}"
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
    def __init__(self, answer):
        self.answer, self.calls = answer, 0

    def complete(self, system, user, schema):
        self.calls += 1
        return LLMResponse(json.dumps(self.answer), Usage(120, 60, 0.002))


def _world(conn, tag):
    """A candidate with two chunks and extraction rows, plus a calendar attendee identity."""
    pid = conn.execute("insert into people (id_code, display_name) values (%s, 'Ann Example') returning id",
                       (f"C-7{tag}001",)).fetchone()[0]
    conn.execute("insert into identities (person_id, source, source_record_id, kind) values (%s,'calendar',%s,'event_attendee')",
                 (pid, f"cal-{tag}#ann"))
    iid = conn.execute("insert into interactions (kind, occurred_at, subject, source, source_record_id) "
                       "values ('email', %s, 'Intro', 'gmail', %s) returning id", (NOW - timedelta(days=3), f"m-{tag}")).fetchone()[0]
    did = conn.execute("insert into documents (interaction_id, source, source_record_id, format, content, occurred_at) "
                       "values (%s,'gmail',%s,'plain','x',%s) returning id", (iid, f"m-{tag}", NOW - timedelta(days=3))).fetchone()[0]
    chunks = []
    for seq, text in enumerate(["I am VP of Finance at Meridian Works and expect $294-330k base.",
                                "My concern is the commute."]):
        chunks.append(str(conn.execute(
            "insert into chunks (document_id, seq, content, person_ids, resolved, occurred_at, source) "
            "values (%s,%s,%s,%s,true,%s,'gmail') returning id",
            (did, seq, text, [pid], NOW - timedelta(days=3 - seq))).fetchone()[0]))
    for field, value, cite in (("current_title", {"value": "VP of Finance"}, 0),
                               ("compensation", {"amount_min": 294000, "amount_max": 330000, "currency": "USD", "period": "year"}, 0),
                               ("objections", {"values": ["commute"]}, 1)):
        conn.execute("insert into extractions (document_id, chunk_id, person_id, field, value, confidence) values (%s,%s,%s,%s,%s::jsonb,0.9)",
                     (did, chunks[cite], pid, field, json.dumps({**value, "citations": [chunks[cite]], "evidence": "x"})))
    return str(pid), chunks, did


def _meeting(conn, tag, hours, source_record_id=None, subject="Call"):
    return str(conn.execute(
        "insert into interactions (kind, occurred_at, subject, participants, source, source_record_id) "
        "values ('meeting', %s, %s, %s::jsonb, 'calendar', %s) returning id",
        (NOW + timedelta(hours=hours), subject, json.dumps([{"source": "calendar", "source_record_id": source_record_id or f"cal-{tag}#ann"}]),
         f"ev-{tag}-{hours}")).fetchone()[0])


def answer(chunk):
    return {"summary": [{"text": "VP of Finance at Meridian Works.", "citations": [chunk]}],
            "recent_interactions": [], "open_questions": [{"text": "Would a hybrid week help with the commute?", "citations": [chunk]}]}


# ---------------------------------------------------------------------------------- bundle

def test_bundle_reads_extraction_rows_and_cited_chunks(conn):
    pid, chunks, _ = _world(conn, "01")
    b = load_bundle(conn, pid)
    assert b.id_code == "C-701001" and {f.field for f in b.facts} == {"current_title", "compensation", "objections"}
    assert all(f.citations and set(f.citations) <= set(chunks) for f in b.facts)
    assert b.chunk_ids() == set(chunks)
    assert "evidence" not in b.facts[0].value and "citations" not in b.facts[0].value


def test_brief_from_database_rows_cites_real_chunk_ids(conn):
    pid, chunks, _ = _world(conn, "02")
    doc = build_candidate_brief(load_bundle(conn, pid), Stub(answer(chunks[0])), BriefConfig(), SpendTracker())
    assert doc.section("current_role").lines[0].citations == (chunks[0],)
    assert set(doc.cited_ids()) <= set(chunks) and doc.dropped == []


# ---------------------------------------------------------------------------------- trigger

def test_trigger_window_in_the_database(conn):
    pid, _, _ = _world(conn, "03")
    inside = _meeting(conn, "03", 5)
    _meeting(conn, "03", 40)                                  # outside a 24 hour window
    _meeting(conn, "03", -2)                                  # already started
    got = trigger.upcoming_meetings(conn, NOW, 24)
    mine = [g for g in got if g.person_id == pid]
    assert [g.interaction_id for g in mine] == [inside]
    assert [g.person_id for g in trigger.upcoming_meetings(conn, NOW, 48) if g.person_id == pid] == [pid]
    # the boundary: starts exactly now counts, ends exactly at the window does not
    _meeting(conn, "03b", 0, source_record_id="cal-03#ann")
    exact = _meeting(conn, "03c", 6, source_record_id="cal-03#ann")
    assert trigger.upcoming_meetings(conn, NOW, 6)[0].occurred_at >= NOW
    ids = [m.interaction_id for m in trigger.upcoming_meetings(conn, NOW, 6) if m.person_id == pid]
    assert exact not in ids and len(ids) == 1


def test_trigger_skips_unresolved_staff_and_deleted_people(conn):
    pid, _, _ = _world(conn, "04")
    unresolved = _meeting(conn, "04u", 2, source_record_id="cal-nobody#x")
    staff = conn.execute("insert into people (id_code, display_name, kind) values ('C-704002','Sam Staff','staff') returning id").fetchone()[0]
    conn.execute("insert into identities (person_id, source, source_record_id, kind) values (%s,'calendar','cal-staff#s','event_attendee')", (staff,))
    _meeting(conn, "04s", 2, source_record_id="cal-staff#s")
    gone = conn.execute("insert into people (id_code, display_name, deleted_at) values ('C-704003','Gone', now()) returning id").fetchone()[0]
    conn.execute("insert into identities (person_id, source, source_record_id, kind) values (%s,'calendar','cal-gone#g','event_attendee')", (gone,))
    _meeting(conn, "04g", 2, source_record_id="cal-gone#g")
    got = {m.person_id for m in trigger.upcoming_meetings(conn, NOW, 24)}
    assert str(staff) not in got and str(gone) not in got
    assert unresolved not in {m.interaction_id for m in trigger.upcoming_meetings(conn, NOW, 24)}


def test_trigger_generates_then_regenerates_only_when_something_changed(conn):
    pid, chunks, did = _world(conn, "05")
    iid = _meeting(conn, "05", 3)
    stub = Stub(answer(chunks[0]))
    spend = SpendTracker(cap_usd=3.0)
    res = [r for r in trigger.run_trigger(conn, NOW, lambda: stub, BriefConfig(), spend=spend) if r.meeting.person_id == pid]
    assert [r.status for r in res] == ["generated"]
    row = conn.execute("select reason, trigger_interaction_id::text, source_chunk_ids, cost_usd from candidate_briefs where person_id=%s", (pid,)).fetchone()
    assert row[0] == "meeting" and row[1] == iid and set(row[2]) <= set(chunks) and float(row[3]) == 0.002
    # nothing changed: fresh, no second model call
    calls = stub.calls
    again = [r for r in trigger.run_trigger(conn, NOW, lambda: stub, BriefConfig(), spend=spend) if r.meeting.person_id == pid]
    assert [r.status for r in again] == ["fresh"] and stub.calls == calls
    # a new chunk arrives: the brief is stale and is rewritten in place (one row per person)
    conn.execute("insert into chunks (document_id, seq, content, person_ids, resolved, occurred_at) values (%s, 9, 'New note.', %s, true, now())", (did, [pid]))
    third = [r for r in trigger.run_trigger(conn, NOW, lambda: stub, BriefConfig(), spend=spend) if r.meeting.person_id == pid]
    assert [r.status for r in third] == ["generated"]
    assert conn.execute("select count(*) from candidate_briefs where person_id=%s", (pid,)).fetchone()[0] == 1
    assert conn.execute("select count(*) from brief_runs where subject_id=%s and status='ok'", (pid,)).fetchone()[0] == 2


def test_run_log_carries_spend_across_processes(conn):
    before = tracker_from_db(conn, 3.0).spent_usd
    pid, chunks, _ = _world(conn, "06")
    doc = build_candidate_brief(load_bundle(conn, pid), Stub(answer(chunks[0])), BriefConfig(), SpendTracker())
    save_brief(conn, doc, "manual")
    assert tracker_from_db(conn, 3.0).spent_usd == pytest.approx(before + 0.002)


def test_a_failed_brief_is_logged_and_stores_nothing(conn):
    pid, _, _ = _world(conn, "07")
    _meeting(conn, "07", 4)

    class Broken:
        def complete(self, *a):
            return LLMResponse("not json", Usage(1, 1, 0.0))

    res = [r for r in trigger.run_trigger(conn, NOW, lambda: Broken(), BriefConfig(max_retries=0), spend=SpendTracker()) if r.meeting.person_id == pid]
    assert res[0].status == "failed"
    assert conn.execute("select count(*) from candidate_briefs where person_id=%s", (pid,)).fetchone()[0] == 0
    assert conn.execute("select status from brief_runs where subject_id=%s", (pid,)).fetchone()[0] == "failed"


# ---------------------------------------------------------------------------------- playbook + MCP

def _search(conn, name="Alderworks Briefs"):
    co = conn.execute("insert into companies (name) values (%s) returning id", (name,)).fetchone()[0]
    return str(conn.execute("insert into searches (company_id, role_title, status) values (%s,'VP of Finance','open') returning id", (co,)).fetchone()[0])


def test_playbook_is_stored_once_per_search_and_served_by_the_mcp_server(dsn, conn):
    sid = _search(conn)
    views = [MatchView("p", "C-000001", 0.9, ["won't relocate"], {}, "strong on skills 0.82", [("Relocation: not relocating", "c-1")], {}, {"won't relocate": ["c-1"]})]
    search = SearchView(sid, "VP of Finance", "Alderworks", "fintech", "Lead finance.", ("seniority: vice president",))
    doc = build_playbook(search, views, Stub({"next_steps": [{"text": "Raise relocation with C-000001.", "citations": ["c-1"]}]}), BriefConfig(), SpendTracker())
    first = save_playbook(conn, doc)
    second = save_playbook(conn, doc)
    assert first == second                                    # replaced in place, same row
    assert conn.execute("select count(*) from client_playbooks where search_id=%s", (sid,)).fetchone()[0] == 1
    server = build_server(connect=lambda: connect_readonly(dsn))
    _, out = asyncio.run(server.call_tool("get_client_playbook", {"search_id": sid}))
    assert out["status"] == "ok" and out["client_playbook"]["search_id"] == sid
    assert "Raise relocation" in out["client_playbook"]["rendered"] and out["citations"][0]["type"] == "client_playbooks"


def test_mcp_returns_the_generated_brief(dsn, conn):
    pid, chunks, _ = _world(conn, "08")
    save_brief(conn, build_candidate_brief(load_bundle(conn, pid), Stub(answer(chunks[0])), BriefConfig(), SpendTracker()))
    server = build_server(connect=lambda: connect_readonly(dsn))
    _, out = asyncio.run(server.call_tool("get_candidate_brief", {"person_id": pid}))
    assert out["status"] == "ok"
    lines = [ln for s in out["candidate_brief"]["content"]["sections"] for ln in s["lines"]]
    assert lines and all(ln["citations"] for ln in lines)


# ---------------------------------------------------------------------------------- the OFF state

@pytest.mark.parametrize("table,insert", [
    ("candidate_briefs", "insert into candidate_briefs (person_id, content, rendered, model) select id, '{}', 'x', 'm' from people limit 1"),
    ("client_playbooks", "insert into client_playbooks (search_id, content, rendered, model) select id, '{}', 'x', 'm' from searches limit 1"),
    ("brief_runs", "insert into brief_runs (kind, subject_id, model, status) values ('candidate_brief', gen_random_uuid(), 'm', 'ok')"),
])
def test_agent_readonly_can_select_but_cannot_write_briefs(dsn, conn, table, insert):
    _world(conn, "09") if table == "candidate_briefs" else None
    with connect_readonly(dsn) as agent:
        assert agent.execute("select current_user as u").fetchone()["u"] == "agent_readonly"
        agent.execute(f"select count(*) from {table}").fetchone()          # select works
        for stmt in (insert, f"update {table} set model = 'x'", f"delete from {table}"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege) as exc:
                agent.execute(stmt)
            print(f"OFF-STATE PROOF: {stmt[:60]!r} -> {type(exc.value).__name__}: {str(exc.value).strip()}")


def test_off_state_nothing_was_written_by_the_agent(conn):
    assert conn.execute("select count(*) from brief_runs where model = 'x'").fetchone()[0] == 0
    assert conn.execute("select count(*) from candidate_briefs where model = 'x'").fetchone()[0] == 0


def test_recruiter_writes_but_cannot_delete_and_rls_is_forced(conn):
    pid, chunks, _ = _world(conn, "10")
    save_brief(conn, build_candidate_brief(load_bundle(conn, pid), Stub(answer(chunks[0])), BriefConfig(), SpendTracker()))
    with conn.transaction():
        conn.execute("set local role recruiter")
        conn.execute("update candidate_briefs set reason = 'edited' where person_id = %s", (pid,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with conn.transaction():
            conn.execute("set local role recruiter")
            conn.execute("delete from candidate_briefs")
    for t in ("candidate_briefs", "client_playbooks", "brief_runs"):
        assert conn.execute("select relrowsecurity, relforcerowsecurity from pg_class where relname = %s", (t,)).fetchone() == (True, True)
        pols = conn.execute("select polcmd, pg_get_userbyid(unnest(polroles)) from pg_policy where polrelid = %s::regclass", (t,)).fetchall()
        assert [p[0] for p in pols if p[1] == "agent_readonly"] == ["r"]


# ---------------------------------------------------------------------------------- calibration on the tables

def test_calibration_reads_scores_and_outcomes_tables(conn):
    sid = _search(conn, "Calibration Co")
    pids = []
    for i in range(6):
        p = conn.execute("insert into people (id_code, display_name) values (%s, %s) returning id", (f"C-72000{i}", f"P{i}")).fetchone()[0]
        pids.append(p)
        conn.execute("insert into scores (person_id, search_id, score, model_version) values (%s,%s,%s,'v1')", (p, sid, 50 + i * 10))
    for p, o in zip(pids[:5], ["rejected", "rejected", "withdrew", "placed", "placed"]):
        conn.execute("insert into outcomes (person_id, search_id, outcome) values (%s,%s,%s)", (p, sid, o))
    rows, pending = calibration.load_database(conn)
    mine = [r for r in rows if r.search == sid]
    assert len(mine) == 5 and pending >= 1                      # the sixth candidate has no outcome yet
    assert calibration.analyse(mine)["auc"] == 1.0


# ---------------------------------------------------------------------------------- the Dagster sensors

def test_meeting_sensor_requests_a_run_only_for_a_stale_brief(conn):
    dg = pytest.importorskip("dagster")
    from recruiting_context_layer.briefs.dagster_defs import meeting_run_requests

    pid, chunks, _ = _world(conn, "11")
    now = datetime.now(timezone.utc)
    iid = str(conn.execute(
        "insert into interactions (kind, occurred_at, subject, participants, source, source_record_id) "
        "values ('meeting', %s, 'Call', %s::jsonb, 'calendar', 'ev-11-now') returning id",
        (now + timedelta(hours=2), json.dumps([{"source": "calendar", "source_record_id": "cal-11#ann"}]))).fetchone()[0])
    mine = [r for r in meeting_run_requests(conn, now, 24) if pid in r.run_key]
    assert len(mine) == 1 and iid in mine[0].run_key
    assert mine[0].run_config["ops"]["generate_briefs_op"]["config"] == {
        "person_ids": [pid], "reason": "meeting", "interaction_id": iid}
    assert [r for r in meeting_run_requests(conn, now, 1) if pid in r.run_key] == []           # outside a 1 hour window
    save_brief(conn, build_candidate_brief(load_bundle(conn, pid), Stub(answer(chunks[0])), BriefConfig(), SpendTracker()))
    assert [r for r in meeting_run_requests(conn, now, 24) if pid in r.run_key] == []          # fresh brief: no run


def test_transcript_sensor_requests_a_refresh_and_advances_its_cursor(conn):
    pytest.importorskip("dagster")
    from recruiting_context_layer.briefs.dagster_defs import transcript_run_requests

    pid, _, _ = _world(conn, "12")
    iid = str(conn.execute(
        "insert into interactions (kind, occurred_at, subject, participants, source, source_record_id) "
        "values ('transcript', now(), 'Call', %s::jsonb, 'zoom', 'tr-12') returning id",
        (json.dumps([{"source": "calendar", "source_record_id": "cal-12#ann"}]),)).fetchone()[0])
    reqs, cursor = transcript_run_requests(conn, "1970-01-01T00:00:00+00:00")
    mine = [r for r in reqs if r.run_key == f"transcript:{iid}"]
    assert len(mine) == 1
    assert mine[0].run_config["ops"]["generate_briefs_op"]["config"] == {
        "person_ids": [pid], "reason": "transcript", "interaction_id": iid}
    again, cursor2 = transcript_run_requests(conn, cursor)                  # nothing newer than the cursor
    assert again == [] and cursor2 == cursor

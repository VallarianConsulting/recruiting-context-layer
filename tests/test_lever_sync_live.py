"""Lever sync against a live Postgres (RCL_TEST_DATABASE_URL) and the in-process Lever-API-compatible server."""

from __future__ import annotations

import httpx
import psycopg
import pytest

pytest.importorskip("fastapi")

from recruiting_context_layer.connectors.lever import (  # noqa: E402
    LeverAuthError, LeverClient, LeverUnavailable, from_env, reconcile, run_sync)
from tests.lever_sync_helpers import (  # noqa: E402
    KEY, create_scratch_db, drop_scratch_db, make_server, reset, snapshot)


@pytest.fixture(scope="module")
def dsn(database_url):
    name, scratch = create_scratch_db(database_url, "live")
    yield scratch
    drop_scratch_db(database_url, name)


@pytest.fixture
def env(dsn):
    reset(dsn)
    store, http, api = make_server()
    with psycopg.connect(dsn) as conn:
        yield store, http, conn, LeverClient(api, sleeper=lambda s: None)


def one(conn, sql, *a):
    return conn.execute(sql, a).fetchone()[0]


def test_backfill_lands_everything_and_rerun_writes_nothing(env):
    store, http, conn, client = env
    n_notes = sum(len(v) for v in store.notes.values())
    res = run_sync(conn, client, page_size=7)
    assert res.status == "ok" and res.pages == 4 and res.opportunities == len(store.opportunities)
    assert one(conn, "select count(*) from raw_records where record_type='opportunity'") == len(store.opportunities)
    assert one(conn, "select count(*) from raw_records where record_type='note'") == n_notes
    assert one(conn, "select count(*) from identities where source='lever' and kind='candidate_record'") == len(store.opportunities)
    assert one(conn, "select count(*) from interactions where kind='call_note'") == n_notes
    assert one(conn, "select count(*) from documents where source='lever'") == n_notes
    assert one(conn, "select count(*) from people") == 0  # matching is M3, not this connector
    assert one(conn, "select count(*) from raw_records where payload_hash is null or payload_hash=''") == 0
    before = conn.execute("select source_record_id, payload_hash, fetched_at from raw_records order by 1,2").fetchall()
    again = run_sync(conn, client, page_size=7)
    assert again.raw_written == 0
    assert conn.execute("select source_record_id, payload_hash, fetched_at from raw_records order by 1,2").fetchall() == before
    assert one(conn, "select count(*) from identities") == len(store.opportunities)


def test_incremental_picks_up_edit_new_note_and_uses_watermark(env):
    store, http, conn, client = env
    run_sync(conn, client, page_size=10)
    wm = one(conn, "select watermark from sync_state where source='lever'")
    assert wm is not None and one(conn, "select cursor from sync_state where source='lever'") is None
    opp = next(iter(store.opportunities))
    stages = [s["id"] for s in store.stages]
    new_stage = next(s for s in stages if s != store.opportunities[opp]["stage"])
    assert http.put(f"/v1/opportunities/{opp}/stage", json={"stage": new_stage}).status_code == 200
    assert http.post(f"/v1/opportunities/{opp}/notes", json={"value": "Follow-up call booked"}).status_code == 201
    seen = []
    client.http.event_hooks = {"request": [lambda r: seen.append(str(r.url))]}
    res = run_sync(conn, client, page_size=10)
    assert any("updated_at_start=" in u for u in seen)
    assert res.opportunities <= 3  # only the watermark boundary and the edited record, not all 25
    assert one(conn, "select payload->>'stage' from raw_records where source_record_id=%s and record_type='opportunity'", opp) == new_stage
    assert one(conn, "select count(*) from documents where content='Follow-up call booked'") == 1
    assert one(conn, "select watermark from sync_state where source='lever'") > wm
    assert all(m["match"] for m in reconcile(conn, client).values())


def test_source_delete_is_mirrored(env):
    store, http, conn, client = env
    run_sync(conn, client, page_size=10)
    victim = next(o for o, n in store.notes.items() if n)
    note_ids = [f"{victim}/{n['id']}" for n in store.notes[victim]]
    assert http.delete(f"/_local/opportunities/{victim}").status_code == 204
    res = run_sync(conn, client, page_size=10)
    assert res.deleted == 1
    assert one(conn, "select deleted_at is not null from raw_records where source_record_id=%s and record_type='opportunity'", victim)
    assert one(conn, "select count(*) from raw_records where record_type='note' and source_record_id = any(%s) and deleted_at is null", note_ids) == 0
    assert one(conn, "select count(*) from documents where source_record_id = any(%s)", note_ids) == 0
    assert one(conn, "select count(*) from interactions where source_record_id = any(%s)", note_ids) == 0
    row = conn.execute("select email, display_name, raw from identities where source_record_id=%s", (victim,)).fetchone()
    assert row[0] is None and row[1] is None and row[2]["deleted"] is True
    assert all(m["match"] for m in reconcile(conn, client).values())
    run_sync(conn, client, page_size=10)  # idempotent
    assert one(conn, "select count(*) from raw_records where deleted_at is not null and record_type='opportunity'") == 1


def _flaky(http, fail_after, fails, status_headers):
    """Forward to the in-process app; after `fail_after` forwarded calls answer 429 `fails` times (None = forever)."""
    state = {"n": 0, "failed": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        state["n"] += 1
        if state["n"] > fail_after and (fails is None or state["failed"] < fails):
            state["failed"] += 1
            return httpx.Response(429, headers=status_headers, json={"code": "TooManyRequests"})
        r = http.get(req.url.raw_path.decode())
        return httpx.Response(r.status_code, content=r.content, headers={"content-type": "application/json"})

    return httpx.Client(transport=httpx.MockTransport(handler), base_url="http://lever.test/v1"), state


def test_429_sleeps_retry_after_then_succeeds(env):
    store, http, conn, _ = env
    sleeps = []
    flaky, state = _flaky(http, 0, 2, {"Retry-After": "3"})
    res = run_sync(conn, LeverClient(flaky, sleeper=sleeps.append), page_size=100)
    assert res.status == "ok" and sleeps == [3.0, 3.0]
    assert one(conn, "select count(*) from raw_records where record_type='opportunity'") == len(store.opportunities)


def test_429_gives_up_after_five_attempts_dead_letters_and_keeps_bookmark(env):
    store, http, conn, _ = env
    sleeps = []
    flaky, state = _flaky(http, 0, None, {"Retry-After": "2"})
    res = run_sync(conn, LeverClient(flaky, sleeper=sleeps.append), page_size=100)
    assert res.status == "rate_limited" and state["n"] == 5 and sleeps == [2.0] * 4
    assert one(conn, "select count(*) from dead_letter where source='lever' and resolved_at is null") == 1
    assert one(conn, "select count(*) from raw_records") == 0
    assert conn.execute("select count(*) from sync_state where watermark is not null").fetchone()[0] == 0


def test_429_mid_run_keeps_committed_pages_and_watermark_then_resumes(env, dsn):
    store, http, conn, client = env
    # page 1 = 1 list call + one notes call per opportunity; fail from the next call on
    flaky, state = _flaky(http, 1 + 10, None, {"Retry-After": "1"})
    res = run_sync(conn, LeverClient(flaky, sleeper=lambda s: None), page_size=10)
    assert res.status == "rate_limited" and res.pages == 1
    assert one(conn, "select count(*) from raw_records where record_type='opportunity'") == 10
    assert one(conn, "select watermark from sync_state") is None  # not advanced mid-listing
    assert one(conn, "select cursor from sync_state") is not None
    run_sync(conn, client, page_size=10)
    resumed = snapshot(dsn)
    reset(dsn)
    run_sync(conn, client, page_size=10)
    assert snapshot(dsn) == resumed and resumed["dupes"] == []


def test_in_process_crash_after_page_k_resumes_without_duplicates(env, dsn):
    store, http, conn, client = env

    def boom(page):
        if page == 2:
            raise RuntimeError("simulated crash")

    with pytest.raises(RuntimeError):
        run_sync(conn, client, page_size=7, on_page=boom)
    assert one(conn, "select count(*) from raw_records where record_type='opportunity'") == 14
    assert one(conn, "select watermark from sync_state") is None
    run_sync(conn, client, page_size=7)
    crashed = snapshot(dsn)
    reset(dsn)
    run_sync(conn, client, page_size=7)
    assert snapshot(dsn) == crashed and crashed["dupes"] == []
    assert len(crashed["raw"]) == len(store.opportunities) + sum(len(v) for v in store.notes.values())


def test_a_record_that_fails_to_normalize_goes_to_dead_letter_and_the_rest_land(env):
    store, http, conn, _ = env
    good = {"id": "opp-good", "name": "Good", "emails": ["G@Example.com"], "createdAt": 1700000000000, "updatedAt": 1700000000000}
    bad_time = {"id": "opp-bad", "name": "Bad", "createdAt": "yesterday", "updatedAt": 1700000000001}
    no_id = {"name": "No id", "createdAt": 1700000000000}

    def handler(req):
        p = req.url.path
        if p == "/v1/opportunities":
            return httpx.Response(200, json={"data": [good, bad_time, no_id], "hasNext": False})
        return httpx.Response(200, json={"data": [], "hasNext": False})

    client = LeverClient(httpx.Client(transport=httpx.MockTransport(handler), base_url="http://lever.test/v1"))
    res = run_sync(conn, client)
    assert res.dead_lettered == 2 and res.status == "ok"
    assert one(conn, "select email from identities where source_record_id='opp-good'") == "g@example.com"
    assert one(conn, "select count(*) from identities") == 1
    assert one(conn, "select count(*) from raw_records where source_record_id='opp-bad'") == 1
    assert one(conn, "select count(*) from dead_letter where resolved_at is null") == 2
    run_sync(conn, client)  # same failures again: one row each, attempts counted
    assert one(conn, "select count(*) from dead_letter where resolved_at is null") == 2
    assert one(conn, "select max(attempts) from dead_letter") == 2


def test_reconcile_reports_a_mismatch(env):
    store, http, conn, client = env
    run_sync(conn, client)
    assert all(m["match"] for m in reconcile(conn, client).values())
    conn.execute("delete from raw_records where record_type='note' and ctid = (select ctid from raw_records where record_type='note' limit 1)")
    conn.commit()
    r = reconcile(conn, client)
    assert r["note"]["match"] is False and r["note"]["source"] == r["note"]["landed"] + 1 and r["opportunity"]["match"]


def test_wrong_api_key_is_a_clear_error_and_leaves_the_bookmark(env):
    store, http, conn, client = env
    run_sync(conn, client)
    before = conn.execute("select cursor, watermark, records_seen, updated_at from sync_state").fetchall()
    client.http.auth = ("wrong-key", "")
    with pytest.raises(LeverAuthError, match="LEVER_API_KEY"):
        run_sync(conn, client)
    assert conn.execute("select cursor, watermark, records_seen, updated_at from sync_state").fetchall() == before
    assert KEY not in str(before)


def test_unreachable_server_is_a_clear_error_and_writes_nothing(env):
    store, http, conn, client = env
    dead = LeverClient.from_config("http://127.0.0.1:9", "k")
    with pytest.raises(LeverUnavailable, match="cannot reach Lever"):
        run_sync(conn, dead)
    assert one(conn, "select count(*) from raw_records") == 0 and one(conn, "select count(*) from sync_state") == 0


def test_config_comes_from_the_environment():
    assert from_env({"LEVER_BASE_URL": "https://api.lever.co/v1/", "LEVER_API_KEY": "k"}) == ("https://api.lever.co/v1", "k")
    with pytest.raises(ValueError, match="LEVER_API_KEY"):
        from_env({"LEVER_BASE_URL": "x"})

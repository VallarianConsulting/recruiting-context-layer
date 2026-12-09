"""Support for the admin tests: a small hand-made database, and a client logged in to the app. Not a test module."""

from __future__ import annotations

import json
import re
import time

import psycopg
import pytest
from fastapi.testclient import TestClient

from recruiting_context_layer.admin import Settings, create_app
from recruiting_context_layer.pipeline import embed_new_chunks, refresh_profiles, rescore_open_searches
from recruiting_context_layer.search import MODEL_DIM, StubEmbedder
from tests.test_pipeline_world import drop_db, has_pgvector, scratch_db

EMB = StubEmbedder(dim=MODEL_DIM)
PASSWORD = "correct horse battery"

PEOPLE = {   # key: (id_code, name, email, phone, [(source, record id, kind, name, email, phone)], message)
    "jonathan": ("C-000001", "Robert Reyes", "r.reyes@northgate.io", "(512) 555-0148",
                 [("lever", "opp-robert", "candidate_record", "Robert Reyes", "r.reyes@northgate.io", "(512) 555-0148")],
                 "I'm at Northgate now. I'm currently a VP Engineering. I'm based in Austin. I'm open to relocating."),
    "jon": ("C-000002", "Bob Reyes", "bobreyes.dev@gmail.com", "(512) 555-0148",
            [("gmail", "g-bob", "message_participant", "Bob Reyes", "bobreyes.dev@gmail.com", "(512) 555-0148")],
            "I'm at Northgate now. I'm currently a Head of Eng. Targeting $240-280k base."),
    "priya": ("C-000003", "Priya Natarajan", "priya@ledgerline.example", "(415) 555-0100",
              [("lever", "opp-priya", "candidate_record", "Priya Natarajan", "priya@ledgerline.example", "(415) 555-0100")],
              "I'm at Ledgerline now. I'm currently a VP Engineering. I'm based in Austin. On comp, I'm targeting $250-270k base. I'm open to relocating."),
    "marcus": ("C-000004", "Marcus Holt", "marcus@paystream.example", "(206) 555-0190",
               [("lever", "opp-marcus", "candidate_record", "Marcus Holt", "marcus@paystream.example", "(206) 555-0190")],
               "I'm at Paystream now. I'm currently a Director of Engineering. I'm based in Seattle. I'm not relocating."),
}


def seed(conn) -> dict:
    """Four people (two of them a possible duplicate), one document each with chunks and vectors, extraction rows,
    profiles and scores for one open search, a review pair, a failed transcript, and a Lever sync state."""
    ids: dict[str, str] = {}
    co = conn.execute("insert into companies (name, industry, city) values ('Northgate', 'payments', 'Austin') returning id").fetchone()[0]
    sid = conn.execute("insert into searches (company_id, role_title, status, opened_at, lead_recruiter) "
                       "values (%s, 'Head of Engineering', 'open', now(), 'Sam') returning id", (co,)).fetchone()[0]
    for key, (code, name, email, phone, idents, said) in PEOPLE.items():
        pid = conn.execute("insert into people (id_code, display_name, primary_email, phone) values (%s,%s,%s,%s) returning id",
                           (code, name, email, phone)).fetchone()[0]
        ids[key] = str(pid)
        for source, rid, kind, dname, em, ph in idents:
            conn.execute("insert into identities (person_id, source, source_record_id, kind, display_name, email, phone, occurred_at) "
                         "values (%s,%s,%s,%s,%s,%s,%s, now() - interval '3 days')", (pid, source, rid, kind, dname, em, ph))
            if source == "lever":
                conn.execute("insert into raw_records (source, source_record_id, record_type, payload, payload_hash) values (%s,%s,'opportunity',%s,'h')",
                             (source, rid, json.dumps({"id": rid, "name": dname, "emails": [em], "phones": [ph], "headline": "Engineering leader"})))
        iid = conn.execute("insert into interactions (kind, occurred_at, subject, participants, source, source_record_id) "
                           "values ('email', now() - interval '2 days', %s, '[]', 'gmail', %s) returning id", (f"Call about {name}", f"msg-{key}")).fetchone()[0]
        did = conn.execute("insert into documents (interaction_id, source, source_record_id, format, title, content, occurred_at) "
                           "values (%s,'gmail',%s,'plain',%s,%s, now() - interval '2 days') returning id",
                           (iid, f"msg-{key}", f"About {name}", said)).fetchone()[0]
        cid = conn.execute("insert into chunks (document_id, seq, content, source, thread_id, occurred_at, speaker, person_ids, resolved) "
                           "values (%s,0,%s,'gmail',%s, now() - interval '2 days', %s, %s::uuid[], true) returning id",
                           (did, said, f"t-{key}", name, [pid])).fetchone()[0]
        for field, pat, end in (("current_company", r"I'm at ", " now"), ("current_title", r"I'm currently an? ", ".")):
            m = re.search(pat, said)
            if m:
                v = said[m.end():].split(end)[0]
                conn.execute("insert into extractions (document_id, chunk_id, person_id, field, value, confidence, review_state) "
                             "values (%s,%s,%s,%s,%s,0.95,'auto')", (did, cid, pid, field, json.dumps({"value": v, "citations": [str(cid)]})))
        if "not relocating" in said:
            conn.execute("insert into extractions (document_id, chunk_id, person_id, field, value, confidence, review_state) values (%s,%s,%s,'relocation',%s,0.9,'auto')",
                         (did, cid, pid, json.dumps({"value": "not_open", "citations": [str(cid)]})))
    conn.execute("insert into identity_review (record_a_source, record_a_id, record_b_source, record_b_id, score) values "
                 "('gmail','g-bob','lever','opp-robert',0.83)")
    conn.execute("insert into dead_letter (source, source_record_id, payload, error) values ('zoom', 'bad-call.vtt', '{}', 'unreadable timestamp on line 4')")
    conn.execute("insert into sync_state (source, last_success_at, records_seen) values ('lever', now() - interval '4 minutes', 4)")
    conn.execute("insert into audit_log (actor, action, entity_type, entity_id, after) values ('system', 'person.created', 'person', %s, '{}')", (ids["priya"],))
    conn.commit()
    embed_new_chunks(conn, lambda: EMB)
    refresh_profiles(conn, lambda: EMB)
    rescore_open_searches(conn, lambda: EMB)
    conn.commit()
    ids["search"] = str(sid)
    return ids


@pytest.fixture(scope="module")
def admin_db(database_url):
    name, dsn = scratch_db(database_url, "admin")
    if not has_pgvector(dsn):
        drop_db(database_url, name)
        pytest.skip("pgvector extension not available in this Postgres: the admin screens need person_profiles and vectors")
    yield dsn
    drop_db(database_url, name)


TRUNCATE = ("truncate people, identities, documents, interactions, chunks, extractions, scores, pipeline_state, audit_log, "
            "identity_review, person_redirects, raw_records, searches, companies, person_profiles, sync_state, dead_letter, "
            "candidate_briefs, brief_runs, outcomes cascade")


@pytest.fixture()
def db(admin_db):
    """The scratch database, reset and seeded for every test. Yields (dsn, ids, connection as the superuser)."""
    with psycopg.connect(admin_db, autocommit=False) as conn:
        conn.execute(TRUNCATE)
        conn.commit()
        ids = seed(conn)
        yield admin_db, ids, conn


def make_client(dsn: str, **kw) -> TestClient:
    cfg = Settings(database_url=dsn, password=PASSWORD, secret=b"test-secret-key", run_inline=True)
    app = create_app(cfg, embedder=EMB, **kw)
    client = TestClient(app, base_url="http://admin.test", follow_redirects=False)
    r = client.post("/login", data={"password": PASSWORD})
    assert r.status_code == 303, r.text
    return client


def token(client: TestClient) -> str:
    """The CSRF token the app derives from this client's session cookie."""
    from recruiting_context_layer.admin import auth

    return auth.csrf_token(b"test-secret-key", client.cookies.get(auth.COOKIE))


def q(dsn: str, sql: str, *args):
    with psycopg.connect(dsn, autocommit=True) as c:
        return c.execute(sql, args or None).fetchall()


def wait_until(fn, seconds: float = 5.0):
    end = time.time() + seconds
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False

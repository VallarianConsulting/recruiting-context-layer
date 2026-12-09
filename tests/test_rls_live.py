"""Live Postgres tests: apply the migrations to a scratch database and prove
the RLS OFF states at the database — the M1 spec's "row-level security from
day one", including the agent-role-cannot-write proof.

Gated on RCL_TEST_DATABASE_URL (see conftest). Each run creates its own
database (rcl_test_<pid>) and drops it afterwards. The pgvector migration is
applied when the extension exists; where it does not, the vector test skips
with the reason named.
"""

from __future__ import annotations

import os

import psycopg
import pytest

from tests.paths import MIGRATIONS_DIR

MIGRATIONS = sorted(MIGRATIONS_DIR.glob("*.sql"))


def _scratch_dsn(database_url: str, db_name: str) -> str:
    """Swap the database name in a postgresql:// URL, keeping userinfo,
    host and query parameters (sslmode and friends) intact."""
    scheme, rest = database_url.split("://", 1)
    userinfo, at, hostpart = rest.rpartition("@")
    host, sep, dbandquery = hostpart.partition("/")
    db, qmark, query = dbandquery.partition("?")
    prefix = f"{scheme}://{userinfo}{at}" if at else f"{scheme}://"
    suffix = f"?{query}" if query else ""
    return f"{prefix}{host}/{db_name}{suffix}"


@pytest.fixture(scope="module")
def db(database_url):
    db_name = f"rcl_test_{os.getpid()}"
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{db_name}"')
        conn.execute(f'create database "{db_name}"')
    dsn = _scratch_dsn(database_url, db_name)
    vector_available = True
    with psycopg.connect(dsn, autocommit=True) as conn:
        for path in MIGRATIONS:
            try:
                conn.execute(path.read_text())
            except psycopg.Error as exc:
                if path.name == "0005_vector.sql":
                    vector_available = False
                    print(f"\n[rls] pgvector unavailable, skipping vector migration: {exc}")
                else:
                    raise
        # Seed as the superuser (bypasses RLS by design) so SELECTs have rows.
        conn.execute(
            "insert into companies (name, industry) values ('Alderworks', 'fintech')"
        )
        conn.execute(
            "insert into people (id_code, display_name, kind) "
            "values ('C-900001', 'Test Person', 'candidate')"
        )
        conn.execute(
            "insert into people (id_code, display_name, kind) "
            "values ('C-900002', 'Redirect Target', 'candidate')"
        )
    yield dsn, vector_available
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{db_name}" with (force)')


def _connect_as(dsn: str, role: str) -> psycopg.Connection:
    conn = psycopg.connect(dsn, autocommit=True)
    conn.execute(f"set role {role}")
    return conn


# ------------------------------------------------------------- agent_readonly


def test_agent_readonly_can_read(db):
    dsn, _ = db
    with _connect_as(dsn, "agent_readonly") as conn:
        n = conn.execute("select count(*) from people").fetchone()[0]
        assert n >= 2


@pytest.mark.parametrize("statement", [
    "insert into people (id_code, display_name) values ('C-900003', 'Sneak')",
    "insert into audit_log (actor, action, entity_type) values ('x','y','z')",
    "insert into person_redirects (old_person_id, new_person_id) "
    "select id, id from people limit 1",
    "update people set display_name = 'Changed'",
    "delete from people",
    "update audit_log set actor = 'hacked'",
    "delete from audit_log",
    "delete from person_redirects",
])
def test_agent_readonly_writes_are_refused_at_the_database(db, statement):
    """The first wall: agent_readonly holds SELECT grants only, so every write
    fails with insufficient_privilege (42501) before RLS is even consulted.
    A syntax error would surface differently — that would be a false pass, so
    the sqlstate is asserted."""
    dsn, _ = db
    with _connect_as(dsn, "agent_readonly") as conn, pytest.raises(psycopg.Error) as excinfo:
        conn.execute(statement)
    assert excinfo.value.sqlstate == "42501", f"wrong error for {statement!r}: {excinfo.value}"


def test_rls_policy_wall_blocks_writes_when_grants_are_widened(db):
    """The second wall, proven live: widen the grants (as superuser) and the
    RLS policies still block. UPDATE/DELETE with no matching policy filter
    every row out (rowcount 0, no error); INSERT with no policy still raises
    42501. This is the OFF state that holds even if someone broadens grants
    later — the policy layer is the backstop."""
    dsn, _ = db
    with psycopg.connect(dsn, autocommit=True) as conn:  # superuser
        conn.execute("grant insert, update, delete on people to agent_readonly")
        conn.execute("grant update, delete on audit_log to agent_readonly")
    try:
        with _connect_as(dsn, "agent_readonly") as conn:
            assert conn.execute("update people set display_name = 'Changed'").rowcount == 0
            assert conn.execute("delete from people").rowcount == 0
            assert conn.execute("update audit_log set actor = 'hacked'").rowcount == 0
            assert conn.execute("delete from audit_log").rowcount == 0
            with pytest.raises(psycopg.Error) as excinfo:
                conn.execute(
                    "insert into people (id_code, display_name) values ('C-900009', 'Sneak')"
                )
            assert excinfo.value.sqlstate == "42501"
        with _connect_as(dsn, "agent_readonly") as conn:
            assert conn.execute("select count(*) from people").fetchone()[0] == 2, \
                "a write landed past the policy wall"
    finally:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute("revoke insert, update, delete on people from agent_readonly")
            conn.execute("revoke update, delete on audit_log from agent_readonly")
    with _connect_as(dsn, "agent_readonly") as conn, pytest.raises(psycopg.Error) as excinfo:
        conn.execute("update people set display_name = 'Changed'")
    assert excinfo.value.sqlstate == "42501"


# ------------------------------------------------------------------ recruiter


def test_recruiter_writes_business_tables_and_appends_audit(db):
    dsn, _ = db
    with _connect_as(dsn, "recruiter") as conn:
        conn.execute("insert into companies (name) values ('Bright+Labs')")
        conn.execute(
            "insert into audit_log (actor, action, entity_type, entity_id) "
            "values ('recruiter', 'test.insert', 'companies', 'x')"
        )


def test_recruiter_audit_log_is_append_only(db):
    """audit_log is append-only for recruiter at BOTH walls: the update and
    delete grants are revoked (42501), and no RLS update/delete policy exists
    either."""
    dsn, _ = db
    with _connect_as(dsn, "recruiter") as conn:
        conn.execute(
            "insert into audit_log (actor, action, entity_type) "
            "values ('recruiter', 'test.append', 'test')"
        )
        for statement in ("update audit_log set actor = 'tampered'",
                          "delete from audit_log"):
            with pytest.raises(psycopg.Error) as excinfo:
                conn.execute(statement)
            assert excinfo.value.sqlstate == "42501", statement


def test_recruiter_cannot_delete(db):
    """No DELETE grant and no delete policy: recruiter deletions never land."""
    dsn, _ = db
    with _connect_as(dsn, "recruiter") as conn, pytest.raises(psycopg.Error) as excinfo:
        conn.execute("delete from companies where name = 'Bright+Labs'")
    assert excinfo.value.sqlstate == "42501"





# ---------------------------------------------------------------------- admin


def test_admin_merge_writes_redirect_and_audit(db):
    """The merge shape the spec describes: surviving ID kept, old ID redirects,
    change in the audit log — all as admin."""
    dsn, _ = db
    with _connect_as(dsn, "admin") as conn:
        conn.execute("insert into people (id_code, display_name) values ('C-900004', 'Admin Made Me')")
        conn.execute("update people set current_title = 'VP' where display_name = 'Admin Made Me'")
        conn.execute("delete from companies where name = 'Bright+Labs'")
        conn.execute(
            "insert into person_redirects (old_person_id, new_person_id) "
            "select o.id, n.id from people o, people n "
            "where o.display_name = 'Test Person' and n.display_name = 'Redirect Target'"
        )
        conn.execute(
            "insert into audit_log (actor, action, entity_type, entity_id, after) "
            "values ('admin', 'person.merge', 'person', "
            "(select id::text from people where display_name = 'Test Person'), "
            "'{\"redirected_to\": \"Redirect Target\"}'::jsonb)"
        )
        redirected = conn.execute(
            "select count(*) from person_redirects r join people p on p.id = r.old_person_id "
            "where p.display_name = 'Test Person'"
        ).fetchone()[0]
        assert redirected == 1


# -------------------------------------------------------------------- vectors


def test_vector_migration(db):
    dsn, vector_available = db
    if not vector_available:
        pytest.skip("pgvector extension not installed on this Postgres — "
                    "0005_vector.sql not applied here; CI covers it with pgvector/pgvector:pg17")
    with psycopg.connect(dsn, autocommit=True) as conn:
        cols = conn.execute(
            "select column_name from information_schema.columns "
            "where table_name = 'chunks' and column_name = 'embedding'"
        ).fetchall()
        assert cols, "chunks.embedding missing after 0005_vector.sql"


# ------------------------------------------------------------------ M3 apply


def test_apply_resolution_merge_writes_redirect_and_audit(db):
    """M3 merge: absorbed person keeps a permanent redirect, both records
    repoint to the survivor, and the audit log records the merge."""
    dsn, _vector = db
    from recruiting_context_layer.identity.apply import apply_resolution
    from recruiting_context_layer.identity.records import IdentityRecord
    from recruiting_context_layer.identity.resolve import Resolution

    recs = [
        IdentityRecord("gmail", "M3A:from", "message_participant", "MergeAlice",
                       emails=("alice.m3@test.local",)),
        IdentityRecord("gmail", "M3A:to", "message_participant", "MergeBob",
                       emails=("bob.m3@test.local",)),
    ]
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("insert into people (id_code, kind, display_name) "
                     "values ('C-900010', 'candidate', 'MergeAlice')")
        conn.execute("insert into people (id_code, kind, display_name) "
                     "values ('C-900011', 'candidate', 'MergeBob')")
        pa = conn.execute("select id from people where id_code = 'C-900010'").fetchone()[0]
        pb = conn.execute("select id from people where id_code = 'C-900011'").fetchone()[0]
        conn.execute(
            "insert into identities (person_id, source, source_record_id, kind, "
            "display_name, email) values (%s, 'gmail', 'M3A:from', "
            "'message_participant', 'MergeAlice', 'alice.m3@test.local')", (pa,))
        conn.execute(
            "insert into identities (person_id, source, source_record_id, kind, "
            "display_name, email) values (%s, 'gmail', 'M3A:to', "
            "'message_participant', 'MergeBob', 'bob.m3@test.local')", (pb,))
        # a chunk about the absorbed person must re-tag onto the survivor
        iid = conn.execute(
            "insert into interactions (kind, occurred_at, subject, participants, "
            "source, source_record_id) values ('email', '2026-03-01T10:00:00Z', "
            "'m3 merge test', '[]', 'gmail', 'M3A:chunk') returning id").fetchone()[0]
        doc_id = conn.execute(
            "insert into documents (interaction_id, source, source_record_id, format, "
            "content, occurred_at) values (%s, 'gmail', 'M3A:chunk', 'plain', "
            "'chunk about the absorbed person', '2026-03-01T10:00:00Z') returning id",
            (iid,)).fetchone()[0]
        conn.execute(
            "insert into chunks (document_id, seq, content, person_ids, resolved) "
            "values (%s, 1, 'chunk about the absorbed person', ARRAY[%s]::uuid[], true)",
            (doc_id, pb))

    res = Resolution._for_test(recs, {("gmail", "M3A:from"): 0, ("gmail", "M3A:to"): 0},
                               [], 0.9, 0.5)
    with psycopg.connect(dsn, autocommit=True) as conn:
        summary = apply_resolution(conn, res, actor="m3-test")

    assert summary["merges"], summary
    assert summary["merges"][0]["absorbed_person_id"] == str(pb)
    with psycopg.connect(dsn, autocommit=True) as conn:
        rows = conn.execute(
            "select p.id_code from identities i join people p on p.id = i.person_id "
            "where i.source_record_id in ('M3A:from', 'M3A:to')"
        ).fetchall()
        assert {r[0] for r in rows} == {"C-900010"}, "both records must repoint to the survivor"
        tag = conn.execute(
            "select person_ids from chunks where document_id = %s", (doc_id,)
        ).fetchone()[0]
        assert [str(x) for x in tag] == [str(pa)], (
            f"chunk must re-tag onto the survivor, got {tag}"
        )
        red = conn.execute(
            "select o.id_code, n.id_code from person_redirects r "
            "join people o on o.id = r.old_person_id "
            "join people n on n.id = r.new_person_id "
            "where o.id_code = 'C-900011'"
        ).fetchall()
        assert [(r[0], r[1]) for r in red] == [("C-900011", "C-900010")], \
            "absorbed person needs a permanent redirect to the survivor"
        aud = conn.execute(
            "select count(*) from audit_log "
            "where actor = 'm3-test' and action = 'person.merge'"
        ).fetchone()[0]
        assert aud == 1, "merge must be audited exactly once"


def test_apply_resolution_split_mints_new_id(db):
    """M3 split: the keeper keeps its permanent ID; the other half gets a
    freshly minted ID and an audit row. IDs are never reused."""
    dsn, _vector = db
    from recruiting_context_layer.identity.apply import apply_resolution
    from recruiting_context_layer.identity.records import IdentityRecord
    from recruiting_context_layer.identity.resolve import Resolution

    recs = [
        IdentityRecord("calendar", "M3S:att:0", "event_attendee", "SplitCarol",
                       emails=("carol.m3@test.local",)),
        IdentityRecord("zoom", "M3S:spk:0", "transcript_speaker", "SplitCarol",
                       emails=("carol.m3@test.local",)),
    ]
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("insert into people (id_code, kind, display_name) "
                     "values ('C-900012', 'candidate', 'SplitCarol')")
        pc = conn.execute("select id from people where id_code = 'C-900012'").fetchone()[0]
        for src, rid in (("calendar", "M3S:att:0"), ("zoom", "M3S:spk:0")):
            conn.execute(
                "insert into identities (person_id, source, source_record_id, kind, "
                "display_name, email) values (%s, %s, %s, %s, 'SplitCarol', "
                "'carol.m3@test.local')", (pc, src, rid,
                "event_attendee" if src == "calendar" else "transcript_speaker"))

    res = Resolution._for_test(recs, {("calendar", "M3S:att:0"): 0, ("zoom", "M3S:spk:0"): 1},
                               [], 0.9, 0.5)
    with psycopg.connect(dsn, autocommit=True) as conn:
        summary = apply_resolution(conn, res, actor="m3-test-split")

    assert summary["splits"], summary
    with psycopg.connect(dsn, autocommit=True) as conn:
        rows = conn.execute(
            "select i.source_record_id, p.id_code from identities i "
            "join people p on p.id = i.person_id "
            "where i.source_record_id in ('M3S:att:0', 'M3S:spk:0')"
        ).fetchall()
        codes = {r[0]: r[1] for r in rows}
        assert codes["M3S:att:0"] == "C-900012", "keeper keeps its permanent ID"
        assert codes["M3S:spk:0"] != "C-900012", "split half must get a new ID"
        assert codes["M3S:spk:0"].startswith("C-9")
        aud = conn.execute(
            "select count(*) from audit_log "
            "where actor = 'm3-test-split' and action = 'person.split'"
        ).fetchone()[0]
        assert aud == 1, "split must be audited exactly once"


def test_identity_review_rls_and_decisions(db):
    """The review queue: pipeline writes (superuser/admin), recruiter approves
    or rejects, agent_readonly only reads, every decision audited."""
    dsn, _vector = db
    from recruiting_context_layer.identity.apply import decide_review_item

    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(
            "insert into identity_review (record_a_source, record_a_id, "
            "record_b_source, record_b_id, score) "
            "values ('gmail', 'R1:from', 'lever', 'R2', 0.7)"
        )
        rid = str(conn.execute(
            "select id from identity_review where record_a_id = 'R1:from'"
        ).fetchone()[0])

    # agent_readonly cannot insert (SELECT-only grants: refused at the grant wall)
    with _connect_as(dsn, "agent_readonly") as conn, pytest.raises(psycopg.Error) as excinfo:
        conn.execute(
            "insert into identity_review (record_a_source, record_a_id, "
            "record_b_source, record_b_id, score) "
            "values ('gmail', 'X', 'lever', 'Y', 0.6)"
        )
    assert excinfo.value.sqlstate == "42501"

    # recruiter cannot insert either — the pipeline owns inserts
    with _connect_as(dsn, "recruiter") as conn, pytest.raises(psycopg.Error) as excinfo:
        conn.execute(
            "insert into identity_review (record_a_source, record_a_id, "
            "record_b_source, record_b_id, score) "
            "values ('gmail', 'X', 'lever', 'Y', 0.6)"
        )
    assert excinfo.value.sqlstate == "42501"

    # recruiter approves: state flips, decision audited
    with _connect_as(dsn, "recruiter") as conn:
        decide_review_item(conn, rid, approved=True, actor="recruiter-one")
    with psycopg.connect(dsn, autocommit=True) as conn:
        state = conn.execute(
            "select state, reviewed_by from identity_review where id = %s", (rid,)
        ).fetchone()
        assert state == ("approved", "recruiter-one")
        aud = conn.execute(
            "select count(*) from audit_log "
            "where actor = 'recruiter-one' and action = 'identity_review.approved'"
        ).fetchone()[0]
        assert aud == 1

    # a decided item cannot be decided again
    with _connect_as(dsn, "recruiter") as conn, pytest.raises(ValueError):
        decide_review_item(conn, rid, approved=False, actor="recruiter-one")

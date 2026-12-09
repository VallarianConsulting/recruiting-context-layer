"""Static checks on the migration SQL: the M1 schema contract.

The live behaviour (RLS actually refusing writes) is proven in
test_rls_live.py against a real Postgres; these checks keep the SQL honest
about the contract even where the live tests skip.
"""

from __future__ import annotations

import re

from tests.paths import MIGRATIONS_DIR

TABLES = [
    "companies", "people", "identities", "searches", "interactions",
    "documents", "chunks", "extractions", "scores", "outcomes", "audit_log",
]

CORE = (MIGRATIONS_DIR / "0002_core.sql").read_text()
RLS = (MIGRATIONS_DIR / "0003_rls.sql").read_text()
IDENTITY_REVIEW = (MIGRATIONS_DIR / "0006_identity_review.sql").read_text()


def test_every_spec_table_exists():
    for table in TABLES:
        assert re.search(rf"create table if not exists {table}\b", CORE), f"{table} missing"





def test_three_roles_created_nologin():
    for role in ("admin", "recruiter", "agent_readonly"):
        assert f"create role {role} nologin" in RLS


def test_agent_readonly_has_select_only():
    policies = re.findall(r"create policy (\w+) on (\w+)\s+for (\w+) to (\w+)", RLS)
    for name, table, command, role in policies:
        if role == "agent_readonly":
            assert command == "select", f"agent_readonly has a {command} policy on {table}"
    # and it does have select on every table
    selected = {table for _, table, command, role in policies
                if role == "agent_readonly" and command == "select"}
    # person_redirects joined the schema in the M1 spec update; it is read-only
    # for the agent role like every other table.
    assert selected == set(TABLES) | {"person_redirects"}


def test_recruiter_cannot_touch_audit_log_except_insert():
    policies = re.findall(r"create policy (\w+) on (\w+)\s+for (\w+) to (\w+)", RLS)
    audit_policies = [(name, command) for name, table, command, role in policies
                      if table == "audit_log" and role == "recruiter"]
    commands = {command for _, command in audit_policies}
    assert commands <= {"select", "insert"}, f"recruiter audit_log policies: {commands}"


def test_no_role_except_admin_can_delete():
    policies = re.findall(r"create policy (\w+) on (\w+)\s+for (\w+) to (\w+)", RLS)
    for name, table, command, role in policies:
        if command == "delete":
            assert role == "admin", f"{role} has a delete policy on {table}"


def test_audit_log_is_append_only_by_grant_too():
    assert "revoke update, insert on audit_log from recruiter" in RLS
# --------------------------------------------- permanent identity (M1 spec)


def test_people_id_code_contract():
    assert re.search(r"id_code\s+text not null unique", CORE), "people.id_code missing"
    assert re.search(r"check \(id_code ~ '\^C-\[0-9\]\{6\}\$'\)", CORE), "id_code format check missing"


def test_person_redirects_table():
    assert re.search(r"create table if not exists person_redirects", CORE)
    assert re.search(r"old_person_id\s+uuid primary key references people\(id\)", CORE)
    assert re.search(r"new_person_id\s+uuid not null references people\(id\)", CORE)
    assert "check (old_person_id <> new_person_id)" in CORE


def test_person_redirects_rls():
    assert "alter table person_redirects enable row level security" in RLS
    assert "alter table person_redirects force row level security" in RLS
    assert re.search(r"create policy admin_all on person_redirects\s+for all to admin", RLS)
    assert re.search(r"create policy recruiter_select on person_redirects\s+for select to recruiter", RLS)
    assert re.search(r"create policy agent_readonly_select on person_redirects\s+for select to agent_readonly", RLS)
    # no insert/update/delete policy for recruiter or agent_readonly: merges
    # are admin/system actions only.
    for role in ("recruiter", "agent_readonly"):
        assert not re.search(
            rf"create policy \w+ on person_redirects\s+for (insert|update|delete) to {role}",
            RLS,
        ), f"{role} can write person_redirects"


def test_identity_review_table():
    assert re.search(r"create table if not exists identity_review\b", IDENTITY_REVIEW)
    assert "unique (record_a_source, record_a_id, record_b_source, record_b_id)" in IDENTITY_REVIEW
    assert re.search(r"check \(state in \('queued', 'approved', 'rejected'\)\)", IDENTITY_REVIEW)
    assert re.search(r"score\s+numeric not null check \(score >= 0 and score <= 1\)", IDENTITY_REVIEW)


def test_identity_review_rls():
    assert "alter table identity_review enable row level security" in IDENTITY_REVIEW
    assert "alter table identity_review force row level security" in IDENTITY_REVIEW
    assert re.search(r"create policy admin_all on identity_review\s+for all to admin", IDENTITY_REVIEW)
    assert re.search(r"create policy recruiter_update on identity_review\s+for update to recruiter", IDENTITY_REVIEW)
    # the pipeline owns inserts; recruiters approve/reject only.
    for role in ("recruiter", "agent_readonly"):
        assert not re.search(
            rf"create policy \w+ on identity_review\s+for (insert|delete) to {role}",
            IDENTITY_REVIEW,
        ), f"{role} can insert/delete identity_review"

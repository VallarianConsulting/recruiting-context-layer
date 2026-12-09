"""Live tests for the read-only MCP server, against Postgres.

Gated on RCL_TEST_DATABASE_URL (see conftest): without it every test skips
with that reason named. Each module run builds its own scratch database,
applies the migrations, seeds a few rows as the superuser, and drops it.
"""

from __future__ import annotations

import asyncio
import json
import os

import psycopg
import pytest

pytest.importorskip("mcp", reason="the `mcp` optional dependency group is not installed")

from mcp.shared.memory import create_connected_server_and_client_session  # noqa: E402

from recruiting_context_layer.mcp_server.db import connect_readonly  # noqa: E402
from recruiting_context_layer.mcp_server.server import build_server  # noqa: E402
from tests.paths import MIGRATIONS_DIR  # noqa: E402
from tests.test_rls_live import _scratch_dsn  # noqa: E402

MIGRATIONS = sorted(MIGRATIONS_DIR.glob("*.sql"))


@pytest.fixture(scope="module")
def world(database_url):
    name = f"rcl_mcp_{os.getpid()}"
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{name}"')
        conn.execute(f'create database "{name}"')
    dsn = _scratch_dsn(database_url, name)
    ids: dict[str, str] = {}
    with psycopg.connect(dsn, autocommit=True) as conn:
        for path in MIGRATIONS:
            try:
                conn.execute(path.read_text())
            except psycopg.Error:
                if path.name != "0005_vector.sql":
                    raise
        co = conn.execute(
            "insert into companies (name, industry) values ('Alderworks', 'fintech') returning id"
        ).fetchone()[0]
        ids["a"] = str(conn.execute(
            "insert into people (id_code, display_name, current_title, current_company_id, location_city, "
            "primary_email) values ('C-800001', 'Maren Okafor', 'VP of Engineering', %s, 'Austin', "
            "'maren@example.com') returning id", (co,)).fetchone()[0])
        ids["b"] = str(conn.execute(
            "insert into people (id_code, display_name, current_title) values "
            "('C-800002', 'Dario Velasquez', 'Director of Finance') returning id").fetchone()[0])
        ids["old"] = str(conn.execute(
            "insert into people (id_code, display_name) values ('C-800003', 'M. Okafor') returning id"
        ).fetchone()[0])
        ids["gone"] = str(conn.execute(
            "insert into people (id_code, display_name, deleted_at) values "
            "('C-800004', 'Removed Person', now()) returning id").fetchone()[0])
        conn.execute("insert into person_redirects (old_person_id, new_person_id) values (%s, %s)",
                     (ids["old"], ids["a"]))
        conn.execute("insert into identities (person_id, source, source_record_id, kind, email) "
                     "values (%s, 'gmail', 'g-1', 'message_participant', 'maren@example.com')", (ids["a"],))
        ids["search"] = str(conn.execute(
            "insert into searches (company_id, role_title, status) values (%s, 'CTO', 'open') returning id",
            (co,)).fetchone()[0])
        iid = conn.execute(
            "insert into interactions (kind, occurred_at, subject, source, source_record_id) "
            "values ('transcript', now(), 'Intro call', 'zoom', 'z-1') returning id").fetchone()[0]
        ids["interaction"] = str(iid)
        doc = conn.execute(
            "insert into documents (interaction_id, source, source_record_id, format, title, content) "
            "values (%s, 'zoom', 'z-1', 'plain', 'Intro call', 'x') returning id", (iid,)).fetchone()[0]
        ids["doc"] = str(doc)
        ids["chunk1"] = str(conn.execute(
            "insert into chunks (document_id, seq, content, person_ids) values (%s, 0, "
            "'Maren said her compensation expectation is around four hundred thousand, "
            "and she is open to relocating to Denver.', %s) returning id", (doc, [ids["a"]])).fetchone()[0])
        ids["chunk2"] = str(conn.execute(
            "insert into chunks (document_id, seq, content, person_ids) values (%s, 1, "
            "'Dario asked about the equity refresh schedule.', %s) returning id",
            (doc, [ids["b"]])).fetchone()[0])
    yield dsn, ids
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{name}" with (force)')


@pytest.fixture
def server(world):
    dsn, _ = world
    return build_server(connect=lambda: connect_readonly(dsn))


def call(server, tool: str, **args):
    """Invoke a tool through FastMCP's own dispatch and return the structured dict."""
    _, structured = asyncio.run(server.call_tool(tool, args))
    return structured


# ---------------------------------------------------------------- tool behaviour


def test_search_people_by_title_and_company(server, world):
    _, ids = world
    out = call(server, "search_people", query="VP engineering Alderworks")
    assert [r["person"]["id"] for r in out["results"]] == [ids["a"]]
    assert out["results"][0]["citations"][0] == {"type": "person", "id": ids["a"], "id_code": "C-800001"}


def test_search_people_via_conversation_text_cites_chunks(server, world):
    _, ids = world
    out = call(server, "search_people", query="relocating")
    assert [r["person"]["id"] for r in out["results"]] == [ids["a"]]
    cites = out["results"][0]["citations"]
    assert {"type": "chunk", "chunk_id": ids["chunk1"], "document_id": ids["doc"]} in cites


def test_search_people_hides_soft_deleted_and_respects_limit(server):
    assert call(server, "search_people", query="Removed")["count"] == 0
    assert call(server, "search_people", query="Okafor", limit=1)["count"] == 1


def test_get_person_by_code_and_uuid(server, world):
    _, ids = world
    by_code = call(server, "get_person", id_or_code="C-800001")
    by_uuid = call(server, "get_person", id_or_code=ids["a"])
    assert by_code["found"] and by_code["person"] == by_uuid["person"]
    assert by_code["person"]["current_company"] == "Alderworks"
    assert by_code["identities"][0]["source"] == "gmail"
    assert by_code["conversation_counts"]["chunks"] == 1
    assert any(c["type"] == "identity" for c in by_code["citations"])


def test_get_person_follows_redirect(server, world):
    _, ids = world
    out = call(server, "get_person", id_or_code="C-800003")
    assert out["person"]["id"] == ids["a"]
    assert out["redirected_from"] == [ids["old"]]


def test_get_person_unknown_and_deleted(server):
    assert call(server, "get_person", id_or_code="C-899999")["found"] is False
    assert call(server, "get_person", id_or_code="not-an-id")["found"] is False
    assert call(server, "get_person", id_or_code="C-800004")["found"] is False


def test_search_conversations_scoped_to_person_with_citations(server, world):
    _, ids = world
    out = call(server, "search_conversations", person_id=ids["a"], query="compensation")
    assert out["count"] == 1
    cite = out["results"][0]["citation"]
    assert cite["chunk_id"] == ids["chunk1"]
    assert cite["document_id"] == ids["doc"]
    assert cite["interaction_id"] == ids["interaction"]
    # Another person's chunk never leaks into this person's results.
    assert call(server, "search_conversations", person_id=ids["a"], query="equity")["count"] == 0
    # A redirected id searches the surviving person.
    assert call(server, "search_conversations", person_id="C-800003", query="compensation")["count"] == 1


def test_search_conversations_unknown_person(server):
    out = call(server, "search_conversations", person_id="C-899999", query="x")
    assert out["found"] is False and out["results"] == []


def test_brief_and_playbook_not_generated_yet_when_rows_absent(server, world):
    """The tables exist (migration 0012) and hold no row for this person or search."""
    _, ids = world
    brief = call(server, "get_candidate_brief", person_id=ids["a"])
    assert brief["status"] == "not_generated_yet"
    playbook = call(server, "get_client_playbook", search_id=ids["search"])
    assert playbook["status"] == "not_generated_yet"
    assert call(server, "get_client_playbook", search_id="nope")["status"] == "invalid_search_id"


def test_brief_and_playbook_not_generated_yet_when_tables_absent(server, world):
    dsn, ids = world
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("alter table candidate_briefs rename to candidate_briefs_held")
        conn.execute("alter table client_playbooks rename to client_playbooks_held")
        try:
            assert call(server, "get_candidate_brief", person_id=ids["a"])["status"] == "not_generated_yet"
            assert call(server, "get_client_playbook", search_id=ids["search"])["status"] == "not_generated_yet"
        finally:
            conn.execute("alter table candidate_briefs_held rename to candidate_briefs")
            conn.execute("alter table client_playbooks_held rename to client_playbooks")


def test_brief_and_playbook_returned_when_rows_exist(server, world):
    dsn, ids = world
    with psycopg.connect(dsn, autocommit=True) as conn:
        try:
            conn.execute("insert into candidate_briefs (person_id, content, rendered, model) "
                         "values (%s, '{\"summary\": \"Strong fit\"}', 'Strong fit', 'm')", (ids["a"],))
            conn.execute("insert into client_playbooks (search_id, content, rendered, model) "
                         "values (%s, '{\"summary\": \"Lead with scale\"}', 'Lead with scale', 'm')", (ids["search"],))
            brief = call(server, "get_candidate_brief", person_id=ids["a"])
            assert brief["status"] == "ok" and brief["candidate_brief"]["rendered"] == "Strong fit"
            assert brief["citations"][0]["type"] == "candidate_briefs"
            pb = call(server, "get_client_playbook", search_id=ids["search"])
            assert pb["status"] == "ok" and pb["client_playbook"]["rendered"] == "Lead with scale"
        finally:
            conn.execute("delete from candidate_briefs")
            conn.execute("delete from client_playbooks")


# ------------------------------------------------------------------ OFF state


@pytest.mark.parametrize("statement", [
    "insert into people (id_code, display_name) values ('C-800099', 'Sneak')",
    "update people set display_name = 'x'",
    "delete from chunks",
    "insert into audit_log (actor, action, entity_type) values ('a', 'b', 'c')",
])
def test_off_state_writes_refused_at_the_database(world, statement):
    """A raw write through the very connection the server uses is refused by Postgres."""
    dsn, _ = world
    with connect_readonly(dsn) as conn:
        assert conn.execute("select current_user as u").fetchone()["u"] == "agent_readonly"
        with pytest.raises(psycopg.errors.InsufficientPrivilege) as exc:
            conn.execute(statement)
        print(f"OFF-STATE PROOF: {statement!r} -> {type(exc.value).__name__}: {str(exc.value).strip()}")


def test_off_state_nothing_was_written(world):
    dsn, _ = world
    with psycopg.connect(dsn, autocommit=True) as conn:
        assert conn.execute("select count(*) from people where id_code = 'C-800099'").fetchone()[0] == 0


# ---------------------------------------------------------- end to end (MCP client)


def test_end_to_end_client_to_server(world):
    dsn, ids = world
    server = build_server(connect=lambda: connect_readonly(dsn))

    async def run():
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            tools = await client.list_tools()
            names = {t.name for t in tools.tools}
            res = await client.call_tool("search_conversations",
                                         {"person_id": ids["a"], "query": "relocating"})
            return names, res

    names, res = asyncio.run(run())
    assert names == {"search_people", "get_person", "search_conversations",
                     "get_candidate_brief", "get_client_playbook"}
    assert not res.isError
    payload = json.loads(res.content[0].text)
    assert payload["count"] == 1
    assert payload["results"][0]["citation"]["chunk_id"] == ids["chunk1"]

"""Offline checks for the MCP server: no database needed."""

from __future__ import annotations

import pytest

pytest.importorskip("mcp", reason="the `mcp` optional dependency group is not installed")

from recruiting_context_layer.mcp_server.db import AGENT_ROLE, dsn_from_env  # noqa: E402
from recruiting_context_layer.mcp_server.server import build_server  # noqa: E402


def test_registers_exactly_the_five_read_tools():
    import asyncio

    tools = asyncio.run(build_server(connect=lambda: None).list_tools())
    assert {t.name for t in tools} == {
        "search_people", "get_person", "search_conversations",
        "get_candidate_brief", "get_client_playbook",
    }


def test_connects_as_agent_readonly_role():
    assert AGENT_ROLE == "agent_readonly"


def test_missing_dsn_names_the_variable(monkeypatch):
    monkeypatch.delenv("RCL_MCP_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="RCL_MCP_DATABASE_URL"):
        dsn_from_env()

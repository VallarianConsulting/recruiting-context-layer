"""Read-only MCP server for the context layer (M5).

The server connects as the `agent_readonly` database role. Writes are refused
by the database itself, not by application code; see docs/mcp-server.md.
"""

from .server import build_server, main

__all__ = ["build_server", "main"]

# MCP server (read-only)

A Model Context Protocol server built on the official `mcp` Python SDK
(FastMCP). It gives agents read access to people, conversations, candidate
briefs and client playbooks, and nothing else.

## Run

```
pip install -e ".[mcp]"
export RCL_MCP_DATABASE_URL=postgresql://<login>@<host>/<db>
rcl-mcp-server            # stdio transport
```

## Tools

| Tool | Returns |
|------|---------|
| `search_people(query, limit)` | People matching name, code, email, title, company or location, or whose conversation text matches. |
| `get_person(id_or_code)` | One person by UUID or `C-000123` code. A merged person resolves through `person_redirects` to the surviving record; the response lists `redirected_from`. Soft-deleted people are not returned. |
| `search_conversations(person_id, query, limit)` | Keyword hits over the chunks tied to one person. |
| `get_candidate_brief(person_id)` | The generated brief, or `status: "not_generated_yet"`. |
| `get_client_playbook(search_id)` | The generated playbook, or `status: "not_generated_yet"`. |

`limit` is clamped to 1-50. Query syntax is Postgres `websearch_to_tsquery`
(quoted phrases, `-excluded`, `or`).

### Citations

Every result carries `citations`. A conversation hit cites
`chunk_id`, `document_id` and `interaction_id`; a person cites the person row
(`id`, `id_code`) and, when the match came from conversation text, the
matching chunks; `get_person` also cites the identity rows (source system
records) behind the person.

### Briefs and playbooks

The tools read `candidate_briefs` (keyed by `person_id`) and
`client_playbooks` (keyed by `search_id`). Until those tables exist and hold a
row for the key, the tools answer `not_generated_yet` instead of failing.

## Read-only guarantee (off state)

The server opens each connection and runs `SET ROLE agent_readonly`. That
role holds `SELECT` grants and `SELECT` row-level-security policies only
(migrations `0003_rls.sql`). The server contains no write-blocking code of
its own: the database refuses the write. `tests/test_mcp_live.py` proves it
by issuing raw `INSERT`, `UPDATE` and `DELETE` statements through the
server's own connection factory and asserting
`psycopg.errors.InsufficientPrivilege` (`permission denied for table ...`).

For production, point `RCL_MCP_DATABASE_URL` at a login role that is a
member of `agent_readonly` and has no other privileges, so the role switch is
belt and braces rather than the only barrier.

## Search today and the seam for vectors

Search is keyword only: Postgres full-text over `chunks.content_tsv`.
`recruiting_context_layer/mcp_server/retrieval.py` defines the `Retriever`
protocol (`search_chunks(conn, query, person_id, limit) -> list[Hit]`).
A vector or hybrid backend implements that protocol and is passed to
`build_server(retriever=...)`; the tools and their citation shape do not
change.

## Tests

`tests/test_mcp_offline.py` needs no database. `tests/test_mcp_live.py`
needs `RCL_TEST_DATABASE_URL` (skips with that reason named otherwise) and
includes one end-to-end run with the SDK's in-memory client session.

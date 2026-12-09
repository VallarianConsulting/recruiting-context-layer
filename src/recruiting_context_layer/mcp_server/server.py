"""FastMCP server: five read-only tools over the context layer.

Every result carries `citations`: ids of the documents, chunks, interactions
or person rows the answer came from, so an agent can quote its sources.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

import psycopg
from mcp.server.fastmcp import FastMCP

from .db import Connect, connect_readonly
from .retrieval import KeywordRetriever, Retriever

MAX_LIMIT = 50
_CODE_RE = re.compile(r"^C-[0-9]{6}$", re.IGNORECASE)
_MAX_REDIRECT_HOPS = 10
SNIPPET_CHARS = 400


def _limit(limit: int) -> int:
    return max(1, min(int(limit), MAX_LIMIT))


def _snippet(text: str) -> str:
    return text if len(text) <= SNIPPET_CHARS else text[:SNIPPET_CHARS].rstrip() + "..."


def _person_row(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(r["id"]),
        "id_code": r["id_code"],
        "display_name": r["display_name"],
        "kind": r["kind"],
        "primary_email": r["primary_email"],
        "location": ", ".join(x for x in (r["location_city"], r["location_region"], r["location_country"]) if x),
        "current_title": r["current_title"],
        "current_company": r.get("company_name"),
    }


def _resolve_person(conn: psycopg.Connection, id_or_code: str) -> tuple[dict | None, list[str]]:
    """Look a person up by uuid or C-code, following person_redirects."""
    key = id_or_code.strip()
    chain: list[str] = []
    for _ in range(_MAX_REDIRECT_HOPS):
        if _CODE_RE.match(key):
            row = conn.execute(
                "select p.*, co.name as company_name from people p "
                "left join companies co on co.id = p.current_company_id where p.id_code = %s",
                (key.upper(),),
            ).fetchone()
        else:
            try:
                uid = str(uuid.UUID(key))
            except ValueError:
                return None, chain
            row = conn.execute(
                "select p.*, co.name as company_name from people p "
                "left join companies co on co.id = p.current_company_id where p.id = %s",
                (uid,),
            ).fetchone()
        if row is None:
            return None, chain
        red = conn.execute(
            "select new_person_id::text as n from person_redirects where old_person_id = %s",
            (row["id"],),
        ).fetchone()
        if red is None:
            return (None if row["deleted_at"] else row), chain
        chain.append(str(row["id"]))
        key = red["n"]
    return None, chain


def _generated_artifact(
    conn: psycopg.Connection, table: str, key_col: str, key: str, label: str
) -> dict[str, Any]:
    """Fetch a generated artifact (M6 builds the tables); degrade cleanly."""
    not_yet = {"status": "not_generated_yet", "message": f"No {label} has been generated yet.", "citations": []}
    exists = conn.execute("select to_regclass(%s) is not null as ok", (f"public.{table}",)).fetchone()["ok"]
    if not exists:
        return not_yet
    try:
        row = conn.execute(
            f"select to_jsonb(t) as j from {table} t where t.{key_col} = %s limit 1",  # noqa: S608 - fixed names
            (key,),
        ).fetchone()
    except psycopg.errors.UndefinedColumn:
        return not_yet
    if row is None:
        return not_yet
    j = row["j"]
    cites = [{"type": table, "id": str(j["id"])}] if j.get("id") else []
    return {"status": "ok", label.replace(" ", "_"): j, "citations": cites}


def build_server(
    connect: Connect | None = None, retriever: Retriever | None = None
) -> FastMCP:
    """Create the server. `connect` returns a fresh agent_readonly connection."""
    connect = connect or connect_readonly
    retriever = retriever or KeywordRetriever()
    mcp = FastMCP("recruiting-context-layer")

    @mcp.tool()
    def search_people(query: str, limit: int = 10) -> dict[str, Any]:
        """Keyword search over people: name, code, email, title, company, and
        the text of conversations they appear in. Each match lists the chunk
        citations that matched, when the match came from conversation text."""
        lim = _limit(limit)
        with connect() as conn:
            rows = conn.execute(
                """
                select p.*, co.name as company_name,
                       ts_rank(to_tsvector('english',
                           coalesce(p.display_name,'') || ' ' || coalesce(p.current_title,'') || ' ' ||
                           coalesce(co.name,'') || ' ' || coalesce(p.location_city,'') || ' ' ||
                           coalesce(p.location_region,'')), q.tsq)::float8 as profile_rank
                  from people p
                  left join companies co on co.id = p.current_company_id,
                       websearch_to_tsquery('english', %(q)s) as q(tsq)
                 where p.deleted_at is null
                   and (
                     to_tsvector('english',
                           coalesce(p.display_name,'') || ' ' || coalesce(p.current_title,'') || ' ' ||
                           coalesce(co.name,'') || ' ' || coalesce(p.location_city,'') || ' ' ||
                           coalesce(p.location_region,'')) @@ q.tsq
                     or p.display_name ilike '%%' || %(q)s || '%%'
                     or p.id_code = upper(%(q)s)
                     or lower(p.primary_email) = lower(%(q)s)
                     or exists (select 1 from chunks c
                                 where c.person_ids @> array[p.id] and c.content_tsv @@ q.tsq)
                   )
                 order by profile_rank desc, p.display_name, p.id
                 limit %(lim)s
                """,
                {"q": query, "lim": lim},
            ).fetchall()
            results = []
            for r in rows:
                hits = conn.execute(
                    """
                    select c.id::text as chunk_id, c.document_id::text as document_id,
                           c.content
                      from chunks c, websearch_to_tsquery('english', %s) as q(tsq)
                     where c.person_ids @> array[%s::uuid] and c.content_tsv @@ q.tsq
                     order by ts_rank(c.content_tsv, q.tsq) desc, c.id limit 3
                    """,
                    (query, r["id"]),
                ).fetchall()
                person = _person_row(r)
                citations = [{"type": "person", "id": person["id"], "id_code": person["id_code"]}]
                citations += [
                    {"type": "chunk", "chunk_id": h["chunk_id"], "document_id": h["document_id"]}
                    for h in hits
                ]
                results.append({"person": person, "matched_text": [_snippet(h["content"]) for h in hits],
                                "citations": citations})
        return {"query": query, "count": len(results), "results": results}

    @mcp.tool()
    def get_person(id_or_code: str) -> dict[str, Any]:
        """Fetch one person by uuid or readable code (C-000123). Merged people
        resolve through person_redirects to the surviving record."""
        with connect() as conn:
            row, chain = _resolve_person(conn, id_or_code)
            if row is None:
                return {"found": False, "id_or_code": id_or_code, "citations": []}
            idents = conn.execute(
                "select id::text as id, source, source_record_id, kind, email "
                "from identities where person_id = %s order by source, source_record_id",
                (row["id"],),
            ).fetchall()
            counts = conn.execute(
                "select count(*)::int as chunks, count(distinct document_id)::int as documents "
                "from chunks where person_ids @> array[%s::uuid]",
                (row["id"],),
            ).fetchone()
        person = _person_row(row)
        return {
            "found": True,
            "person": person,
            "redirected_from": chain,
            "identities": idents,
            "conversation_counts": counts,
            "citations": [{"type": "person", "id": person["id"], "id_code": person["id_code"]}]
            + [{"type": "identity", "id": i["id"], "source": i["source"]} for i in idents],
        }

    @mcp.tool()
    def search_conversations(person_id: str, query: str, limit: int = 10) -> dict[str, Any]:
        """Search emails, meeting notes and transcripts tied to one person
        (uuid or C-code). Each hit cites its chunk, document and interaction."""
        lim = _limit(limit)
        with connect() as conn:
            row, _ = _resolve_person(conn, person_id)
            if row is None:
                return {"found": False, "person_id": person_id, "results": [], "citations": []}
            hits = retriever.search_chunks(conn, query, str(row["id"]), lim)
        results = [
            {
                "text": _snippet(h.content),
                "score": h.score,
                "source": h.source,
                "occurred_at": h.occurred_at,
                "speaker": h.speaker,
                "citation": {"type": "chunk", "chunk_id": h.chunk_id, "document_id": h.document_id,
                             "interaction_id": h.interaction_id, "seq": h.seq},
            }
            for h in hits
        ]
        return {
            "found": True,
            "person_id": str(row["id"]),
            "query": query,
            "count": len(results),
            "results": results,
            "citations": [r["citation"] for r in results],
        }

    @mcp.tool()
    def get_candidate_brief(person_id: str) -> dict[str, Any]:
        """Return the generated candidate brief, or say it is not generated yet."""
        with connect() as conn:
            row, _ = _resolve_person(conn, person_id)
            if row is None:
                return {"found": False, "person_id": person_id, "citations": []}
            out = _generated_artifact(conn, "candidate_briefs", "person_id", str(row["id"]), "candidate brief")
        out["person_id"] = str(row["id"])
        return out

    @mcp.tool()
    def get_client_playbook(search_id: str) -> dict[str, Any]:
        """Return the generated client playbook for a search, or say it is not generated yet."""
        try:
            sid = str(uuid.UUID(search_id.strip()))
        except ValueError:
            return {"status": "invalid_search_id", "search_id": search_id, "citations": []}
        with connect() as conn:
            out = _generated_artifact(conn, "client_playbooks", "search_id", sid, "client playbook")
        out["search_id"] = sid
        return out

    return mcp


def main() -> None:
    """Run over stdio. Requires RCL_MCP_DATABASE_URL."""
    build_server().run()

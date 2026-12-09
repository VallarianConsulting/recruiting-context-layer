"""Retrieval backends for conversation search.

Today only keyword search exists: Postgres full-text over `chunks.content_tsv`
(already in the schema). The `Retriever` protocol is the seam for vector and
hybrid search: a backend that returns the same `Hit` rows can be passed to
`build_server(retriever=...)` and the tools do not change. Reciprocal rank
fusion belongs inside such a backend, not in the tool layer.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import psycopg


@dataclass(frozen=True)
class Hit:
    chunk_id: str
    document_id: str
    interaction_id: str | None
    content: str
    score: float
    source: str | None
    occurred_at: str | None
    speaker: str | None
    seq: int


class Retriever(Protocol):
    def search_chunks(
        self, conn: psycopg.Connection, query: str, person_id: str | None, limit: int
    ) -> list[Hit]: ...


class KeywordRetriever:
    """Full-text search with websearch syntax (quoted phrases, -exclusions)."""

    def search_chunks(
        self, conn: psycopg.Connection, query: str, person_id: str | None, limit: int
    ) -> list[Hit]:
        rows = conn.execute(
            """
            select c.id::text as chunk_id, c.document_id::text as document_id,
                   d.interaction_id::text as interaction_id, c.content,
                   ts_rank(c.content_tsv, q.tsq)::float8 as score,
                   coalesce(c.source, d.source) as source,
                   coalesce(c.occurred_at, d.occurred_at)::text as occurred_at,
                   c.speaker, c.seq
              from chunks c
              join documents d on d.id = c.document_id,
                   websearch_to_tsquery('english', %(q)s) as q(tsq)
             where c.content_tsv @@ q.tsq
               and (%(pid)s::uuid is null or c.person_ids @> array[%(pid)s::uuid])
             order by score desc, c.id
             limit %(lim)s
            """,
            {"q": query, "pid": person_id, "lim": limit},
        ).fetchall()
        return [Hit(**r) for r in rows]

"""Shared pieces of the pipeline stages: result types, the signature table, the candidate definition."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

# Who is a candidate: a person the identity step created from a candidate record in the applicant tracking system.
# The identity step mints every cluster as kind 'candidate' (staff and client contacts included), so the
# pipeline narrows to people with a Lever record: those are the people extraction, profiles and matching are about.
# Override with `candidate_sql` (a boolean SQL expression over the alias `p` = people) when the firm's data differs.
CANDIDATE_SQL = (
    "p.kind = 'candidate' and p.deleted_at is null and exists "
    "(select 1 from identities li where li.person_id = p.id and li.source = 'lever')"
)


@dataclass
class StageResult:
    """What one stage did. ``processed`` is the number of units it (re)did; zero means it found nothing to do."""

    name: str
    processed: int = 0
    skipped_reason: str | None = None
    errors: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)

    @property
    def changed(self) -> bool:
        return self.processed > 0

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "processed": self.processed, "skipped_reason": self.skipped_reason,
                "errors": list(self.errors), "details": dict(self.details)}


def rows(conn: Any, sql: str, params: Any = None) -> list[tuple]:
    """Run a query and return plain tuples whatever row factory the connection uses."""
    from psycopg.rows import tuple_row

    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute(sql, params)
        return cur.fetchall() if cur.description else []


def has_column(conn: Any, table: str, column: str) -> bool:
    return bool(rows(conn, "select 1 from information_schema.columns where table_schema = current_schema() "
                           "and table_name = %s and column_name = %s", (table, column)))


def has_table(conn: Any, table: str) -> bool:
    return bool(rows(conn, "select 1 from information_schema.tables where table_schema = current_schema() "
                           "and table_name = %s", (table,)))


def stored_signatures(conn: Any, stage: str) -> dict[str, tuple[str, str]]:
    """key -> (signature, status) for every unit the stage has finished."""
    return {k: (s, st) for k, s, st in rows(
        conn, "select key, signature, status from pipeline_state where stage = %s", (stage,))}


def save_signature(conn: Any, stage: str, key: str, signature: str, *, status: str = "ok",
                   detail: str | None = None) -> None:
    conn.execute(
        "insert into pipeline_state (stage, key, signature, status, detail) values (%s, %s, %s, %s, %s) "
        "on conflict (stage, key) do update set signature = excluded.signature, status = excluded.status, "
        "detail = excluded.detail, updated_at = now()", (stage, key, signature, status, detail))


def default_embedder() -> Any:
    """The shipped embedder (bge-small on CPU), or the deterministic stub when RCL_EMBEDDER=stub."""
    from ..search.embedder import MODEL_DIM, SentenceTransformerEmbedder, StubEmbedder

    if os.environ.get("RCL_EMBEDDER", "").lower() == "stub":
        return StubEmbedder(dim=MODEL_DIM)
    return SentenceTransformerEmbedder()


def default_llm() -> Any:
    """The OpenRouter client, configured from the environment (OPENROUTER_API_KEY)."""
    from ..extraction import ExtractionConfig, OpenRouterClient

    return OpenRouterClient(ExtractionConfig.from_env())


def resolve_factory(value: Any, factory: Callable[[], Any], probe: str) -> Callable[[], Any]:
    """A zero-argument getter for a service that may be given as an instance, a factory, or not at all.
    The service is built on first use, so a run with nothing to do never loads a model or needs a key."""
    cache: list[Any] = []

    def get() -> Any:
        if not cache:
            if value is None:
                cache.append(factory())
            elif hasattr(value, probe):
                cache.append(value)
            else:
                cache.append(value())
        return cache[0]

    return get

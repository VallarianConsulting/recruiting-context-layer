"""``run_downstream``: the six stages in order, each idempotent, each isolated from the others' failures."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..extraction import ExtractionConfig
from .chunks import chunk_new_documents
from .common import (CANDIDATE_SQL, StageResult, default_embedder, default_llm, resolve_factory)
from .embed import embed_new_chunks
from .extract import extract_changed_threads
from .identity import resolve_new_identities
from .profiles import refresh_profiles
from .rescore import DEFAULT_TOP_K, rescore_open_searches

STAGES = ("identity", "chunks", "extraction", "embeddings", "profiles", "rescore")


@dataclass
class DownstreamResult:
    stages: dict[str, StageResult] = field(default_factory=dict)

    @property
    def changed(self) -> bool:
        return any(r.changed for r in self.stages.values())

    @property
    def errors(self) -> list[str]:
        return [f"{name}: {e}" for name, r in self.stages.items() for e in r.errors]

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict[str, Any]:
        return {name: r.as_dict() for name, r in self.stages.items()}


def run_downstream(conn: Any, *, since: datetime | None = None, embedder: Any = None, llm: Any = None,
                   extraction_config: ExtractionConfig | None = None, scorer: Any = "auto",
                   reranker: Any = None, candidate_sql: str = CANDIDATE_SQL, top_k: int = DEFAULT_TOP_K,
                   stages: tuple[str, ...] = STAGES, actor: str = "pipeline") -> DownstreamResult:
    """Everything that follows a sync, in order: identity, chunks, extraction, embeddings, profiles, re-scoring.

    Each stage finds its own pending work (nothing is passed between stages but the database), commits when it
    finishes, and records an error rather than stopping the others. Re-running with no new data changes nothing.
    ``embedder`` and ``llm`` may each be an instance, a zero-argument factory, or None (the environment decides:
    bge-small and OpenRouter); they are built only when a stage has work for them. ``since`` narrows the chunk and
    extraction stages to what landed or was linked at or after that time; leave it out to catch up on everything pending.
    """
    emb = resolve_factory(embedder, default_embedder, "encode")
    model = resolve_factory(llm, default_llm, "complete")
    cfg = extraction_config or ExtractionConfig()
    plan = {
        "identity": lambda: resolve_new_identities(conn, scorer=scorer, actor=actor),
        "chunks": lambda: chunk_new_documents(conn, since=since),
        "extraction": lambda: extract_changed_threads(conn, model, config=cfg, candidate_sql=candidate_sql, since=since),
        "embeddings": lambda: embed_new_chunks(conn, emb),
        "profiles": lambda: refresh_profiles(conn, emb, candidate_sql=candidate_sql),
        "rescore": lambda: rescore_open_searches(conn, emb, top_k=top_k, reranker=reranker),
    }
    unknown = [s for s in stages if s not in plan]
    if unknown:
        raise ValueError(f"unknown stage(s) {unknown}; use {list(STAGES)}")
    out = DownstreamResult()
    for name in STAGES:
        if name not in stages:
            continue
        try:
            res = plan[name]()
            conn.commit()
        except Exception as exc:   # one stage failing must not stop the stages that do not depend on it
            conn.rollback()
            res = StageResult(name, errors=[f"{type(exc).__name__}: {str(exc)[:300]}"])
        out.stages[name] = res
    return out

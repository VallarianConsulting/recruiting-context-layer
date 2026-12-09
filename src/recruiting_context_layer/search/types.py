"""Search result types. Every hit cites the chunk it came from."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime


@dataclass(frozen=True)
class Citation:
    """Where a hit comes from: enough to open the exact email or transcript line."""
    chunk_id: str
    document_id: str | None = None
    source: str | None = None
    thread_id: str | None = None
    speaker: str | None = None
    occurred_at: datetime | None = None
    interaction_id: str | None = None
    seq: int | None = None


@dataclass(frozen=True)
class SearchHit:
    chunk_id: str
    text: str
    person_ids: tuple[str, ...]
    score: float                 # fused RRF score
    vector_rank: int | None      # 1-based rank in the vector leg, None if absent there
    fts_rank: int | None         # 1-based rank in the full-text leg, None if absent there
    citation: Citation


@dataclass(frozen=True)
class PersonHit:
    person_id: str
    score: float
    citations: tuple[Citation, ...] = field(default_factory=tuple)

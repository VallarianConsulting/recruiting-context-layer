"""Stage 4: embed chunks that have no vector yet."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..search.db import embed_pending_chunks
from .common import StageResult, has_column, rows


def embed_new_chunks(conn: Any, embedder: Callable[[], Any], *, batch_size: int = 32,
                     limit: int | None = None) -> StageResult:
    """Embed resolved chunks whose ``embedding`` is null (new, or cleared because their text changed).

    Nothing pending means the embedder is never built. Without pgvector (no ``embedding`` column) the stage is skipped.
    """
    result = StageResult("embed")
    if not has_column(conn, "chunks", "embedding"):
        result.skipped_reason = "pgvector is not installed (chunks.embedding does not exist)"
        return result
    pending = rows(conn, "select count(*) from chunks where embedding is null and resolved")[0][0]
    result.details["pending"] = pending
    if not pending:
        result.skipped_reason = "every resolved chunk has an embedding"
        return result
    with conn.transaction():
        result.processed = embed_pending_chunks(conn, embedder(), batch_size=batch_size, limit=limit)
    return result

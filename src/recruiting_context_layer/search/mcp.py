"""Hybrid retrieval behind the MCP server's ``Retriever`` seam (``mcp_server.retrieval``).

    from recruiting_context_layer.search.mcp import HybridRetriever
    build_server(retriever=HybridRetriever(SentenceTransformerEmbedder()))

Returns the same ``Hit`` rows as the keyword retriever, so the tools do not change. The score is the
fused RRF score. Chunks without an embedding yet are still found by the full-text leg.
"""
from __future__ import annotations

from .db import hybrid_search
from .embedder import Embedder


class HybridRetriever:
    def __init__(self, embedder: Embedder):
        self._embedder = embedder

    def search_chunks(self, conn, query: str, person_id: str | None, limit: int):
        from ..mcp_server.retrieval import Hit

        hits = hybrid_search(conn, self._embedder, query, person_id=person_id, limit=limit)
        return [Hit(chunk_id=h.chunk_id, document_id=h.citation.document_id or "",
                    interaction_id=h.citation.interaction_id, content=h.text, score=h.score,
                    source=h.citation.source,
                    occurred_at=None if h.citation.occurred_at is None else str(h.citation.occurred_at),
                    speaker=h.citation.speaker, seq=h.citation.seq or 0) for h in hits]

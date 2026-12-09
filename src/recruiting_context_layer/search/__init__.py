"""Hybrid search (pgvector cosine + Postgres full-text, fused with reciprocal rank fusion)."""
from .embedder import (MODEL_DIM, MODEL_NAME, Embedder, SentenceTransformerEmbedder, StubEmbedder, cosine,
                       normalize, to_pgvector)
from .memory import IndexedChunk, MemoryIndex
from .rrf import DEFAULT_K, rrf_fuse
from .types import Citation, PersonHit, SearchHit

__all__ = ["Citation", "DEFAULT_K", "Embedder", "IndexedChunk", "MODEL_DIM", "MODEL_NAME", "MemoryIndex",
           "PersonHit", "SearchHit", "SentenceTransformerEmbedder", "StubEmbedder", "cosine", "normalize",
           "rrf_fuse", "to_pgvector"]

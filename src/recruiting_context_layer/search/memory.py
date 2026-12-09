"""In-memory hybrid index: same fusion and the same filters as the SQL path, no database needed.

Used by the unit tests and the benchmark. The full-text leg is a token-overlap stand-in for Postgres
``ts_rank_cd``; the SQL path (``db.py``) is what ships.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .embedder import Embedder, cosine, tokens
from .rrf import DEFAULT_K, rrf_fuse
from .types import Citation, SearchHit


@dataclass
class IndexedChunk:
    chunk_id: str
    text: str
    person_ids: tuple[str, ...]
    resolved: bool = True
    search_id: str | None = None
    source: str | None = None
    thread_id: str | None = None
    speaker: str | None = None
    vector: list[float] | None = None


class MemoryIndex:
    def __init__(self, embedder: Embedder):
        self.embedder = embedder
        self._chunks: dict[str, IndexedChunk] = {}
        self._deleted: set[str] = set()

    def add(self, chunks: Sequence[IndexedChunk]) -> None:
        todo = [c for c in chunks if c.vector is None]
        for c, v in zip(todo, self.embedder.encode([c.text for c in todo])):
            c.vector = v
        for c in chunks:
            self._chunks[c.chunk_id] = c

    def delete_person(self, person_id: str) -> None:
        """A deleted person returns nothing: every chunk that mentions them leaves search."""
        self._deleted.add(person_id)

    def _eligible(self, person_id: str | None, search_id: str | None) -> list[IndexedChunk]:
        out = []
        for c in self._chunks.values():
            if not c.resolved or self._deleted.intersection(c.person_ids):
                continue
            if person_id is not None and person_id not in c.person_ids:
                continue
            if search_id is not None and c.search_id != search_id:
                continue
            out.append(c)
        return out

    def search(self, query: str, *, person_id: str | None = None, search_id: str | None = None,
               limit: int = 10, candidates: int = 50, k: int = DEFAULT_K) -> list[SearchHit]:
        pool = self._eligible(person_id, search_id)
        qv = self.embedder.encode([query], is_query=True)[0]
        vec_rank = sorted(pool, key=lambda c: (-cosine(qv, c.vector or []), c.chunk_id))[:candidates]
        qt = set(tokens(query))
        fts = [(len(qt & set(tokens(c.text))), c) for c in pool]
        fts_rank = [c for n, c in sorted(fts, key=lambda x: (-x[0], x[1].chunk_id)) if n > 0][:candidates]
        v_pos = {c.chunk_id: i + 1 for i, c in enumerate(vec_rank)}
        f_pos = {c.chunk_id: i + 1 for i, c in enumerate(fts_rank)}
        fused = rrf_fuse([[c.chunk_id for c in vec_rank], [c.chunk_id for c in fts_rank]], k=k)
        hits = []
        for cid, score in fused[:limit]:
            c = self._chunks[str(cid)]
            hits.append(SearchHit(
                chunk_id=c.chunk_id, text=c.text, person_ids=c.person_ids, score=score,
                vector_rank=v_pos.get(c.chunk_id), fts_rank=f_pos.get(c.chunk_id),
                citation=Citation(chunk_id=c.chunk_id, source=c.source, thread_id=c.thread_id, speaker=c.speaker)))
        return hits

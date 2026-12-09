"""Hybrid search with the stub embedder: person filter, deleted people, citations, both legs fused."""
from recruiting_context_layer.search import IndexedChunk, MemoryIndex, StubEmbedder

A, B = "person-a", "person-b"


def make_index() -> MemoryIndex:
    idx = MemoryIndex(StubEmbedder())
    idx.add([
        IndexedChunk("c1", "Comp needs to land around 200k base for a vice president role", (A,), source="zoom", speaker="Ann"),
        IndexedChunk("c2", "Open to relocating for the right fintech role", (A,), source="gmail", thread_id="t1"),
        IndexedChunk("c3", "Comp expectation is 300k base and equity", (B,), source="gmail"),
        IndexedChunk("c4", "Comp talk but speakers were never resolved", (), resolved=False),
        IndexedChunk("c5", "Joint call about comp with both people", (A, B), source="zoom"),
    ])
    return idx


def test_person_filter_returns_only_that_persons_chunks():
    hits = make_index().search("comp base", person_id=A)
    assert hits and all(A in h.person_ids for h in hits)
    assert "c3" not in {h.chunk_id for h in hits}


def test_unresolved_chunks_never_returned():
    ids = {h.chunk_id for h in make_index().search("comp speakers unresolved", limit=10)}
    assert "c4" not in ids


def test_deleted_person_returns_nothing():
    idx = make_index()
    idx.delete_person(B)
    assert idx.search("comp base", person_id=B) == []
    assert {h.chunk_id for h in idx.search("comp base", limit=10)}.isdisjoint({"c3", "c5"})


def test_hits_cite_their_chunk():
    top = make_index().search("relocating fintech", person_id=A)[0]
    assert top.chunk_id == "c2"
    assert top.citation.chunk_id == "c2" and top.citation.thread_id == "t1" and top.citation.source == "gmail"


def test_fusion_uses_both_legs():
    top = make_index().search("comp base", person_id=A, limit=5)[0]
    assert top.vector_rank is not None and top.fts_rank is not None
    assert top.score > 1 / 61  # more than one leg contributed


def test_search_id_scope():
    idx = MemoryIndex(StubEmbedder())
    idx.add([IndexedChunk("x", "alpha role", (A,), search_id="s1"), IndexedChunk("y", "alpha role", (A,), search_id="s2")])
    assert [h.chunk_id for h in idx.search("alpha", search_id="s2")] == ["y"]

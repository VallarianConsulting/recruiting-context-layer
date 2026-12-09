"""Hybrid search on Postgres: pgvector cosine + full-text search, fused with reciprocal rank fusion.

Every query is person-scoped when ``person_id`` is given (``person_ids @> array[person]``) and always
excludes unresolved chunks and chunks that mention a soft-deleted person. Requires the ``db`` extra and
migrations 0005, 0008 and 0010.
"""
from __future__ import annotations

from collections.abc import Sequence

from .embedder import Embedder, to_pgvector
from .rrf import DEFAULT_K, rrf_fuse
from .types import Citation, PersonHit, SearchHit

_COLS = ("c.id, c.document_id, c.content, coalesce(c.source, d.source), c.thread_id, c.speaker, "
         "coalesce(c.occurred_at, d.occurred_at), c.person_ids, d.interaction_id, c.seq")
_FILTER = """
      c.resolved
  and (%(person)s::uuid is null or c.person_ids @> array[%(person)s::uuid])
  and (%(search)s::uuid is null or c.search_id = %(search)s::uuid)
  and not exists (select 1 from people p where p.id = any(c.person_ids) and p.deleted_at is not null)
"""
VECTOR_SQL = (f"select {_COLS} from chunks c join documents d on d.id = c.document_id where c.embedding is not null and {_FILTER} "
              "order by c.embedding <=> %(qv)s::vector limit %(n)s")
FTS_SQL = (f"select {_COLS} from chunks c join documents d on d.id = c.document_id where c.content_tsv @@ websearch_to_tsquery('english', %(q)s) and {_FILTER} "
           "order by ts_rank_cd(c.content_tsv, websearch_to_tsquery('english', %(q)s)) desc, c.id limit %(n)s")


def _rows(conn, sql: str, params) -> list[tuple]:
    """Run a query and return plain tuples whatever row factory the connection uses."""
    from psycopg.rows import tuple_row

    with conn.cursor(row_factory=tuple_row) as cur:
        cur.execute(sql, params)
        return cur.fetchall() if cur.description else []


def resolve_person_id(conn, person_id: str) -> str:
    """Follow merge redirects: an old id permanently redirects to the surviving person."""
    seen = {person_id}
    while True:
        rows = _rows(conn, "select new_person_id from person_redirects where old_person_id = %s", (person_id,))
        row = rows[0] if rows else None
        if not row or str(row[0]) in seen:
            return person_id
        person_id = str(row[0])
        seen.add(person_id)


def _hit_row(r) -> dict:
    return {"id": str(r[0]), "document_id": str(r[1]), "text": r[2], "source": r[3], "thread_id": r[4],
            "speaker": r[5], "occurred_at": r[6], "person_ids": tuple(str(p) for p in (r[7] or ())),
            "interaction_id": None if r[8] is None else str(r[8]), "seq": r[9]}


def hybrid_search(conn, embedder: Embedder, query: str, *, person_id: str | None = None,
                  search_id: str | None = None, limit: int = 10, candidates: int = 50,
                  k: int = DEFAULT_K) -> list[SearchHit]:
    if person_id is not None:
        person_id = resolve_person_id(conn, person_id)
    params = {"person": person_id, "search": search_id, "n": candidates, "q": query,
              "qv": to_pgvector(embedder.encode([query], is_query=True)[0])}
    vec = [_hit_row(r) for r in _rows(conn, VECTOR_SQL, params)]
    fts = [_hit_row(r) for r in _rows(conn, FTS_SQL, params)]
    by_id = {h["id"]: h for h in vec + fts}
    v_pos = {h["id"]: i + 1 for i, h in enumerate(vec)}
    f_pos = {h["id"]: i + 1 for i, h in enumerate(fts)}
    fused = rrf_fuse([[h["id"] for h in vec], [h["id"] for h in fts]], k=k)
    hits = []
    for cid, score in fused[:limit]:
        h = by_id[str(cid)]
        hits.append(SearchHit(
            chunk_id=h["id"], text=h["text"], person_ids=h["person_ids"], score=score,
            vector_rank=v_pos.get(h["id"]), fts_rank=f_pos.get(h["id"]),
            citation=Citation(chunk_id=h["id"], document_id=h["document_id"], source=h["source"],
                              thread_id=h["thread_id"], speaker=h["speaker"], occurred_at=h["occurred_at"],
                              interaction_id=h["interaction_id"], seq=h["seq"])))
    return hits


def rank_people(hits: Sequence[SearchHit]) -> list[PersonHit]:
    """Roll chunk hits up to people: a person's score is the sum of their chunks' fused scores."""
    score: dict[str, float] = {}
    cites: dict[str, list[Citation]] = {}
    for h in hits:
        for pid in h.person_ids:
            score[pid] = score.get(pid, 0.0) + h.score
            cites.setdefault(pid, []).append(h.citation)
    return [PersonHit(pid, s, tuple(cites[pid])) for pid, s in sorted(score.items(), key=lambda kv: (-kv[1], kv[0]))]


def embed_pending_chunks(conn, embedder: Embedder, batch_size: int = 32, limit: int | None = None) -> int:
    """Embed chunks that have no vector yet (new, or cleared because their text changed). Returns the count."""
    done = 0
    while limit is None or done < limit:
        rows = _rows(conn, "select id, content from chunks where embedding is null and resolved "
                           "order by created_at, id limit %s", (batch_size,))
        if not rows:
            break
        for (cid, _), vec in zip(rows, embedder.encode([r[1] for r in rows])):
            conn.execute("update chunks set embedding = %s::vector, embedding_model = %s where id = %s",
                         (to_pgvector(vec), embedder.name, cid))
        done += len(rows)
    return done

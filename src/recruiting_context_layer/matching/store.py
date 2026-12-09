"""Persist and query the per-domain profile vectors in ``person_profiles`` (migration 0011).

The database does the nearest-neighbour search per domain with the HNSW indexes; the blend is the same
arithmetic as ``domains.blend``. Writers are the admin and recruiter roles; ``agent_readonly`` can only read
(row-level security refuses its writes at the database).
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from ..search.embedder import to_pgvector
from .domains import DOMAINS


def upsert_domain_profile(conn, person_id: str, profile_text: str, texts: Mapping[str, str],
                          vectors: Mapping[str, Sequence[float]], model: str) -> None:
    """Write the profile text and every domain's text and vector for one person (a missing domain is stored as null)."""
    cols = ["person_id", "profile_text", "model"]
    vals: list = [person_id, profile_text, model]
    holders = ["%s", "%s", "%s"]
    for d in DOMAINS:
        cols += [f"{d}_text", f"{d}_embedding"]
        vals += [texts.get(d), to_pgvector(vectors[d]) if d in vectors else None]
        holders += ["%s", "%s::vector"]
    updates = ", ".join(f"{c} = excluded.{c}" for c in cols[1:])
    conn.execute(f"insert into person_profiles ({', '.join(cols)}) values ({', '.join(holders)}) "
                 f"on conflict (person_id) do update set {updates}, updated_at = now()", vals)


def domain_scores_sql(conn, query_vectors: Mapping[str, Sequence[float]], person_id: str) -> dict[str, float | None]:
    """Cosine similarity of one stored person to each query domain vector (null where the person has none)."""
    sel = ", ".join(f"1 - ({d}_embedding <=> %s::vector) as {d}" for d in query_vectors)
    row = conn.execute(f"select {sel} from person_profiles where person_id = %s",
                       [to_pgvector(v) for v in query_vectors.values()] + [person_id]).fetchone()
    return dict(zip(query_vectors, row)) if row else {}


def nearest_by_domain(conn, domain: str, query_vector: Sequence[float], limit: int = 10) -> list[tuple[str, float]]:
    """Top ``limit`` people for one domain, best first, using that domain's HNSW index."""
    if domain not in DOMAINS:
        raise ValueError(f"unknown domain {domain!r}")
    rows = conn.execute(f"select person_id::text, 1 - ({domain}_embedding <=> %s::vector) from person_profiles "
                        f"where {domain}_embedding is not null order by {domain}_embedding <=> %s::vector limit %s",
                        (to_pgvector(query_vector), to_pgvector(query_vector), limit)).fetchall()
    return [(r[0], float(r[1])) for r in rows]

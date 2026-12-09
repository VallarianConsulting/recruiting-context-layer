"""Stage 5: refresh ``person_profiles`` (the candidate tower) for people whose evidence changed."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from typing import Any

from ..matching.facts import DbFactSource
from ..matching.profile import build_profile
from ..matching.store import upsert_domain_profile
from ..search.embedder import to_pgvector
from .common import CANDIDATE_SQL, StageResult, has_table, rows, save_signature, stored_signatures

STAGE = "profile"

# Everything a profile is built from, hashed per candidate: their resolved chunks, their accepted extraction rows,
# their names and headlines. People with no resolved chunk have nothing to embed and are left out.
_CANDIDATES = """
select p.id::text,
  md5(coalesce((select string_agg(c.id::text || md5(c.content), ',' order by c.id)
                  from chunks c where c.person_ids @> array[p.id] and c.resolved), '') || '|'
   || coalesce((select string_agg(e.field || e.review_state || e.value::text, ',' order by e.field, e.value::text)
                  from extractions e where e.person_id = p.id and e.review_state in ('auto', 'approved')), '') || '|'
   || coalesce((select string_agg(coalesce(x.display_name, '') || coalesce(x.raw->>'headline', ''), ',' order by x.source, x.source_record_id)
                  from identities x where x.person_id = p.id), '')) as sig
from people p
where ({candidate})
  and exists (select 1 from chunks c where c.person_ids @> array[p.id] and c.resolved)
order by p.id_code
"""


def _names(conn: Any, person_id: str) -> list[str]:
    """Every name to strip from the person's text: their own, and everyone they share a chunk with."""
    return [r[0] for r in rows(conn, (
        "select distinct x.display_name from identities x where x.display_name is not null and "
        "(x.person_id = %s::uuid or x.person_id in (select unnest(c.person_ids) from chunks c where c.person_ids @> array[%s::uuid]))"),
        (person_id, person_id))]


def _history(conn: Any, person_id: str) -> list[str]:
    return [r[0] for r in rows(conn, (
        "select distinct x.raw->>'headline' from identities x where x.person_id = %s::uuid "
        "and nullif(x.raw->>'headline', '') is not null"), (person_id,))]


def _chunks(conn: Any, person_id: str) -> list[tuple[str, str]]:
    return [(str(i), t) for i, t in rows(conn, (
        "select c.id, c.content from chunks c where c.person_ids @> array[%s::uuid] and c.resolved "
        "order by c.occurred_at, c.document_id, c.seq"), (person_id,))]


def refresh_profiles(conn: Any, embedder: Callable[[], Any], *, candidate_sql: str = CANDIDATE_SQL,
                     batch_size: int = 16, limit: int | None = None) -> StageResult:
    """Rebuild and re-embed the profile (single vector plus the four domain vectors) of every candidate whose
    chunks, extractions, names or headlines changed. Profiles of people who no longer exist as candidates (merged
    away, soft-deleted) are removed."""
    result = StageResult("profiles")
    if not has_table(conn, "person_profiles"):
        result.skipped_reason = "pgvector is not installed (person_profiles does not exist)"
        return result
    with conn.transaction():
        removed = conn.execute(
            "delete from person_profiles pp where exists (select 1 from person_redirects r where r.old_person_id = pp.person_id) "
            "or exists (select 1 from people q where q.id = pp.person_id and q.deleted_at is not null)").rowcount
    result.details["removed"] = removed
    done = stored_signatures(conn, STAGE)
    have = {r[0] for r in rows(conn, "select person_id::text from person_profiles")}
    candidates = rows(conn, _CANDIDATES.format(candidate=candidate_sql))
    emb = embedder   # a getter; the model loads only when something is pending
    pending: list[tuple[str, str]] = []
    for pid, sig in candidates:
        sig = hashlib.sha256(sig.encode()).hexdigest()
        if pid not in have or done.get(pid, (None, ""))[0] != sig:
            pending.append((pid, sig))
    result.details["candidates"] = len(candidates)
    result.details["pending"] = len(pending)
    if not pending:
        result.skipped_reason = "every profile is current"
        return result
    model = emb()
    source = DbFactSource(conn)
    todo = pending[:limit]
    for start in range(0, len(todo), batch_size):
        batch = todo[start:start + batch_size]
        facts = source.facts_for_many([p for p, _ in batch])
        built = []
        for pid, sig in batch:
            prof = build_profile(pid, _names(conn, pid), _history(conn, pid), facts.get(pid, []), _chunks(conn, pid))
            if prof.text.strip():
                built.append((pid, sig, prof))
        texts: list[str] = []
        for _, _, prof in built:
            texts.append(prof.text)
            texts.extend(prof.domains[d] for d in sorted(prof.domains))
        vectors = iter(model.encode(texts)) if texts else iter(())
        for pid, sig, prof in built:
            single = next(vectors)
            domain_vecs = {d: next(vectors) for d in sorted(prof.domains)}
            with conn.transaction():
                upsert_domain_profile(conn, pid, prof.text, prof.domains, domain_vecs, model.name)
                conn.execute("update person_profiles set embedding = %s::vector where person_id = %s::uuid",
                             (to_pgvector(single), pid))
                save_signature(conn, STAGE, pid, sig)
            result.processed += 1
    return result

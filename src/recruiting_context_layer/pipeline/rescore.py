"""Stage 6: score every candidate profile against each open search and store the shortlist in ``scores``."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from ..matching.domains import DOMAINS, blend, describe
from ..matching.facts import TIER_LABEL, DbFactSource, seniority_tier
from ..matching.matcher import Match, TwoTowerMatcher
from ..matching.profile import SearchBrief, search_text
from ..matching.rules import FactSource, SearchRequirements, apply_rules
from ..matching.store import nearest_by_domain
from ..search.embedder import to_pgvector
from .common import StageResult, has_table, rows, save_signature, stored_signatures

STAGE = "rescore"
MODEL_PREFIX = "two-tower-domains"
DEFAULT_TOP_K = 25
CANDIDATE_POOL = 200   # per domain: how many nearest profiles the database returns before blending


@dataclass(frozen=True)
class OpenSearch:
    search_id: str
    brief: SearchBrief
    requirements: SearchRequirements


def model_version(embedder: Any) -> str:
    return f"{MODEL_PREFIX}:{embedder.name}"


def load_open_searches(conn: Any, search_id: str | None = None) -> list[OpenSearch]:
    """Open searches as matching inputs: the role, the client company, its industry and city (the role's location)."""
    out = []
    sql = ("select s.id::text, s.role_title, s.notes, c.name, c.industry, c.city from searches s "
           "join companies c on c.id = s.company_id where s.status = 'open'")
    params: tuple = ()
    if search_id:
        sql += " and s.id = %s::uuid"
        params = (search_id,)
    for sid, role, notes, company, industry, city in rows(conn, sql + " order by s.id", params):
        label = TIER_LABEL.get(seniority_tier(role) or "", "")
        must = ([f"seniority: {label}"] if label else []) + (
            [f"industry experience in {industry} or open to relocating"] if industry else [])
        text = notes or f"{role} for {company}" + (f", a {industry} company." if industry else ".")
        out.append(OpenSearch(sid, SearchBrief(sid, role, company, industry or "", label, text, tuple(must), city or ""),
                              SearchRequirements(location=city or None)))
    return out


def _domain_scores(conn: Any, query: Mapping[str, Sequence[float]], ids: Sequence[str]) -> dict[str, dict[str, float | None]]:
    sel = ", ".join(f"1 - ({d}_embedding <=> %s::vector)" for d in query)
    cur = rows(conn, f"select person_id::text, {sel} from person_profiles where person_id = any(%s::uuid[])",
               [to_pgvector(v) for v in query.values()] + [list(ids)])
    return {r[0]: dict(zip(query, [None if x is None else float(x) for x in r[1:]])) for r in cur}


def match_search(conn: Any, embedder: Any, search: OpenSearch, *, limit: int = 10,
                 fact_source: FactSource | None = None, reranker: Any | None = None) -> list[Match]:
    """Ranked candidates for one search, read from the stored profile vectors.

    The database finds the nearest profiles per domain with the HNSW indexes; the domain cosines are blended with
    the search's weights (the same arithmetic as ``TwoTowerMatcher``); the hard rules then flag, and sort flagged
    candidates below unflagged ones at similar scores. The fact source defaults to the database's extraction rows.
    """
    tower = TwoTowerMatcher(embedder, mode="domains")
    query = tower.search_domain_vectors(search.brief, search.requirements)
    weights = tower.weights_for(search.brief)
    pool: set[str] = set()
    for d, qv in query.items():
        pool.update(pid for pid, _ in nearest_by_domain(conn, d, qv, CANDIDATE_POOL))
    if not pool:
        return []
    per_person = _domain_scores(conn, query, sorted(pool))
    ranked = [Match(pid, blend(per, weights), domain_scores=per) for pid, per in per_person.items()]
    ranked.sort(key=lambda m: (-m.cosine, m.person_id))
    if reranker is not None:
        head = ranked[:50]
        texts = dict(rows(conn, "select person_id::text, profile_text from person_profiles where person_id = any(%s::uuid[])",
                          ([m.person_id for m in head],)))
        for m, s in zip(head, reranker.score(search_text(search.brief), [texts.get(m.person_id, "") for m in head])):
            m.rerank_score = s
        head.sort(key=lambda m: (-(m.rerank_score or 0.0), -m.cosine, m.person_id))
        ranked = head + ranked[50:]
    facts = fact_source or DbFactSource(conn)
    ranked = apply_rules(ranked[:50], facts, search.requirements) + ranked[50:]
    return ranked[:limit]


def _rationale(rank: int, m: Match, facts: FactSource) -> dict:
    cited = [{"fact": f.sentence(), "chunk_id": f.chunk_id} for f in facts.facts_for(m.person_id)][:6]
    return {"rank": rank, "cosine": round(m.cosine, 6), "domain_scores": {d: (None if s is None else round(s, 6))
            for d, s in m.domain_scores.items()}, "summary": describe(m.domain_scores), "flags": list(m.flags),
            "facts": cited}


_SEARCH_SIG = (
    "select md5(s.id::text || s.role_title || coalesce(s.notes, '') || c.name || coalesce(c.industry, '') || coalesce(c.city, '') "
    "|| (select count(*)::text || coalesce(max(updated_at)::text, '') from person_profiles) "
    "|| (select count(*)::text || coalesce(max(created_at)::text, '') from extractions)) "
    "from searches s join companies c on c.id = s.company_id where s.id = %s::uuid")


def rescore_open_searches(conn: Any, embedder: Callable[[], Any], *, top_k: int = DEFAULT_TOP_K,
                          reranker: Any | None = None, search_id: str | None = None) -> StageResult:
    """Re-score every open search whose inputs changed (the search, or any profile or extraction), and store the
    top ``top_k`` in ``scores`` (score = blended cosine x 100; ``rationale.rank`` is the final order after the hard
    rules). Rows for candidates that fell out of the shortlist are removed. An unchanged search is left alone."""
    result = StageResult("rescore")
    if not has_table(conn, "person_profiles"):
        result.skipped_reason = "pgvector is not installed (person_profiles does not exist)"
        return result
    searches = load_open_searches(conn, search_id)
    done = stored_signatures(conn, STAGE)
    pending = []
    for s in searches:
        sig = hashlib.sha256(rows(conn, _SEARCH_SIG, (s.search_id,))[0][0].encode()).hexdigest()
        if done.get(s.search_id, (None, ""))[0] != sig:
            pending.append((s, sig))
    result.details.update(open_searches=len(searches), pending=len(pending))
    if not pending:
        result.skipped_reason = "every open search is current"
        return result
    model = embedder()
    version = model_version(model)
    facts = DbFactSource(conn)
    stored = 0
    for s, sig in pending:
        matches = match_search(conn, model, s, limit=top_k, fact_source=facts, reranker=reranker)
        with conn.transaction():
            keep = []
            for rank, m in enumerate(matches, start=1):
                score = round(max(0.0, min(1.0, m.cosine)) * 100, 3)
                rationale = json.dumps(_rationale(rank, m, facts), sort_keys=True)
                conn.execute(
                    "insert into scores (person_id, search_id, score, model_version, rationale) "
                    "values (%s::uuid, %s::uuid, %s, %s, %s::jsonb) "
                    "on conflict (person_id, search_id, model_version) do update set score = excluded.score, "
                    "rationale = excluded.rationale, scored_at = now() "
                    "where scores.score is distinct from excluded.score or scores.rationale is distinct from excluded.rationale",
                    (m.person_id, s.search_id, score, version, rationale))
                keep.append(m.person_id)
            conn.execute("delete from scores where search_id = %s::uuid and model_version = %s "
                         "and not (person_id = any(%s::uuid[]))", (s.search_id, version, keep))
            save_signature(conn, STAGE, s.search_id, sig)
        stored += len(matches)
        result.processed += 1
    result.details["scores_written"] = stored
    return result

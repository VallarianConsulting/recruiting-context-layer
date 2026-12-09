"""Two-tower matcher: independent profile and search vectors, cosine score, cross-encoder re-rank of the top 50.

Two scoring modes over the same index. ``single`` (the original): one profile vector against one search
vector. ``domains``: four vectors per candidate and four per search (skills, experience, wants, evidence),
one cosine per domain, then a weighted blend (``domains.py``). The re-rank and the hard rules are the same
in both modes.

Every match explains itself with its top matching facts and chunks, each citing a chunk id; in domain mode
it also reports the per-domain scores.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field

from collections.abc import Mapping
from operator import mul

from ..search.embedder import Embedder, normalize
from .domains import DOMAINS, FACT_DOMAIN, blend, describe, effective_weights, search_domain_texts
from .profile import CandidateProfile, SearchBrief, search_text
from .rerank import Reranker
from .rules import FactSource, SearchRequirements, apply_rules

RERANK_TOP_N = 50
MODES = ("single", "domains")


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Dot product of two unit-length vectors (the index normalises everything it stores)."""
    return sum(map(mul, a, b))


@dataclass(frozen=True)
class Reason:
    kind: str            # "fact" or "chunk"
    text: str
    chunk_id: str        # citation
    score: float         # cosine to the search vector


@dataclass
class Match:
    person_id: str
    cosine: float
    rerank_score: float | None = None
    explanation: list[Reason] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)   # hard-rule flags, e.g. "won't relocate"
    domain_scores: dict[str, float | None] = field(default_factory=dict)   # domain mode: cosine per domain, None = no data
    domain_facts: dict[str, list[Reason]] = field(default_factory=dict)    # domain mode: the cited facts behind each domain

    def domain_summary(self) -> str:
        """"strong on skills 0.82, weak on pay and location fit 0.31" (empty in single mode)."""
        return describe(self.domain_scores) if self.domain_scores else ""


class TwoTowerMatcher:
    def __init__(self, embedder: Embedder, reranker: Reranker | None = None, rerank_top_n: int = RERANK_TOP_N,
                 mode: str = "single", weights: Mapping[str, float] | None = None):
        if mode not in MODES:
            raise ValueError(f"mode must be one of {MODES}")
        self.embedder = embedder
        self.reranker = reranker
        self.rerank_top_n = rerank_top_n
        self.mode = mode
        self.weights = dict(weights or {})     # matcher-wide multipliers; a search's own override wins
        self._profiles: dict[str, CandidateProfile] = {}
        self._vectors: dict[str, list[float]] = {}
        self._domain_vectors: dict[str, dict[str, list[float]]] = {}

    # ---- candidate tower
    def index(self, profiles: Sequence[CandidateProfile], batch_size: int = 64) -> None:
        for i in range(0, len(profiles), batch_size):
            batch = profiles[i:i + batch_size]
            for p, v in zip(batch, self.embedder.encode([p.text for p in batch])):
                self._profiles[p.person_id] = p
                self._vectors[p.person_id] = normalize(v)
        if self.mode == "domains":
            self.index_domains(profiles, batch_size)

    def index_domains(self, profiles: Sequence[CandidateProfile], batch_size: int = 64) -> None:
        """Embed every non-empty domain text of every profile (one vector per person per domain)."""
        items = [(p.person_id, d, t) for p in profiles for d in DOMAINS if (t := p.domains.get(d))]
        for pid in {p.person_id for p in profiles}:
            self._domain_vectors[pid] = {}
        for i in range(0, len(items), batch_size):
            batch = items[i:i + batch_size]
            for (pid, d, _), v in zip(batch, self.embedder.encode([t for _, _, t in batch])):
                self._domain_vectors[pid][d] = normalize(v)
        for p in profiles:
            self._profiles[p.person_id] = p

    def remove_person(self, person_id: str) -> None:
        self._profiles.pop(person_id, None)
        self._vectors.pop(person_id, None)
        self._domain_vectors.pop(person_id, None)

    # ---- search tower
    def search_vector(self, brief: SearchBrief) -> list[float]:
        return self.embedder.encode([search_text(brief)], is_query=True)[0]

    def search_domain_vectors(self, brief: SearchBrief, requirements: SearchRequirements | None = None) -> dict[str, list[float]]:
        """One query vector per domain the search has text for."""
        texts = search_domain_texts(brief, requirements, full_text=search_text(brief))
        names = list(texts)
        vecs = self.embedder.encode([texts[d] for d in names], is_query=True)
        return {d: normalize(v) for d, v in zip(names, vecs)}

    def weights_for(self, brief: SearchBrief, weights: Mapping[str, float] | None = None) -> dict[str, float]:
        """Effective domain weights: defaults, then the matcher's multipliers, then the brief's, then ``weights``."""
        mult: dict[str, float] = {}
        for src in (self.weights, dict(brief.domain_weights), weights or {}):
            for k, v in src.items():
                mult[k] = v   # a later source replaces an earlier one for the same name
        return effective_weights(mult)

    def cosine_ranking(self, brief: SearchBrief, sv: Sequence[float] | None = None,
                       requirements: SearchRequirements | None = None,
                       weights: Mapping[str, float] | None = None) -> list[Match]:
        if self.mode == "domains":
            return self._domain_ranking(brief, requirements, weights)
        sv = sv if sv is not None else self.search_vector(brief)
        scored = [Match(pid, cosine(sv, vec)) for pid, vec in self._vectors.items()]
        scored.sort(key=lambda m: (-m.cosine, m.person_id))
        return scored

    def _domain_ranking(self, brief: SearchBrief, requirements: SearchRequirements | None,
                        weights: Mapping[str, float] | None) -> list[Match]:
        if self._vectors and not self._domain_vectors:
            raise ValueError("domain mode needs domain vectors: build the matcher with mode='domains' or call index_domains()")
        qv = self.search_domain_vectors(brief, requirements)
        w = self.weights_for(brief, weights)
        scored = []
        for pid, vecs in self._domain_vectors.items():
            per = {d: (cosine(q, vecs[d]) if d in vecs else None) for d, q in qv.items()}
            scored.append(Match(pid, blend(per, w), domain_scores=per))
        scored.sort(key=lambda m: (-m.cosine, m.person_id))
        return scored

    def rank(self, brief: SearchBrief, sv: Sequence[float] | None = None,
             requirements: SearchRequirements | None = None, fact_source: FactSource | None = None,
             weights: Mapping[str, float] | None = None) -> list[Match]:
        """Every candidate, best first: cosine order (blended in domain mode), with the top ``rerank_top_n``
        re-ordered by the cross-encoder."""
        ranked = self.cosine_ranking(brief, sv, requirements, weights)
        if self.reranker is not None and ranked:
            head, tail = ranked[:self.rerank_top_n], ranked[self.rerank_top_n:]
            scores = self.reranker.score(search_text(brief), [self._profiles[m.person_id].text for m in head])
            for m, s in zip(head, scores):
                m.rerank_score = s
            head.sort(key=lambda m: (-(m.rerank_score or 0.0), -m.cosine, m.person_id))
            ranked = head + tail
        if requirements is not None and fact_source is not None:   # hard rules: flag, then sort flagged lower
            n = self.rerank_top_n
            ranked = apply_rules(ranked[:n], fact_source, requirements) + ranked[n:]
        return ranked

    def match(self, brief: SearchBrief, limit: int = 10, explain_top: int = 3,
              requirements: SearchRequirements | None = None, fact_source: FactSource | None = None,
              weights: Mapping[str, float] | None = None) -> list[Match]:
        """The shortlist: ``rank`` cut to ``limit``, each match carrying its explanation.

        ``weights`` are per-search multipliers on the default domain weights (``{"location": 2}``).
        """
        sv = self.search_vector(brief)
        out = self.rank(brief, sv, requirements, fact_source, weights)[:limit]
        for m in out:
            m.explanation = self.explain(m.person_id, sv, top=explain_top)
            if self.mode == "domains":
                m.domain_facts = self.domain_facts(m.person_id, sv)
        return out

    def domain_facts(self, person_id: str, search_vec: Sequence[float]) -> dict[str, list[Reason]]:
        """The facts behind each domain score, each citing its chunk id (the evidence domain cites its quotes)."""
        prof = self._profiles[person_id]
        out: dict[str, list[Reason]] = {d: [] for d in DOMAINS}
        for f in prof.facts:
            d = FACT_DOMAIN.get(f.field)
            if d:
                out[d].append(Reason("fact", f.sentence(), f.chunk_id, 0.0))
        cited = {f.chunk_id for f in prof.facts}
        out["evidence"] = [Reason("chunk", e.text[:300], e.chunk_id, 0.0) for e in prof.evidence if e.chunk_id in cited][:3]
        return {d: r for d, r in out.items() if r}

    def explain(self, person_id: str, search_vec: Sequence[float], top: int = 3) -> list[Reason]:
        """Top matching facts and evidence chunks for this person, best first, each with its chunk id."""
        prof = self._profiles[person_id]
        items = [("fact", f.sentence(), f.chunk_id) for f in prof.facts]
        items += [("chunk", e.text, e.chunk_id) for e in prof.evidence]
        if not items:
            return []
        vecs = self.embedder.encode([t for _, t, _ in items])
        reasons = [Reason(k, t, c, cosine(search_vec, v)) for (k, t, c), v in zip(items, vecs)]
        reasons.sort(key=lambda r: (-r.score, r.chunk_id, r.text))
        facts = [r for r in reasons if r.kind == "fact"][:top]
        chunks = [r for r in reasons if r.kind == "chunk"][:top]
        return sorted(facts + chunks, key=lambda r: -r.score)

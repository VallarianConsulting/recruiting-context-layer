"""A learned ranker on top of retrieval.

Retrieval orders candidates by cosine; the ranker re-orders them with a
logistic regression over features taken from what the system actually sees —
extracted facts, the ATS employer, the search brief and the requirements —
trained on a train split of searches and labelled with the fits truth.
Evaluation happens on held-out searches only: the model never sees a search
it is graded on.

Notice is not a feature in this PR: the generator puts notice_period only in
the held-out label documents, never in world text, and the review chose the
fixed world over a generator change (option b; listed NOT DONE in the PR).

sklearn is a lazy import: the repo runs without it, and the ranker is an
optional layer over the deterministic retrievers, not a dependency of them.
"""
from __future__ import annotations

import random
import re

from .world import World

FEATURES = ("cosine", "tier_match", "industry_match",
            "currently_at_client", "comp_in_range", "location_ok")

_NUM = re.compile(r"\d[\d,]*")


def split_searches(search_ids, *, seed: int = 20261208, train_fraction: float = 0.8):
    """Deterministic train/held-out split of search ids. A fresh Random(seed)
    per call, so the split is a pure function of (ids, seed, fraction): the
    bench and any re-run reproduce it exactly."""
    shuffled = list(search_ids)
    random.Random(seed).shuffle(shuffled)
    n_train = int(len(shuffled) * train_fraction)
    return shuffled[:n_train], shuffled[n_train:]


def _comp_bounds(value: str):
    """(lo, hi) in whole currency units from a '$150-230k base' style value,
    or None when no figure is present. Scaling mirrors parse_comp_floor:
    figures under 1000 are thousands."""
    nums = [int(n.replace(",", "")) for n in _NUM.findall(value)]
    if not nums:
        return None
    scaled = [n * 1000 if n < 1000 else n for n in nums]
    return scaled[0], scaled[1] if len(scaled) > 1 else scaled[0]


def feature_row(world: World, sid: str, pid: str, cosine: float) -> tuple[float, ...]:
    """The feature vector for (search, candidate), from the world's
    extracted-fact view — the same material the hard rules and the candidate
    profiles consume, never the canonical block or the right-fit labels.
    Every feature is 0/1 except cosine."""
    brief = world.briefs[sid]
    req = world.requirements.get(sid)
    by: dict[str, list[str]] = {}
    for f in world.facts.get(pid, []):
        by.setdefault(f.field, []).append(f.value)

    seniority = {v.lower() for v in by.get("seniority", [])}
    tier_match = float(bool(brief.seniority) and brief.seniority.lower() in seniority)

    ats = world.employer.get(pid, "")
    company = ats or (by["employer"][0] if by.get("employer") else "")
    at_client = float(bool(brief.company) and company == brief.company)
    industry_match = float(bool(company)
                           and world.industry_by_company.get(company) == brief.industry)

    if req is not None and req.location:
        locs = [v.lower() for v in by.get("location", [])]
        relocs = [v.lower() for v in by.get("relocation", [])]
        location_ok = float(any(req.location.lower() in v for v in locs)
                            or "open to relocating" in relocs)
    else:
        location_ok = 1.0

    comp_in_range = 0.0
    if (req is not None and req.salary_min is not None and req.salary_max is not None
            and by.get("compensation")):
        bounds = _comp_bounds(by["compensation"][0])
        if bounds:
            comp_in_range = float(bounds[1] >= req.salary_min and bounds[0] <= req.salary_max)

    return (float(cosine), tier_match, industry_match, at_client, comp_in_range, location_ok)


class LearnedRanker:
    """Logistic regression over FEATURES, trained on the (search, candidate)
    pairs of a search split and labelled by the fits truth. ``cosines`` maps
    search id -> {person id: cosine score} for the training searches; without
    it the cosine feature trains at 0 (mechanics-only use — the bench always
    passes the real scores). ``class_weight='balanced'`` because a tight fit
    truth is a fraction of a percent of the pool."""

    def __init__(self, seed: int = 20261208):
        self.seed = seed
        self.train_ids: list[str] = []
        self._model = None

    def fit(self, world: World, train_ids, cosines=None) -> "LearnedRanker":
        from sklearn.linear_model import LogisticRegression

        X, y = [], []
        cosines = cosines or {}
        for sid in train_ids:
            truth = world.right_fits.get(sid, set())
            sid_cos = cosines.get(sid, {})
            for person in world.dataset.people:
                pid = person.person_id
                X.append(feature_row(world, sid, pid, sid_cos.get(pid, 0.0)))
                y.append(1 if pid in truth else 0)
        self._model = LogisticRegression(max_iter=2000, class_weight="balanced")
        self._model.fit(X, y)
        self.train_ids = list(train_ids)
        return self

    def rank(self, world: World, sid: str, candidate_ids, cosine_scores) -> list[str]:
        """Candidate ids best first by learned probability; ties break by
        cosine, then id — a total order, so the ranking is reproducible."""
        if self._model is None:
            raise RuntimeError("LearnedRanker.fit() must run before rank()")
        rows = [feature_row(world, sid, pid, cosine_scores.get(pid, 0.0))
                for pid in candidate_ids]
        probs = self._model.predict_proba(rows)[:, 1]
        order = sorted(range(len(candidate_ids)),
                       key=lambda i: (-float(probs[i]),
                                      -cosine_scores.get(candidate_ids[i], 0.0),
                                      candidate_ids[i]))
        return [candidate_ids[i] for i in order]
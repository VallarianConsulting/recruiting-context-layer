"""Metric math. Pure functions; every reported number comes from these."""
from __future__ import annotations

import math
from collections.abc import Collection, Mapping, Sequence


def recall_at_k(ranked: Sequence[str], truth: Collection[str], k: int) -> float | None:
    """|top-k ∩ truth| / |truth|; None when truth is empty (recall undefined)."""
    if k < 1:
        raise ValueError("k must be >= 1")
    if not truth:
        return None
    return len(set(ranked[:k]) & set(truth)) / len(truth)


def percentile(values: Sequence[float], p: float) -> float | None:
    """Nearest-rank percentile (p in 0..100); None for no values."""
    if not values:
        return None
    s = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(s)))
    return s[rank - 1]


def median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    s = sorted(values)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def _norm(f: str) -> str:
    return " ".join(f.lower().split())


def brief_accuracy(briefs: Mapping[str, Sequence[str]], facts_by_person: Mapping[str, Collection[str]]
                   ) -> dict[str, float | int | None]:
    """Grade briefs against ground-truth facts (exact match after whitespace/case normalisation).

    fact_recall: true facts present in the person's own brief / true facts of the briefed people
    (None if no briefed person has any true fact).
    foreign_facts: stated facts that belong to a DIFFERENT person's truth and not to this one's.
    Must be 0 for a pass.
    """
    truth = {pid: {_norm(f) for f in fs} for pid, fs in facts_by_person.items()}
    present = total = foreign = 0
    for pid, stated in briefs.items():
        mine = truth.get(pid, set())
        said = {_norm(f) for f in stated}
        total += len(mine)
        present += len(mine & said)
        others = set().union(*(fs for o, fs in truth.items() if o != pid)) if len(truth) > 1 else set()
        foreign += len((said & others) - mine)
    return {"fact_recall": (present / total) if total else None, "facts_present": present,
            "facts_expected": total, "foreign_facts": foreign, "people_briefed": len(briefs)}

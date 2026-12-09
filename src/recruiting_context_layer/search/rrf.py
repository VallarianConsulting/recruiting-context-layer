"""Reciprocal rank fusion: score(d) = sum over rankings of 1 / (k + rank(d)), rank starting at 1."""
from __future__ import annotations

from collections.abc import Hashable, Iterable, Sequence

DEFAULT_K = 60


def rrf_fuse(rankings: Iterable[Sequence[Hashable]], k: int = DEFAULT_K) -> list[tuple[Hashable, float]]:
    """Fuse ranked id lists (best first). Returns (id, score) best first; ties break by first appearance.

    An id missing from a ranking simply contributes nothing for it. Duplicate ids within one ranking
    count once, at their best rank.
    """
    if k < 0:
        raise ValueError("k must be >= 0")
    scores: dict[Hashable, float] = {}
    order: dict[Hashable, int] = {}
    for ranking in rankings:
        seen: set[Hashable] = set()
        pos = 0
        for item in ranking:
            if item in seen:
                continue
            seen.add(item)
            pos += 1
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + pos)
            order.setdefault(item, len(order))
    return sorted(scores.items(), key=lambda kv: (-kv[1], order[kv[0]]))

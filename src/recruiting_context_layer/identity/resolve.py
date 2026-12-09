"""The resolution pipeline and its grading.

resolve_records: deterministic rules first (exact email/phone/LinkedIn auto-
merge), then the scorer for the rest. Scores band into three outcomes, per
the spec: high merges, middle goes to the review queue, low stays separate.

grade_resolution: pair-level precision / recall / F1 against ground-truth
clusters, plus the review-queue size — the numbers the M3 eval report is
built from.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .records import IdentityRecord
from .rules import deterministic_pass, name_variant_pass

HIGH_DEFAULT = 0.90
REVIEW_LOW_DEFAULT = 0.50


@dataclass
class Resolution:
    records: list[IdentityRecord]
    cluster_map: dict[tuple[str, str], int]
    review_pairs: list[tuple[frozenset, float]]
    high: float = HIGH_DEFAULT
    review_low: float = REVIEW_LOW_DEFAULT
    deterministic_merge_groups: list[frozenset] = field(default_factory=list)
    scored_pairs: int = 0

    @classmethod
    def _for_test(cls, records, cluster_map, review_pairs, high, review_low):
        return cls(
            records=list(records),
            cluster_map=dict(cluster_map),
            review_pairs=list(review_pairs),
            high=high,
            review_low=review_low,
        )

    def cluster_of(self, source: str, record_id: str) -> int:
        return self.cluster_map[(source, record_id)]

    def clusters(self) -> dict[int, list[IdentityRecord]]:
        out: dict[int, list[IdentityRecord]] = {}
        for r in self.records:
            out.setdefault(self.cluster_map[r.key], []).append(r)
        return out


def resolve_records(
    records: list[IdentityRecord],
    *,
    high: float = HIGH_DEFAULT,
    review_low: float = REVIEW_LOW_DEFAULT,
    scorer=None,
) -> Resolution:
    """Resolve a list of identity records into clusters.

    `scorer(records, uf)` returns [(key_a, key_b, score), ...]; the default is
    the Splink pipeline. Pass `scorer=None` for deterministic-only resolution
    (unit tests, or a pipeline stage that runs before probabilistic matching).
    """
    uf, merge_groups = deterministic_pass(records)
    # Name-only records (transcript speakers from exports without a participant
    # list) carry no identifier for the rules above to match on; link them to
    # identified clusters by canonical name before any scoring happens.
    merge_groups.extend(name_variant_pass(records, uf))
    review_pairs: list[tuple[frozenset, float]] = []
    scored = 0

    if scorer is not None:
        for ka, kb, score in scorer(records, uf):
            if uf.same(ka, kb):
                continue  # already merged deterministically
            scored += 1
            if score >= high:
                uf.union(ka, kb)
            elif score >= review_low:
                review_pairs.append((frozenset((ka, kb)), score))

    # stable cluster ids: sort member keys, index the groups
    groups = uf.groups()
    ordered = sorted(groups.values(), key=lambda members: min(members))
    cluster_map: dict[tuple[str, str], int] = {}
    for cid, members in enumerate(ordered):
        for key in members:
            cluster_map[key] = cid

    return Resolution(
        records=list(records),
        cluster_map=cluster_map,
        review_pairs=sorted(review_pairs, key=lambda p: (-p[1], p[0])),
        high=high,
        review_low=review_low,
        deterministic_merge_groups=merge_groups,
        scored_pairs=scored,
    )


@dataclass
class Grade:
    precision: float
    recall: float
    f1: float
    true_pairs: int
    predicted_pairs: int
    correct_pairs: int
    review_queue_size: int


def grade_resolution(
    records: list[IdentityRecord],
    resolution: Resolution,
    truth: dict[tuple[str, str], str],
) -> Grade:
    """Pair-level grading against ground truth ({record key: person_id}).

    True pairs are record pairs the ground truth says belong to one person;
    predicted pairs are record pairs the resolution put in one cluster.
    Records with no truth entry are ignored on both sides.

    Every count here is combinatorial (sum of C(n, 2) over record groups),
    never enumerated: record populations skew hard — a few heavy
    correspondents carry thousands of records each, putting true pair counts
    in the tens of millions — so enumerating pairs would not fit in memory.
    """
    known = [r for r in records if r.key in truth]

    # Everything below is combinatorial: record populations skew hard (a few
    # heavy correspondents carry thousands of records each), so true/predicted
    # pair counts run into the tens of millions and must never be enumerated.
    by_person: dict[str, list] = {}
    for r in known:
        by_person.setdefault(truth[r.key], []).append(r.key)
    true_pairs = sum(
        len(keys) * (len(keys) - 1) // 2 for keys in by_person.values()
    )

    # correct pairs: per person, bucket their records by predicted cluster;
    # co-clustered pairs are exactly the within-bucket combinations
    cluster_map = resolution.cluster_map
    correct = 0
    for keys in by_person.values():
        buckets: dict[int, int] = {}
        for k in keys:
            cid = cluster_map[k]
            buckets[cid] = buckets.get(cid, 0) + 1
        correct += sum(n * (n - 1) // 2 for n in buckets.values())

    pred_sizes: dict[int, int] = {}
    for r in known:
        cid = resolution.cluster_map[r.key]
        pred_sizes[cid] = pred_sizes.get(cid, 0) + 1
    predicted_pairs = sum(n * (n - 1) // 2 for n in pred_sizes.values())

    precision = correct / predicted_pairs if predicted_pairs else 0.0
    recall = correct / true_pairs if true_pairs else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    return Grade(
        precision=precision,
        recall=recall,
        f1=f1,
        true_pairs=true_pairs,
        predicted_pairs=predicted_pairs,
        correct_pairs=correct,
        review_queue_size=len(resolution.review_pairs),
    )
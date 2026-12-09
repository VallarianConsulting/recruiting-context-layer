"""Plug the matcher into the benchmark harness as ``after`` and report the top-10 numbers.

    python -m recruiting_context_layer.matching.bench --world DIR --ground-truth DIR --out DIR

Runs the keyword ``before`` and the two-tower ``after`` on the same searches through
``bench.runner.run_benchmark``, and adds the share of the top 10 that are ground-truth right fits
(precision@10) plus two ablations (cosine only, and the cross-encoder only on top of stub vectors is
not run). Every number is computed here from the world and the ground truth; none is typed.
"""
from __future__ import annotations

import argparse
import json
import random
import shlex
import sys
import time
from pathlib import Path

from ..bench.interfaces import RetrievalResult, SearchSpec
from ..bench.keyword import KeywordRetriever
from ..bench.metrics import median, percentile, recall_at_k
from ..bench.runner import run_benchmark, write_report
from ..search.embedder import Embedder, SentenceTransformerEmbedder, StubEmbedder
from .facts import extract_facts
from .matcher import TwoTowerMatcher
from .rules import StaticFactSource
from .profile import CandidateProfile, build_profile
from .rerank import CrossEncoderReranker, Reranker, StubReranker
from .world import World, WorldGroundTruth, load_world


def build_profiles(world: World) -> list[CandidateProfile]:
    out = []
    for p in world.dataset.people:
        pid = p.person_id
        facts, history = [], []
        for chunk_id, text in world.chunks[pid]:
            hint = world.employer.get(pid) if chunk_id.startswith("lever:") else None
            facts += extract_facts(chunk_id, text, world.industry_by_company, employer_hint=hint)
        for f in facts:
            if f.field == "title":
                employer = next((x.value for x in facts if x.field == "employer" and x.chunk_id == f.chunk_id), "")
                history.append(f"{f.value}" + (f" at {employer}" if employer else ""))
                break
        names = set(world.names[pid]) | world.staff_names
        out.append(build_profile(pid, names, history, facts, world.chunks[pid]))
    return out


class MatchingRetriever:
    """The ``after`` retriever: ranked person ids from the two-tower matcher."""

    def __init__(self, matcher: TwoTowerMatcher, world: World, name: str = "after"):
        self.name = name
        self._matcher, self._world = matcher, world
        self.ranked: dict[str, list[str]] = {}

    def search(self, spec: SearchSpec) -> RetrievalResult:
        # hard rules run on the generated world: the search's location and
        # salary ceiling compare against the candidate's extracted facts
        ranked = [m.person_id for m in self._matcher.rank(
            self._world.briefs[spec.search_id],
            requirements=self._world.requirements.get(spec.search_id),
            fact_source=StaticFactSource(self._world.facts),
        )]
        self.ranked[spec.search_id] = ranked
        return RetrievalResult(ranked_ids=ranked)


class Recording:
    """Wrap a retriever and remember its ranked lists, for metrics the harness does not compute."""

    def __init__(self, inner):
        self.name, self._inner, self.ranked = inner.name, inner, {}

    def search(self, spec: SearchSpec) -> RetrievalResult:
        res = self._inner.search(spec)
        self.ranked[spec.search_id] = res.ranked_ids
        return res


def precision_at_k(ranked: list[str], truth: set[str], k: int) -> float:
    """Share of the top k that are right fits."""
    return len(set(ranked[:k]) & truth) / k


def summarise(ranked_by_search: dict[str, list[str]], gt: WorldGroundTruth, times: list[float] | None = None) -> dict:
    out: dict = {}
    for k in (10, 25):
        prec = [precision_at_k(r, gt.right_fit_ids(s), k) for s, r in ranked_by_search.items() if gt.right_fit_ids(s)]
        rec = [recall_at_k(r, gt.right_fit_ids(s), k) for s, r in ranked_by_search.items() if gt.right_fit_ids(s)]
        out[f"precision@{k}"] = sum(prec) / len(prec) if prec else None
        out[f"recall@{k}"] = sum(rec) / len(rec) if rec else None
    return out


TABLE_SPLIT_SEED = 20261208


def _comparison_table(world, gt, matcher, before, dense, after):
    """Random / keyword / cosine / cosine+rerank / learned ranker, each scored
    on the same held-out searches (precision@10, recall@50). The ranker trains
    on the train split with the real cosine scores and re-orders the full
    candidate set by learned probability; its input is the raw cosine order —
    no hard-rule flags, because the features carry that information itself."""
    from .ranker import LearnedRanker, split_searches

    pids = [p.person_id for p in world.dataset.people]
    all_ids = [s.search_id for s in world.dataset.searches]
    train_ids, held_ids = split_searches(all_ids, seed=TABLE_SPLIT_SEED)
    held = set(held_ids)

    raw = {s.search_id: {m.person_id: m.cosine
                         for m in matcher.cosine_ranking(world.briefs[s.search_id])}
           for s in world.dataset.searches}
    ranker = LearnedRanker(seed=TABLE_SPLIT_SEED).fit(world, train_ids,
                                                      {sid: raw[sid] for sid in train_ids})
    rankings = {
        "random": {sid: random.Random(f"{TABLE_SPLIT_SEED}:{sid}").sample(pids, len(pids))
                   for sid in held_ids},
        "keyword": {sid: r for sid, r in before.ranked.items() if sid in held},
        "cosine": {sid: r for sid, r in dense.ranked.items() if sid in held},
        "cosine_rerank": {sid: r for sid, r in after.ranked.items() if sid in held},
        "ranker": {sid: ranker.rank(world, sid, pids, raw[sid]) for sid in held_ids},
    }
    table = {}
    for method, ranked_by_search in rankings.items():
        prec, rec = [], []
        for sid in held_ids:
            truth = gt.right_fit_ids(sid)
            r = ranked_by_search.get(sid)
            if not truth or r is None:
                continue
            prec.append(precision_at_k(r, truth, 10))
            rec.append(recall_at_k(r, truth, 50))
        table[method] = {
            "precision@10": round(sum(prec) / len(prec), 4) if prec else None,
            "recall@50": round(sum(rec) / len(rec), 4) if rec else None,
        }
    meta = {"split_seed": TABLE_SPLIT_SEED, "train_searches": len(train_ids),
            "held_out_searches": len(held_ids), "evaluated_on": "held_out",
            "ranker_model": "logistic_regression",
            "ranker_input": "raw cosine retrieval, no hard-rule flags (the features carry the rule information)"}
    return table, meta


def run(world_dir: str, gt_dir: str, out_dir: str, stub: bool = False, command: str = "") -> dict:
    world = load_world(world_dir, gt_dir, dataset_id="seed-20261208" if not stub else "stub-run")
    gt = WorldGroundTruth(world)
    embedder: Embedder = StubEmbedder() if stub else SentenceTransformerEmbedder(batch_size=16)
    reranker: Reranker = StubReranker() if stub else CrossEncoderReranker(batch_size=16)
    t0 = time.perf_counter()
    profiles = build_profiles(world)
    matcher = TwoTowerMatcher(embedder, reranker)
    matcher.index(profiles, batch_size=16)
    index_s = time.perf_counter() - t0
    dense = MatchingRetriever(TwoTowerMatcher(embedder, None), world, name="after-cosine-only")
    dense._matcher._profiles, dense._matcher._vectors = matcher._profiles, matcher._vectors
    after = MatchingRetriever(matcher, world)
    before = Recording(KeywordRetriever(world.dataset))

    report = run_benchmark(world.dataset, gt, before, after, command=command, ks=[10, 25])
    for spec in world.dataset.searches:                       # the ablation: cosine only, no cross-encoder
        dense.search(spec)
    extra = {
        "before": summarise(before.ranked, gt),
        "after": summarise(after.ranked, gt),
        "after_cosine_only": summarise(dense.ranked, gt),
        "searches_scored": sum(1 for s in world.dataset.searches if gt.right_fit_ids(s.search_id)),
        "right_fits_per_search": {"median": median([len(world.right_fits[s.search_id]) for s in world.dataset.searches]),
                                  "min": min(len(v) for v in world.right_fits.values()),
                                  "max": max(len(v) for v in world.right_fits.values())},
        "embedder": embedder.name, "reranker": reranker.name, "profile_index_seconds": round(index_s, 1),
    }
    # The five-method comparison table, measured on the held-out split only
    # the ranker trains on the train split's searches
    # and is graded only on searches it never saw; every other method is
    # measured on those same held-out searches so the table is one comparison.
    table, table_meta = _comparison_table(world, gt, matcher, before, dense, after)
    extra["table"] = table
    extra["table_meta"] = table_meta
    report["matching"] = extra
    # a worked example: the top 3 for the first search, with the explanation each carries
    spec = world.dataset.searches[0]
    example = []
    for m in matcher.match(world.briefs[spec.search_id], limit=3):
        example.append({"person_id": m.person_id, "cosine": round(m.cosine, 4),
                        "rerank_score": None if m.rerank_score is None else round(m.rerank_score, 4),
                        "right_fit": m.person_id in gt.right_fit_ids(spec.search_id),
                        "explanation": [{"kind": r.kind, "text": r.text[:160], "chunk_id": r.chunk_id,
                                         "score": round(r.score, 4)} for r in m.explanation]})
    report["matching"]["example"] = {"search_id": spec.search_id, "query": spec.query, "top": example}
    jp, mp = write_report(report, out_dir, title="Search and matching benchmark",
                          note="before = keyword search over ATS and mailbox text; after = two-tower matching with "
                               "cross-encoder re-rank of the top 50.")
    md = Path(mp).read_text(encoding="utf-8")
    md += render_extra(extra)
    Path(mp).write_text(md, encoding="utf-8")
    Path(jp).write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return report


def render_extra(x: dict) -> str:
    def pct(v):
        return "not measured yet" if v is None else f"{v:.1%}"
    rf = x["right_fits_per_search"]
    lines = ["", "## Top-10 shortlist quality", "",
             f"Each search has {rf['min']} to {rf['max']} ground-truth right fits (median {rf['median']}), so recall@10 "
             "cannot exceed 10 divided by that count. The share of the top 10 that are right fits (precision@10) is the "
             "comparable number.", "",
             "| Metric | before (keyword) | after, cosine only | after (cosine + cross-encoder) |", "|---|---|---|---|"]
    for k in ("precision@10", "recall@10", "precision@25", "recall@25"):
        lines.append(f"| {k} | {pct(x['before'][k])} | {pct(x['after_cosine_only'][k])} | {pct(x['after'][k])} |")
    lines += ["", f"Embedder `{x['embedder']}`, re-ranker `{x['reranker']}`; {x['searches_scored']} searches scored; "
              f"profile indexing took {x['profile_index_seconds']} s."]
    meta = x["table_meta"]
    lines += ["", "## Five-method comparison (held-out searches only)", "",
              f"The ranker trains on {meta['train_searches']} searches and is graded on the "
              f"{meta['held_out_searches']} it never saw (split seed {meta['split_seed']}); every other method "
              "is measured on those same held-out searches. The ranker re-orders raw cosine retrieval "
              "(no hard-rule flags — the features carry that information).", "",
              "| Method | precision@10 | recall@50 |", "|---|---|---|"]
    for method in ("random", "keyword", "cosine", "cosine_rerank", "ranker"):
        m = x["table"][method]
        lines.append(f"| {method} | {pct(m['precision@10'])} | {pct(m['recall@50'])} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--world", required=True)
    ap.add_argument("--ground-truth", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--stub", action="store_true", help="use the deterministic stub models (no model download)")
    a = ap.parse_args(argv)
    command = "python -m recruiting_context_layer.matching.bench " + shlex.join(sys.argv[1:] if argv is None else argv)
    run(a.world, a.ground_truth, a.out, stub=a.stub, command=command)
    print(Path(a.out) / "bench-report.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

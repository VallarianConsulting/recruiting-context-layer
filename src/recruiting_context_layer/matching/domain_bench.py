"""A/B: the single profile vector against four per-domain vectors, each with and without the re-rank.

    python -m recruiting_context_layer.matching.domain_bench --world DIR --ground-truth DIR \\
        --out docs/bench-reports/domain-vectors --docs docs/matching.md

Same generated world, same searches, same embedder and cross-encoder; only the scoring differs. Reports
precision@10, precision@25, recall@10 and the time per search for each of four arms, writes
``bench-report.json`` and ``bench-report.md`` to ``--out`` and injects the table between the
``domain-results`` markers of ``--docs``. Every number is computed here; none is typed.
"""
from __future__ import annotations

import argparse
import json
import shlex
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from ..bench.metrics import median, percentile, recall_at_k
from ..bench.runner import git_info
from ..search.embedder import Embedder, SentenceTransformerEmbedder, StubEmbedder
from .bench import build_profiles, precision_at_k
from .domains import DEFAULT_WEIGHTS, DOMAINS
from .rules import StaticFactSource
from .matcher import TwoTowerMatcher
from .rerank import CrossEncoderReranker, Reranker, StubReranker
from .world import WorldGroundTruth, load_world

ARMS = (("single_cosine", "single", False, "single vector, cosine only"),
        ("single_rerank", "single", True, "single vector + re-rank"),
        ("domains_cosine", "domains", False, "four domains, cosine only"),
        ("domains_rerank", "domains", True, "four domains + re-rank"))
MARK_START, MARK_END = "<!-- domain-results:start -->", "<!-- domain-results:end -->"


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def run_arm(matcher: TwoTowerMatcher, world, gt: WorldGroundTruth, mode: str, rerank: bool, reranker: Reranker) -> dict:
    matcher.mode = mode
    matcher.reranker = reranker if rerank else None
    searches = [s for s in world.dataset.searches if gt.right_fit_ids(s.search_id)]
    # The arms run through the hard rules too, like the main bench: every
    # rank call carries the search's requirements and the world's extracted
    # facts. Before this the domain arms scored
    # with no requirements and no fact source, so the rules never fired here.
    matcher.rank(world.briefs[searches[0].search_id],
                 requirements=world.requirements.get(searches[0].search_id),
                 fact_source=StaticFactSource(world.facts))  # warm-up (model load, caches), not timed
    ranked, times = {}, []
    for s in searches:
        t0 = time.perf_counter()
        ranked[s.search_id] = [m.person_id for m in matcher.rank(
            world.briefs[s.search_id],
            requirements=world.requirements.get(s.search_id),
            fact_source=StaticFactSource(world.facts))]
        times.append(time.perf_counter() - t0)
    out = {"searches_scored": len(searches), "time_median_s": median(times), "time_p90_s": percentile(times, 90)}
    for k in (10, 25):
        out[f"precision@{k}"] = _mean([precision_at_k(r, gt.right_fit_ids(s), k) for s, r in ranked.items()])
        out[f"recall@{k}"] = _mean([recall_at_k(r, gt.right_fit_ids(s), k) for s, r in ranked.items()])
    out["_per_search_p10"] = {s: precision_at_k(r, gt.right_fit_ids(s), 10) for s, r in ranked.items()}
    return out


def paired(a: dict, b: dict) -> dict:
    """Search-by-search comparison of precision@10, b against a."""
    wins = ties = losses = 0
    for s, pa in a.items():
        pb = b[s]
        if abs(pb - pa) < 1e-12:
            ties += 1
        elif pb > pa:
            wins += 1
        else:
            losses += 1
    return {"better": wins, "equal": ties, "worse": losses}


def run(world_dir: str, gt_dir: str, out_dir: str, docs: str | None = None, stub: bool = False, command: str = "") -> dict:
    world = load_world(world_dir, gt_dir, dataset_id="seed-20261208" if not stub else "stub-run")
    gt = WorldGroundTruth(world)
    embedder: Embedder = StubEmbedder() if stub else SentenceTransformerEmbedder(batch_size=16)
    reranker: Reranker = StubReranker() if stub else CrossEncoderReranker(batch_size=16)
    t0 = time.perf_counter()
    profiles = build_profiles(world)
    profile_s = time.perf_counter() - t0
    t0 = time.perf_counter()
    matcher = TwoTowerMatcher(embedder, None, mode="single")
    matcher.index(profiles, batch_size=16)
    single_index_s = time.perf_counter() - t0
    t0 = time.perf_counter()
    matcher.index_domains(profiles, batch_size=16)
    domain_index_s = time.perf_counter() - t0

    arms = {}
    for key, mode, rr, label in ARMS:
        arms[key] = {"label": label, **run_arm(matcher, world, gt, mode, rr, reranker)}
    per = {k: v.pop("_per_search_p10") for k, v in arms.items()}
    present = {d: sum(1 for p in profiles if p.domains.get(d)) for d in DOMAINS}
    report = {
        "title": "Per-domain vectors against the single vector",
        "provenance": {"command": command, **git_info(), "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       "dataset": {"id": world.dataset.dataset_id, "people": len(world.dataset.people),
                                   "searches": len(world.dataset.searches)}},
        "embedder": embedder.name, "reranker": reranker.name, "default_weights": DEFAULT_WEIGHTS,
        "arms": arms,
        "paired_precision@10": {"domains_cosine_vs_single_cosine": paired(per["single_cosine"], per["domains_cosine"]),
                                "domains_rerank_vs_single_rerank": paired(per["single_rerank"], per["domains_rerank"])},
        "candidates_with_domain_text": present,
        "index_seconds": {"profile_text": round(profile_s, 1), "single_vectors": round(single_index_s, 1),
                          "domain_vectors": round(domain_index_s, 1)},
    }
    report["verdict"] = verdict(arms)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "bench-report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    md = render_markdown(report)
    (out / "bench-report.md").write_text(md, encoding="utf-8")
    if docs:
        inject(Path(docs), render_table_section(report))
    return report


def verdict(arms: dict) -> dict:
    """The recommendation, computed: four-domain wins only if it has the higher precision@10 in both re-rank settings."""
    cos = arms["domains_cosine"]["precision@10"] - arms["single_cosine"]["precision@10"]
    rr = arms["domains_rerank"]["precision@10"] - arms["single_rerank"]["precision@10"]
    return {"precision@10_delta_cosine_only": cos, "precision@10_delta_with_rerank": rr,
            "four_domain_wins": cos > 0 and rr > 0, "default": "domains" if cos > 0 and rr > 0 else "single"}


def _pct(v):
    return "n/a" if v is None else f"{v:.1%}"


def _t(v):
    return "n/a" if v is None else (f"{v * 1000:.0f} ms" if v < 1 else f"{v:.2f} s")


def table(report: dict) -> str:
    a = report["arms"]
    keys = [k for k, *_ in ARMS]
    lines = ["| Metric | " + " | ".join(a[k]["label"] for k in keys) + " |", "|---|" + "---|" * len(keys)]
    for m in ("precision@10", "precision@25", "recall@10"):
        lines.append(f"| {m} | " + " | ".join(_pct(a[k][m]) for k in keys) + " |")
    lines.append("| time per search (median, p90) | " + " | ".join(f"{_t(a[k]['time_median_s'])}, {_t(a[k]['time_p90_s'])}" for k in keys) + " |")
    return "\n".join(lines)


def render_markdown(report: dict) -> str:
    p, v = report["provenance"], report["verdict"]
    d = p["dataset"]
    pr = report["paired_precision@10"]
    lines = [f"# {report['title']}", "",
             f"- Command: `{p['command']}`", f"- Git sha: `{p['git_sha']}`" + (" (dirty tree)" if p["git_dirty"] else ""),
             f"- Dataset: `{d['id']}` ({d['people']} people, {d['searches']} searches)", f"- Timestamp: {p['timestamp']}",
             f"- Embedder `{report['embedder']}`, re-ranker `{report['reranker']}`",
             "- Default domain weights: " + ", ".join(f"{k} {w:.2f}" for k, w in report["default_weights"].items()), "",
             table(report), "",
             "Paired by search, precision@10 of four domains against the single vector:", "",
             "| Setting | searches better | equal | worse |", "|---|---|---|---|"]
    for key, label in (("domains_cosine_vs_single_cosine", "cosine only"), ("domains_rerank_vs_single_rerank", "with re-rank")):
        c = pr[key]
        lines.append(f"| {label} | {c['better']} | {c['equal']} | {c['worse']} |")
    lines += ["", f"Precision@10 change from the single vector to four domains: {v['precision@10_delta_cosine_only']:+.1%} points "
              f"cosine only, {v['precision@10_delta_with_rerank']:+.1%} points with the re-rank. "
              f"Default stays `{v['default']}`" + (" (four domains win on precision@10 in both settings)." if v["four_domain_wins"]
                                                  else " (four domains did not win on precision@10 in both settings)."),
             "", "Candidates with text in each domain: " + ", ".join(f"{k} {n}" for k, n in report["candidates_with_domain_text"].items())
             + f" of {d['people']}.",
             f"Indexing (seconds): " + ", ".join(f"{k.replace('_', ' ')} {s}" for k, s in report["index_seconds"].items()) + "."]
    return "\n".join(lines) + "\n"


def render_table_section(report: dict) -> str:
    p, v = report["provenance"], report["verdict"]
    d = p["dataset"]
    return "\n".join([MARK_START, "### A/B result: single vector against four domains", "",
                      f"Generated by the command above from `docs/bench-reports/domain-vectors/bench-report.json` (git sha "
                      f"`{p['git_sha'][:12]}`, {d['people']} candidates, {d['searches']} searches, embedder `{report['embedder']}`, "
                      f"re-ranker `{report['reranker']}`).", "", table(report), "",
                      f"Default: `{v['default']}`. Full report: `docs/bench-reports/domain-vectors/bench-report.md`.", MARK_END, ""])


def inject(path: Path, section: str) -> None:
    text = path.read_text(encoding="utf-8")
    if MARK_START in text and MARK_END in text:
        head, rest = text.split(MARK_START, 1)
        _, tail = rest.split(MARK_END, 1)
        text = head + section + tail.lstrip("\n")
    else:
        text = text.rstrip("\n") + "\n\n" + section
    path.write_text(text, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--world", required=True)
    ap.add_argument("--ground-truth", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--docs", help="markdown file whose domain-results block receives the table")
    ap.add_argument("--stub", action="store_true", help="use the deterministic stub models (no model download)")
    a = ap.parse_args(argv)
    command = "python -m recruiting_context_layer.matching.domain_bench " + shlex.join(sys.argv[1:] if argv is None else argv)
    run(a.world, a.ground_truth, a.out, docs=a.docs, stub=a.stub, command=command)
    print(Path(a.out) / "bench-report.md")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

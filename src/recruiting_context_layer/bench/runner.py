"""Runner: executes retrievers over the searches, computes metrics, writes the report."""
from __future__ import annotations

import json
import subprocess
import time
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path

from .interfaces import Dataset, GroundTruth, RetrievalResult, Retriever, SearchSpec
from .metrics import brief_accuracy, median, percentile, recall_at_k

NOT_MEASURED = "not measured yet"
DEFAULT_KS = (10, 25)


class AfterNotBuilt:
    """Placeholder for the `after` slot; M5 replaces it with the system."""
    name = "after"

    def search(self, spec: SearchSpec) -> RetrievalResult:
        raise NotImplementedError("the after system is not built yet")


def git_info(repo: Path | None = None) -> dict:
    cwd = str(repo or Path(__file__).resolve().parent)

    def run(*a: str) -> str | None:
        try:
            r = subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, timeout=10)
            return r.stdout.strip() if r.returncode == 0 else None
        except (OSError, subprocess.SubprocessError):
            return None

    sha = run("rev-parse", "HEAD")
    status = run("status", "--porcelain")
    return {"git_sha": sha or "unknown", "git_dirty": bool(status) if status is not None else None}


def _metric(value, prov: dict, **extra) -> dict:
    return {"value": value, "display": NOT_MEASURED if value is None and extra.get("status") == "not_measured"
            else value, **extra, "provenance": prov}


def _run_system(retriever: Retriever, dataset: Dataset, gt: GroundTruth, ks: Sequence[int], prov: dict) -> dict:
    searches = [s for s in dataset.searches]
    recalls: dict[int, list[float]] = {k: [] for k in ks}
    skipped = 0
    times: list[float] = []
    all_briefs: list[tuple[Mapping[str, Sequence[str]]]] = []
    graded = {"present": 0, "expected": 0, "foreign": 0, "briefed": 0}
    any_briefs = False
    for spec in searches:
        t0 = time.perf_counter()
        try:
            res = retriever.search(spec)
        except NotImplementedError as e:
            return {"status": "not_built", "reason": str(e), "metrics": _not_measured(ks, prov)}
        res.elapsed_s = time.perf_counter() - t0
        times.append(res.elapsed_s)
        truth = gt.right_fit_ids(spec.search_id)
        if not truth:
            skipped += 1
        for k in ks:
            r = recall_at_k(res.ranked_ids, truth, k)
            if r is not None:
                recalls[k].append(r)
        if res.briefs:
            any_briefs = True
            facts = {pid: gt.person_facts(pid) for pid in gt.all_person_ids()}
            g = brief_accuracy(res.briefs, facts)
            graded["present"] += g["facts_present"]
            graded["expected"] += g["facts_expected"]
            graded["foreign"] += g["foreign_facts"]
            graded["briefed"] += g["people_briefed"]
    metrics: dict = {}
    for k in ks:
        vals = recalls[k]
        metrics[f"recall@{k}"] = _metric(
            sum(vals) / len(vals) if vals else None, prov, status="measured" if vals else "not_measured",
            searches_scored=len(vals), searches_skipped_empty_truth=skipped, aggregate="mean over scored searches")
    metrics["time_to_shortlist_s"] = _metric(
        median(times), prov, status="measured", median=median(times), p90=percentile(times, 90),
        searches=len(times), aggregate="wall time of the retriever call per search")
    if any_briefs:
        metrics["brief_fact_recall"] = _metric(
            (graded["present"] / graded["expected"]) if graded["expected"] else None, prov, status="measured",
            facts_present=graded["present"], facts_expected=graded["expected"], people_briefed=graded["briefed"])
        metrics["foreign_facts"] = _metric(graded["foreign"], prov, status="measured",
                                           pass_requires=0, passed=graded["foreign"] == 0)
    else:
        for name in ("brief_fact_recall", "foreign_facts"):
            metrics[name] = _metric(None, prov, status="not_measured", reason="retriever returned no briefs")
    return {"status": "measured", "metrics": metrics}


def _not_measured(ks: Sequence[int], prov: dict) -> dict:
    names = [f"recall@{k}" for k in ks] + ["time_to_shortlist_s", "brief_fact_recall", "foreign_facts"]
    return {n: _metric(None, prov, status="not_measured") for n in names}


def run_benchmark(dataset: Dataset, gt: GroundTruth, before: Retriever, after: Retriever,
                  *, command: str, ks: Sequence[int] = DEFAULT_KS, repo: Path | None = None,
                  now: datetime | None = None) -> dict:
    ds_ids, gt_ids = [s.search_id for s in dataset.searches], set(gt.search_ids())
    if set(ds_ids) != gt_ids:
        raise ValueError(f"dataset searches and ground-truth searches differ: "
                         f"only in dataset {sorted(set(ds_ids) - gt_ids)}, only in ground truth {sorted(gt_ids - set(ds_ids))}")
    prov = {"command": command, **git_info(repo),
            "dataset": {"id": dataset.dataset_id, "people": len(dataset.people), "searches": len(dataset.searches)},
            "timestamp": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")}
    return {"kind": "bench-report", "schema_version": 1, "provenance": prov, "ks": list(ks),
            "systems": {"before": _run_system(before, dataset, gt, ks, prov),
                        "after": _run_system(after, dataset, gt, ks, prov)}}


def _fmt(m: dict, pct: bool = False) -> str:
    if m["value"] is None:
        return NOT_MEASURED
    return f"{m['value']:.1%}" if pct else f"{m['value']:.6g}"


def render_markdown(report: dict, title: str = "Benchmark report", note: str = "") -> str:
    p = report["provenance"]
    d = p["dataset"]
    lines = [f"# {title}", ""]
    if note:
        lines += [note, ""]
    lines += [f"- Command: `{p['command']}`", f"- Git sha: `{p['git_sha']}`" + (" (dirty tree)" if p["git_dirty"] else ""),
              f"- Dataset: `{d['id']}` ({d['people']} people, {d['searches']} searches)", f"- Timestamp: {p['timestamp']}", ""]
    before, after = report["systems"]["before"], report["systems"]["after"]
    lines += ["| Metric | before (keyword) | after (system) |", "|---|---|---|"]
    names = list(before["metrics"])
    for n in names:
        b, a = before["metrics"][n], after["metrics"][n]
        pct = n.startswith(("recall", "brief"))
        if n == "time_to_shortlist_s":
            bt = (f"median {b['median']:.4g}s, p90 {b['p90']:.4g}s" if b["value"] is not None else NOT_MEASURED)
            at = (f"median {a['median']:.4g}s, p90 {a['p90']:.4g}s" if a["value"] is not None else NOT_MEASURED)
            lines.append(f"| time to shortlist | {bt} | {at} |")
        else:
            lines.append(f"| {n} | {_fmt(b, pct)} | {_fmt(a, pct)} |")
    if after["status"] == "not_built":
        lines += ["", f"The `after` system is not built yet ({after['reason']}); its cells are \"{NOT_MEASURED}\", not zero."]
    lines += ["", "Every number above is computed by the runner from the dataset and ground truth; "
              "each carries the command, git sha, dataset and timestamp in the JSON report."]
    return "\n".join(lines) + "\n"


def write_report(report: dict, out_dir: str | Path, *, title: str = "Benchmark report", note: str = "") -> tuple[Path, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    jp, mp = out / "bench-report.json", out / "bench-report.md"
    jp.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    mp.write_text(render_markdown(report, title, note), encoding="utf-8")
    return jp, mp

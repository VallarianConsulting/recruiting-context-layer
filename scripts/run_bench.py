#!/usr/bin/env python3
"""Thin CLI for the before/after benchmark harness."""
from __future__ import annotations

import argparse
import shlex
import sys

from recruiting_context_layer.bench import AfterNotBuilt, JsonGroundTruth, KeywordRetriever, load_dataset
from recruiting_context_layer.bench.groundtruth import GroundTruthError
from recruiting_context_layer.bench.runner import run_benchmark, write_report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--ground-truth", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--k", type=int, nargs="+", default=[10, 25])
    ap.add_argument("--title", default="Benchmark report")
    ap.add_argument("--note", default="")
    a = ap.parse_args(argv)
    command = "python scripts/run_bench.py " + shlex.join(sys.argv[1:] if argv is None else argv)
    try:
        ds, gt = load_dataset(a.dataset), JsonGroundTruth(a.ground_truth)
        report = run_benchmark(ds, gt, KeywordRetriever(ds), AfterNotBuilt(), command=command, ks=a.k)
    except (GroundTruthError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    jp, mp = write_report(report, a.out, title=a.title, note=a.note)
    print(jp, mp)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

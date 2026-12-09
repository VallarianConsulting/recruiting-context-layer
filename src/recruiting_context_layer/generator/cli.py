"""Command-line entry point: generate the sample world + ground truth.

Usage:
    rcl-generate-world --seed 20261208 --out world-output --ground-truth ground-truth
    python -m recruiting_context_layer.generator --scale small --out /tmp/w --ground-truth /tmp/g

Every number printed is counted from the generated files, never typed.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .world import DEFAULT, SMALL, build_manifest, make_world


def _count_rows(content: str) -> int:
    return sum(1 for line in content.splitlines() if line.strip())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="rcl-generate-world",
        description="Generate the seeded sample world and its separate ground truth.",
    )
    ap.add_argument("--seed", type=int, default=20261208, help="integer seed (default 20261208)")
    ap.add_argument("--out", default="world-output", help="world output directory")
    ap.add_argument("--ground-truth", dest="gt", default="ground-truth", help="ground-truth output directory")
    ap.add_argument("--scale", choices=["spec", "small"], default="spec",
                    help="'spec' = the M1 numbers; 'small' = fast structural-test scale")
    ap.add_argument("--dry-run", action="store_true", help="generate and count in memory; write nothing")
    args = ap.parse_args(argv)

    scale = DEFAULT if args.scale == "spec" else SMALL
    world, gt = make_world(args.seed, scale)

    if args.dry_run:
        _report(args.seed, scale, world, gt)
        return 0

    out = Path(args.out)
    gt_dir = Path(args.gt)
    for directory, files in ((out, world), (gt_dir, gt)):
        directory.mkdir(parents=True, exist_ok=True)
        for relpath, content in files.items():
            target = directory / relpath
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        manifest = build_manifest(args.seed, scale, files)
        (directory / "manifest.json").write_text(
            json.dumps(manifest, sort_keys=True, indent=2) + "\n", encoding="utf-8"
        )

    _report(args.seed, scale, world, gt)
    print(f"\nwrote {len(world)} files to {out}/ and {len(gt)} files to {gt_dir}/ "
          f"(each with manifest.json)")
    return 0


def _report(seed: int, scale, world: dict[str, str], gt: dict[str, str]) -> None:
    def rows(name: str) -> int:
        return _count_rows(world[name])

    transcripts = sum(1 for p in world if p.startswith(("zoom/transcripts/", "corecruit/transcripts/")))
    labels = _count_rows(gt["labels.jsonl"])
    clusters = _count_rows(gt["clusters.jsonl"])
    print(f"seed={seed} scale={scale.candidates}c/{scale.companies}co/{scale.searches}s/"
          f"{scale.emails}e/{scale.meetings}m/{scale.transcripts}t")
    print(f"  candidates (lever records): {rows('lever/candidates.jsonl')}")
    print(f"  client companies:           {rows('companies.jsonl')}")
    print(f"  searches:                   {rows('searches.jsonl')}")
    print(f"  firm staff:                 {rows('firm_staff.jsonl')}")
    print(f"  emails:                     {rows('gmail/messages.jsonl')}")
    print(f"  meetings (calendar events): {rows('calendar/events.jsonl')}")
    print(f"  interview transcripts:      {transcripts}")
    print(f"  lever applications:         {rows('lever/applications.jsonl')}")
    print(f"  scores:                     {rows('scores.jsonl')}")
    print(f"  outcomes:                   {rows('outcomes.jsonl')}")
    print(f"  ground truth: {clusters} identity clusters, {labels} held-out labelled documents")


if __name__ == "__main__":
    sys.exit(main())
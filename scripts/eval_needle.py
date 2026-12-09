#!/usr/bin/env python3
"""Generate the needle-in-haystack measurement report.

Plants the full depth x needle-count grid through the PRODUCT search path —
``search_conversations`` on a FastMCP server wired to the hybrid retriever
with the real embedder — and scores exact recall: a needle is found when its
exact fact text appears in a returned hit's text. Every number in the report
is computed here, never typed; the report records the exact command, git sha,
seed and timestamp.

Runs against a scratch database (created, migrated, populated and dropped per
cell), so it needs a Postgres with pgvector optional — pass the DSN with
``--dsn`` or ``RCL_TEST_DATABASE_URL``. Heavy run: execute it on
basement-backend-server, never on beelink.

Usage:
    python scripts/eval_needle.py [--seed 20261208] [--candidates 10]
        [--docs-per-candidate 20] [--depths 0.0,0.2,0.4,0.6,0.8,1.0]
        [--limit 10] [--dsn postgresql://...] [--out docs/bench-reports/needle]
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))

import psycopg  # noqa: E402

from recruiting_context_layer.mcp_server.db import connect_readonly  # noqa: E402
from recruiting_context_layer.mcp_server.server import build_server  # noqa: E402
from recruiting_context_layer.needle import (  # noqa: E402
    NEEDLE_COUNTS,
    build_needle_world,
    land_needle_world,
    needle_recalled,
)
from recruiting_context_layer.search import SentenceTransformerEmbedder  # noqa: E402
from recruiting_context_layer.search.mcp import HybridRetriever  # noqa: E402

MIGRATIONS_DIR = REPO_ROOT / "src" / "recruiting_context_layer" / "schema" / "migrations"


def _scratch_dsn(database_url: str, db_name: str) -> str:
    """Swap the database name in a postgresql:// URL (same rule as the tests)."""
    scheme, rest = database_url.split("://", 1)
    userinfo, at, hostpart = rest.rpartition("@")
    host, sep, dbandquery = hostpart.partition("/")
    db, qmark, query = dbandquery.partition("?")
    prefix = f"{scheme}://{userinfo}{at}" if at else f"{scheme}://"
    suffix = f"?{query}" if query else ""
    return f"{prefix}{host}/{db_name}{suffix}"


def _migrate(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            try:
                conn.execute(path.read_text())
            except psycopg.Error:
                if path.name != "0005_vector.sql":  # pgvector optional; FTS leg still works
                    raise


def _search(server, person_code: str, query: str, limit: int) -> list[str]:
    """One query through FastMCP's own dispatch; returns the hit texts."""
    _, structured = asyncio.run(
        server.call_tool("search_conversations",
                         {"person_id": person_code, "query": query, "limit": limit})
    )
    return [hit["text"] for hit in structured["results"]]


def run_cell(dsn: str, seed: int, candidates: int, docs: int, needles: int,
             depth: float, limit: int, embedder, hard: bool = False) -> dict:
    """Build, land and measure one depth x needle-count cell in a scratch DB."""
    name = f"rcl_needle_eval_{os.getpid()}_{needles}_{int(depth * 1000):03d}"
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute(f'drop database if exists "{name}"')
        conn.execute(f'create database "{name}"')
    scratch = _scratch_dsn(dsn, name)
    try:
        _migrate(scratch)
        world = build_needle_world(
            seed, candidates=candidates, docs_per_candidate=docs,
            needles=needles, depths=(depth,), hard=hard,
        )
        with psycopg.connect(scratch, autocommit=True) as conn:
            land_needle_world(conn, world, embedder=embedder)
        server = build_server(
            connect=lambda: connect_readonly(scratch),
            retriever=HybridRetriever(embedder),
        )
        rows = []
        for needle in world.needles:
            texts = _search(server, needle.person_code, needle.question, limit)
            rows.append({
                "person_code": needle.person_code,
                "depth": needle.depth,
                "doc_seq": needle.doc_seq,
                "fact": needle.fact,
                "question": needle.question,
                "found": needle_recalled(texts, needle),
            })
        found = sum(1 for r in rows if r["found"])
        return {"needles": needles, "depth": depth, "found": found,
                "total": len(rows), "recall": found / len(rows), "rows": rows}
    finally:
        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(f'drop database if exists "{name}" with (force)')


def write_report(out_dir: Path, args, cells: list[dict], embedder_name: str) -> None:
    sha = subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True,
                         cwd=REPO_ROOT).stdout.strip() or "unknown"
    depths = args.depths
    table = {f"{d:g}": {str(n): None for n in NEEDLE_COUNTS} for d in depths}
    for cell in cells:
        table[f"{cell['depth']:g}"][str(cell["needles"])] = cell["recall"]

    command = ("python scripts/eval_needle.py"
               + (" --hard" if args.hard else "")
               + f" --seed {args.seed} --candidates {args.candidates}"
               + f" --docs-per-candidate {args.docs_per_candidate}"
               + f" --depths {args.depths_arg} --limit {args.limit}")
    report = {
        "kind": "bench-report",
        "command": command,
        "git_sha": sha,
        "seed": args.seed,
        "hard": args.hard,
        "dataset": {"candidates": args.candidates,
                    "docs_per_candidate": args.docs_per_candidate},
        "embedder": embedder_name,
        "limit": args.limit,
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "depths": list(depths),
        "needle_counts": list(NEEDLE_COUNTS),
        "table_recall": table,
        "cells": [{k: v for k, v in c.items() if k != "rows"} for c in cells],
        "needles": [r for c in cells for r in c["rows"]],
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "bench-report.json").write_text(json.dumps(report, indent=2) + "\n")

    if args.hard:
        intro = [
            "# Needle-in-haystack benchmark — HARD variant",
            "",
            "Same harness as the easy report, with the difficulty turned up where it can",
            "actually bite: every question is a paraphrase that shares NO content word with",
            "its fact (and carries no name), so full-text search cannot carry the query and",
            "the vector leg has to bridge the rewording semantically. History is 5x deeper",
            f"({args.docs_per_candidate} documents per candidate). Found = the needle's exact",
            "fact text is a substring of a returned hit, through the product path.",
            "",
        ]
    else:
        intro = [
            "# Needle-in-haystack benchmark",
            "",
            "Distinctive facts planted at known depths in a candidate's history; each is asked",
            "for through the product path (`search_conversations`, hybrid retriever, real",
            "embedder). Found = the needle's exact fact text is a substring of a returned hit.",
            "",
        ]
    lines = intro + [
        f"- Command: `{command}`",
        f"- Git sha: `{sha}`",
        f"- Seed: `{args.seed}`; {args.candidates} candidates x {args.docs_per_candidate} documents per cell",
        f"- Embedder: `{embedder_name}`; limit {args.limit}",
        f"- Timestamp: {report['timestamp']}",
        "",
        "## Recall by depth x needles planted (fraction of needles recalled)",
        "",
        "| depth (0 = newest, 1 = oldest) | 1 needle | 2 needles | 3 needles |",
        "|---|---|---|---|",
    ]
    for d in depths:
        row = [f"{d:g}"]
        for n in NEEDLE_COUNTS:
            v = table[f"{d:g}"][str(n)]
            row.append("n/a" if v is None else f"{v:.0%}")
        lines.append("| " + " | ".join(row) + " |")
    lines += [
        "",
        "Each cell is a scratch database: worlds are built from the same seed, landed, and",
        "dropped, so cells never see each other's chunks. Every needle sits in its own",
        "document; same-depth needles shift to consecutive sequences (a depth resolution of",
        f"1/{args.docs_per_candidate - 1} of the history).",
        "",
        "Every number above is computed by the script from the seeded world; the JSON report",
        "carries the per-needle rows (fact, question, found).",
        "",
    ]
    (out_dir / "bench-report.md").write_text("\n".join(lines))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seed", type=int, default=20261208)
    ap.add_argument("--candidates", type=int, default=10)
    ap.add_argument("--docs-per-candidate", type=int, default=20)
    ap.add_argument("--depths", default="0.0,0.2,0.4,0.6,0.8,1.0",
                    help="comma-separated depths in [0, 1] (0 = newest)")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--hard", action="store_true",
                    help="paraphrased questions that share no content word with the fact "
                         "(the score can actually drop); writes its own report by default")
    ap.add_argument("--dsn", default=os.environ.get("RCL_TEST_DATABASE_URL", ""),
                    help="Postgres DSN (default: RCL_TEST_DATABASE_URL)")
    ap.add_argument("--out", default="",
                    help="report directory (default: docs/bench-reports/needle-hard with "
                         "--hard, else docs/bench-reports/needle)")
    args = ap.parse_args()
    if not args.out:
        args.out = str(REPO_ROOT / "docs" / "bench-reports" /
                       ("needle-hard" if args.hard else "needle"))
    args.depths_arg = args.depths
    args.depths = tuple(float(x) for x in args.depths.split(","))
    if not args.dsn:
        ap.error("no DSN: pass --dsn or set RCL_TEST_DATABASE_URL")

    embedder = SentenceTransformerEmbedder()
    print(f"embedder: {embedder.name}", flush=True)
    cells = []
    for needles in NEEDLE_COUNTS:
        for depth in args.depths:
            print(f"cell needles={needles} depth={depth:g} ...", flush=True)
            cell = run_cell(args.dsn, args.seed, args.candidates,
                            args.docs_per_candidate, needles, depth, args.limit, embedder,
                            hard=args.hard)
            print(f"  recall {cell['recall']:.0%} ({cell['found']}/{cell['total']})", flush=True)
            cells.append(cell)
    write_report(Path(args.out), args, cells, embedder.name)
    print(f"report written to {args.out}", flush=True)


if __name__ == "__main__":
    main()

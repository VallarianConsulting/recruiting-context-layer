"""Scores against outcomes: does a higher match score predict a placement?

Rows are (score, outcome) per (person, search). Only the three recorded outcomes count: placed, rejected,
withdrew; a scored candidate with no outcome yet, or another outcome, is counted and left out. Nothing here
invents an outcome: when there are none the report says so and shows the shape with empty cells.

    python -m recruiting_context_layer.briefs.calibration --world DIR --out docs/eval/calibration-report.md
    python -m recruiting_context_layer.briefs.calibration --database-url URL --out docs/eval/calibration-report.md
"""

from __future__ import annotations

import argparse
import json
import random
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

OUTCOMES = ("placed", "rejected", "withdrew")
DECILES = 10
BOOTSTRAP = 1000
SEED = 20261208


@dataclass(frozen=True)
class Row:
    person: str
    search: str
    score: float
    outcome: str
    model: str = ""


# ------------------------------------------------------------------------------------------- loading

def _jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def load_world(world_dir: str | Path) -> tuple[list[Row], int]:
    """(rows with an outcome, scored pairs with no recorded outcome). The world keys both files by
    (search_id, candidate_id); the latest score and outcome of a pair win."""
    w = Path(world_dir)
    scores = {(r["search_id"], r["candidate_id"]): r for r in sorted(_jsonl(w / "scores.jsonl"), key=lambda r: r["scored_at"])}
    outc = {}
    p = w / "outcomes.jsonl"
    for r in sorted(_jsonl(p) if p.exists() else [], key=lambda r: r["occurred_at"] or ""):
        outc[(r["search_id"], r["candidate_id"])] = r
    return _join(((k[1], k[0], float(s["score"]), outc[k]["outcome"] if k in outc else None, s.get("model_version", ""))
                  for k, s in scores.items()))


def load_database(conn) -> tuple[list[Row], int]:
    """Latest score and latest outcome per (person, search)."""
    rows = conn.execute(
        "select s.person_id::text, s.search_id::text, s.score::float8, o.outcome, s.model_version "
        "from (select distinct on (person_id, search_id) * from scores order by person_id, search_id, scored_at desc) s "
        "left join (select distinct on (person_id, search_id) * from outcomes "
        "           order by person_id, search_id, occurred_at desc nulls last, created_at desc) o "
        "  on o.person_id = s.person_id and o.search_id = s.search_id").fetchall()
    return _join(rows)


def _join(rows) -> tuple[list[Row], int]:
    out, pending = [], 0
    for person, search, score, outcome, model in rows:
        if outcome in OUTCOMES:
            out.append(Row(person, search, score, outcome, model))
        else:
            pending += 1
    return out, pending


# -------------------------------------------------------------------------------------------- math

def _avg_ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1       # 1-based average rank of the tie group
        i = j + 1
    return ranks


def deciles(rows: list[Row]) -> list[dict]:
    """Ten groups by score. Rows with the same score always share a group (decile of the tie group's average
    rank), so group sizes are uneven when scores repeat and a group can be empty."""
    n = len(rows)
    ranks = _avg_ranks([r.score for r in rows])
    groups: list[list[Row]] = [[] for _ in range(DECILES)]
    for r, rk in zip(rows, ranks):
        groups[min(DECILES - 1, int((rk - 1) * DECILES / n))].append(r)
    out = []
    for d, g in enumerate(groups, 1):
        placed = sum(1 for r in g if r.outcome == "placed")
        out.append({"decile": d, "n": len(g), "placed": placed,
                    "rate": placed / len(g) if g else None,
                    "min": min((r.score for r in g), default=None), "max": max((r.score for r in g), default=None)})
    return out


def auc(scores: list[float], placed: list[bool]) -> float | None:
    """Chance a random placed row scores higher than a random not-placed row (ties count half)."""
    pos = sum(placed)
    neg = len(placed) - pos
    if pos == 0 or neg == 0:
        return None
    ranks = _avg_ranks(scores)
    return (sum(rk for rk, p in zip(ranks, placed) if p) - pos * (pos + 1) / 2) / (pos * neg)


def spearman(x: list[float], y: list[float]) -> float | None:
    if len(x) < 3:
        return None
    rx, ry = _avg_ranks(x), _avg_ranks(y)
    mx, my = sum(rx) / len(rx), sum(ry) / len(ry)
    sxx = sum((a - mx) ** 2 for a in rx)
    syy = sum((b - my) ** 2 for b in ry)
    if sxx == 0 or syy == 0:
        return None
    return sum((a - mx) * (b - my) for a, b in zip(rx, ry)) / (sxx * syy) ** 0.5


def bootstrap_auc(scores: list[float], placed: list[bool], n: int = BOOTSTRAP, seed: int = SEED):
    """95% interval of the AUC from resampling rows with replacement (fixed seed)."""
    rng = random.Random(seed)
    idx = range(len(scores))
    vals = []
    for _ in range(n):
        pick = [rng.choice(idx) for _ in idx]
        a = auc([scores[i] for i in pick], [placed[i] for i in pick])
        if a is not None:
            vals.append(a)
    if len(vals) < n // 2:
        return None
    vals.sort()
    return vals[int(0.025 * len(vals))], vals[int(0.975 * len(vals)) - 1]


def analyse(rows: list[Row], pending: int = 0) -> dict:
    n = len(rows)
    result: dict = {"n": n, "pending": pending, "models": sorted({r.model for r in rows if r.model}), "outcomes": {o: sum(1 for r in rows if r.outcome == o) for o in OUTCOMES}}
    if n == 0:
        result.update(deciles=[], auc=None, ci=None, spearman=None, base_rate=None, verdict="no_outcomes")
        return result
    scores = [r.score for r in rows]
    placed = [r.outcome == "placed" for r in rows]
    ci = bootstrap_auc(scores, placed)
    a = auc(scores, placed)
    dec = deciles(rows)
    result.update(
        deciles=dec, auc=a, ci=ci, spearman=spearman(scores, [1.0 if p else 0.0 for p in placed]),
        base_rate=sum(placed) / n,
        mean_score={o: (sum(r.score for r in rows if r.outcome == o) / c if c else None)
                    for o, c in result["outcomes"].items()})
    if a is None or ci is None:
        result["verdict"] = "undetermined"
    elif ci[0] > 0.5:
        result["verdict"] = "predicts"
    elif ci[1] < 0.5:
        result["verdict"] = "inverse"
    else:
        result["verdict"] = "no_evidence"
    return result


# ------------------------------------------------------------------------------------------ report

VERDICT_TEXT = {
    "predicts": "Higher scores predicted placement: the 95% interval of the AUC is entirely above 0.5.",
    "inverse": "Higher scores predicted the opposite: the 95% interval of the AUC is entirely below 0.5.",
    "no_evidence": "Higher scores did not predict placement: the 95% interval of the AUC includes 0.5, "
                   "so these scores do not separate placed candidates from the rest.",
    "undetermined": "Not determined: there are no placed rows, or no rows that were not placed.",
    "no_outcomes": "There are no recorded outcomes, so there is nothing to calibrate against. "
                   "The tables below show the report's shape and are empty. No outcome has been invented.",
}


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def render(res: dict, source: str, command: str, sha: str, scores_total: int) -> str:
    out = ["# Scores against outcomes: calibration report", "",
           f"Generated by `{command}` from {source} (git sha `{sha}`). Do not edit by hand.", "",
           "Question: does a high match score predict a placement? Outcomes counted: placed, rejected, withdrew. "
           "Scores are the latest per candidate and search.", "",
           "## Result", "", VERDICT_TEXT[res["verdict"]], ""]
    n = res["n"]
    oc = res["outcomes"]
    if res["models"]:
        out += ["Score model version(s) in the rows used: " + ", ".join(f"`{m}`" for m in res["models"]) + ".", ""]
    out += ["| | count |", "|---|---|", f"| scored candidate-search pairs | {scores_total} |",
            f"| with a recorded outcome (used) | {n} |", f"| no recorded outcome yet (left out) | {res['pending']} |",
            f"| placed | {oc['placed']} |", f"| rejected | {oc['rejected']} |", f"| withdrew | {oc['withdrew']} |", ""]
    if n == 0:
        out += ["## Placement rate by score decile", "", "| decile | rows | placed | placement rate | score range |",
                "|---|---|---|---|---|"] + [f"| {d} | 0 | 0 | n/a | n/a |" for d in range(1, DECILES + 1)]
        out += ["", "The report is regenerated weekly. It fills in as outcomes are recorded."]
        return "\n".join(out) + "\n"
    ci = res["ci"]
    # A single class of rows has no AUC (auc() returns None); the verdict above already
    # says "Not determined", so the cell just reads n/a instead of crashing the format.
    auc_cell = (f"{res['auc']:.3f}"
                + (f" (95% interval {ci[0]:.3f} to {ci[1]:.3f}, {BOOTSTRAP} resamples, seed {SEED})" if ci else "")) \
        if res["auc"] is not None else "n/a"
    out += ["## Does the score separate placed from the rest", "",
            "| measure | value |", "|---|---|",
            f"| placement rate overall | {_pct(res['base_rate'])} |",
            f"| AUC (0.5 = no signal, 1.0 = every placed row outscores every other) | {auc_cell} |",
            f"| Spearman correlation, score against placed | {res['spearman']:.3f} |" if res["spearman"] is not None
            else "| Spearman correlation, score against placed | n/a |"]
    ms = res["mean_score"]
    out += [f"| mean score, placed / rejected / withdrew | "
            + " / ".join("n/a" if ms[o] is None else f"{ms[o]:.1f}" for o in OUTCOMES) + " |", "",
            "## Placement rate by score decile", "",
            "Decile 1 holds the lowest scores, decile 10 the highest. Rows with the same score share a decile, "
            "so sizes are uneven where scores repeat.", "",
            "| decile | rows | placed | placement rate | score range |", "|---|---|---|---|---|"]
    for d in res["deciles"]:
        rng = "n/a" if d["min"] is None else f"{d['min']:g} to {d['max']:g}"
        out.append(f"| {d['decile']} | {d['n']} | {d['placed']} | {_pct(d['rate'])} | {rng} |")
    top = [d for d in res["deciles"][-3:] if d["n"]]
    bot = [d for d in res["deciles"][:3] if d["n"]]
    if top and bot:
        t, b = sum(d["placed"] for d in top) / sum(d["n"] for d in top), sum(d["placed"] for d in bot) / sum(d["n"] for d in bot)
        out += ["", f"Top three deciles place at {_pct(t)}; bottom three at {_pct(b)}."]
    out += ["", "Method: AUC is computed from average ranks (ties count half); its interval resamples the rows with "
            "replacement. A verdict of \"predicts\" needs the whole interval above 0.5. Placement outcomes include "
            "human decisions outside the system, so this measures whether the score tracked success, and it is not "
            "used to tune the score toward past placements."]
    return "\n".join(out) + "\n"


def _git_sha() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "--short=12", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
    except Exception:     # noqa: BLE001
        return "unknown"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--world", help="generated world directory (scores.jsonl, outcomes.jsonl)")
    src.add_argument("--database-url", help="Postgres URL (scores and outcomes tables)")
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    if args.world:
        rows, pending = load_world(args.world)
        source = f"the generated world's `scores.jsonl` and `outcomes.jsonl` (`{Path(args.world).name}`)"
        cmd = "python -m recruiting_context_layer.briefs.calibration --world <world dir> --out " + args.out
    else:
        import psycopg
        with psycopg.connect(args.database_url) as conn:
            rows, pending = load_database(conn)
        source = "the `scores` and `outcomes` tables"
        cmd = "python -m recruiting_context_layer.briefs.calibration --database-url <url> --out " + args.out
    res = analyse(rows, pending)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(render(res, source, cmd, _git_sha(), len(rows) + pending), encoding="utf-8")
    print(f"wrote {args.out}: {res['n']} rows with outcomes, verdict {res['verdict']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

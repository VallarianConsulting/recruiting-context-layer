# Scores against outcomes: calibration

Question: does a high match score predict a placement? The report answers it from the `scores` table against the
`outcomes` table (placed, rejected, withdrew) and says plainly when it cannot.

Code: `src/recruiting_context_layer/briefs/calibration.py`. Report: `docs/eval/calibration-report.md`
(script-generated; do not edit by hand).

    rcl-generate-world --seed 20261208 --out world --ground-truth gt
    python -m recruiting_context_layer.briefs.calibration --world world --out docs/eval/calibration-report.md
    python -m recruiting_context_layer.briefs.calibration --database-url URL --out docs/eval/calibration-report.md

The first form reads the generated world's `scores.jsonl` and `outcomes.jsonl` (joined on search and candidate);
the second reads the tables. In production the Dagster job `calibration_report_job` runs the second form once a
week (`calibration_weekly_sensor`).

## What is measured

* Pairs: the latest score and the latest outcome per candidate and search. A scored pair with no outcome yet, or an
  outcome other than placed, rejected or withdrew, is counted and left out. Nothing is inferred or invented: with
  no outcomes the report says so and prints its tables empty.
* Placement rate by score decile: ten groups from the lowest scores to the highest; rows with the same score share
  a group, so sizes are uneven where scores repeat.
* AUC: the chance a random placed row scores higher than a random not-placed row (0.5 is no signal), from average
  ranks, with a 95% interval from 1000 bootstrap resamples at a fixed seed. Spearman correlation of score against
  placed.
* Verdict: "predicts" only when the whole AUC interval is above 0.5; "inverse" when entirely below; otherwise
  "did not predict".

Placement outcomes include human decisions outside the system. The report measures whether the score tracked
success; it is not used to tune the score toward past placement patterns (see Fairness in `docs/matching.md`).

## The generated world

The world generator draws each candidate's score and each candidate's pipeline stage independently
(`generator/world.py`: `score` is a random integer from 40 to 98; `stage` is drawn from fixed weights), so a
correct report finds no relationship in it. That is a property of the generated data and not a measurement of the
matcher: the scores are the world's `rcl-rulebook-0.1` scores and the matcher's own scores are not yet written to
the `scores` table. The report is ready to be run on a firm's real scores and outcomes; no placement uplift is
claimed (spec: the harness ships ready, with no real hires to measure).

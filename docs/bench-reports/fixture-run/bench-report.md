# Benchmark report: checked-in fixture

This is a run on the checked-in fixture (tests/fixtures/bench/), not the 120-search dataset.

- Command: `python scripts/run_bench.py --dataset tests/fixtures/bench/dataset.json --ground-truth tests/fixtures/bench/ground_truth.json --out docs/bench-reports/fixture-run --title 'Benchmark report: checked-in fixture' --note 'This is a run on the checked-in fixture (tests/fixtures/bench/), not the 120-search dataset.'`
- Git sha: `aa2fefa4432dbc2a13df0070d870f12ca3a2665b`
- Dataset: `bench-fixture-v1` (15 people, 4 searches)
- Timestamp: 2026-12-08T13:53:39+00:00

| Metric | before (keyword) | after (system) |
|---|---|---|
| recall@10 | 100.0% | not measured yet |
| recall@25 | 100.0% | not measured yet |
| time to shortlist | median 2.718e-05s, p90 3.641e-05s | not measured yet |
| brief_fact_recall | not measured yet | not measured yet |
| foreign_facts | not measured yet | not measured yet |

The `after` system is not built yet (the after system is not built yet); its cells are "not measured yet", not zero.

Every number above is computed by the runner from the dataset and ground truth; each carries the command, git sha, dataset and timestamp in the JSON report.

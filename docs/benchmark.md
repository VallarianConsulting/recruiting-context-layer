# Before/after benchmark harness

The harness runs two retrievers over the same searches and grades them against ground truth.

- `before`: keyword search over ATS and mailbox text (`bench/keyword.py`, tokenized match, implemented).
- `after`: the system. A pluggable slot; until it is built the runner reports `not measured yet` (never 0).

Code: `src/recruiting_context_layer/bench/`. CLI: `scripts/run_bench.py`.

## Metrics (all computed by `bench/metrics.py`, never typed)

| Metric | Definition |
|---|---|
| `recall@k` (default k = 10, 25) | per search: right fits in the top k / right fits. Mean over searches. A search with no right fits is skipped and counted in `searches_skipped_empty_truth`. |
| `time_to_shortlist_s` | wall time of the retriever call per search; median and p90 (nearest rank). |
| `brief_fact_recall` | true facts present in a person's brief / true facts of the briefed people (exact match after case and whitespace normalisation). |
| `foreign_facts` | stated facts that belong to a different person's ground truth. Must be 0 (chunking rule: facts never blur between candidates). |

Every metric in the JSON report carries `provenance`: `command`, `git_sha`, `git_dirty`, `dataset` (id, people, searches) and `timestamp`.

## Run

    python scripts/run_bench.py --dataset <dataset.json> --ground-truth <ground_truth.json> --out <dir>

Writes `<dir>/bench-report.json` (machine) and `<dir>/bench-report.md`. Exit code 2 and a message on stderr if an input file is malformed.

## Contract the generator must emit

Both files are JSON objects with `"schema_version": 1`. Anything else is rejected with a clear error (`GroundTruthError`).

`dataset.json` (what the retrievers may see):

    {"schema_version": 1, "dataset_id": "<id>",
     "people":   [{"person_id": "p01", "name": "...", "ats_text": "...", "mailbox_text": "..."}],
     "searches": [{"search_id": "s01", "query": "..."}]}

`ground_truth.json` (what the grader knows):

    {"schema_version": 1, "dataset_id": "<id>",
     "searches": [{"search_id": "s01", "right_fit_ids": ["p01", "p02"]}],
     "people":   [{"person_id": "p01", "facts": ["Based in Boston"]}]}

Rules: `search_id` and `person_id` are unique; every id in `right_fit_ids` appears under `people`; `right_fit_ids` may be empty; the search ids in the two files must be the same set (the runner refuses otherwise). Facts are short, self-contained statements; a brief is graded by exact match of its stated facts against them.

## Wiring the `after` system

Implement `Retriever` (`bench/interfaces.py`): `name` and `search(spec) -> RetrievalResult(ranked_ids, briefs)`, where `briefs` maps a person id to the fact strings the brief states (or None). Pass it to `run_benchmark` in place of `AfterNotBuilt`.

## Reports

`docs/bench-reports/` holds committed reports. The first one is a run on the checked-in fixture (`tests/fixtures/bench/`), not the 120-search dataset.

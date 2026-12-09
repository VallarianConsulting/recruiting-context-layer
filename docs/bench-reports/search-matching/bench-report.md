# Search and matching benchmark

before = keyword search over ATS and mailbox text; after = two-tower matching with cross-encoder re-rank of the top 50.

- Command: `python -m recruiting_context_layer.matching.bench --world world --ground-truth gt --out docs/bench-reports/search-matching`
- Git sha: `unknown`
- Dataset: `seed-20261208` (3000 people, 120 searches)
- Timestamp: 2026-12-08T21:00:04+00:00

| Metric | before (keyword) | after (system) |
|---|---|---|
| recall@10 | 0.2% | 1.5% |
| recall@25 | 1.1% | 3.0% |
| time to shortlist | median 0.002281s, p90 0.00264s | median 1.952s, p90 2.24s |
| brief_fact_recall | not measured yet | not measured yet |
| foreign_facts | not measured yet | not measured yet |

Every number above is computed by the runner from the dataset and ground truth; each carries the command, git sha, dataset and timestamp in the JSON report.

## Top-10 shortlist quality

Each search has 2 to 37 ground-truth right fits (median 15.0), so recall@10 cannot exceed 10 divided by that count. The share of the top 10 that are right fits (precision@10) is the comparable number.

| Metric | before (keyword) | after, cosine only | after (cosine + cross-encoder) |
|---|---|---|---|
| precision@10 | 0.6% | 1.4% | 1.5% |
| recall@10 | 0.2% | 1.2% | 1.5% |
| precision@25 | 0.7% | 1.6% | 1.5% |
| recall@25 | 1.1% | 2.8% | 3.0% |

Embedder `BAAI/bge-small-en-v1.5`, re-ranker `cross-encoder/ms-marco-MiniLM-L-6-v2`; 120 searches scored; profile indexing took 201.6 s.

## Five-method comparison (held-out searches only)

The ranker trains on 96 searches and is graded on the 24 it never saw (split seed 20261208); every other method is measured on those same held-out searches. The ranker re-orders raw cosine retrieval (no hard-rule flags — the features carry that information).

| Method | precision@10 | recall@50 |
|---|---|---|
| random | 0.4% | 1.8% |
| keyword | 0.8% | 1.1% |
| cosine | 0.8% | 3.2% |
| cosine_rerank | 0.4% | 3.2% |
| ranker | 73.8% | 80.5% |

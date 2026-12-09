# Per-domain vectors against the single vector

- Command: `python -m recruiting_context_layer.matching.domain_bench --world world --ground-truth gt --out rerun-ranker/domain-vectors --docs docs/matching.md`
- Git sha: `unknown`
- Dataset: `seed-20261208` (3000 people, 120 searches)
- Timestamp: 2026-12-08T21:29:47+00:00
- Embedder `BAAI/bge-small-en-v1.5`, re-ranker `cross-encoder/ms-marco-MiniLM-L-6-v2`
- Default domain weights: skills 0.30, experience 0.35, wants 0.15, evidence 0.20

| Metric | single vector, cosine only | single vector + re-rank | four domains, cosine only | four domains + re-rank |
|---|---|---|---|---|
| precision@10 | 1.4% | 1.5% | 1.2% | 1.6% |
| precision@25 | 1.6% | 1.5% | 2.1% | 1.8% |
| recall@10 | 1.2% | 1.5% | 0.8% | 1.5% |
| time per search (median, p90) | 57 ms, 62 ms | 2.57 s, 2.78 s | 166 ms, 177 ms | 2.41 s, 2.80 s |

Paired by search, precision@10 of four domains against the single vector:

| Setting | searches better | equal | worse |
|---|---|---|---|
| cosine only | 4 | 108 | 8 |
| with re-rank | 4 | 113 | 3 |

Precision@10 change from the single vector to four domains: -0.2% points cosine only, +0.1% points with the re-rank. Default stays `single` (four domains did not win on precision@10 in both settings).

Candidates with text in each domain: skills 3000, experience 3000, wants 3000, evidence 3000 of 3000.
Indexing (seconds): profile text 84.5, single vectors 168.0, domain vectors 615.3.

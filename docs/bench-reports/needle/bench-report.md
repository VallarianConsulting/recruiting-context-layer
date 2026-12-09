# Needle-in-haystack benchmark

Distinctive facts planted at known depths in a candidate's history; each is asked
for through the product path (`search_conversations`, hybrid retriever, real
embedder). Found = the needle's exact fact text is a substring of a returned hit.

- Command: `python scripts/eval_needle.py --seed 20261208 --candidates 10 --docs-per-candidate 20 --depths 0.0,0.2,0.4,0.6,0.8,1.0 --limit 10`
- Git sha: `unknown`
- Seed: `20261208`; 10 candidates x 20 documents per cell
- Embedder: `BAAI/bge-small-en-v1.5`; limit 10
- Timestamp: 2026-12-09T01:15:05+00:00

## Recall by depth x needles planted (fraction of needles recalled)

| depth (0 = newest, 1 = oldest) | 1 needle | 2 needles | 3 needles |
|---|---|---|---|
| 0 | 100% | 100% | 100% |
| 0.2 | 100% | 100% | 100% |
| 0.4 | 100% | 100% | 100% |
| 0.6 | 100% | 100% | 100% |
| 0.8 | 100% | 100% | 100% |
| 1 | 100% | 100% | 100% |

Each cell is a scratch database: worlds are built from the same seed, landed, and
dropped, so cells never see each other's chunks. Every needle sits in its own
document; same-depth needles shift to consecutive sequences (a depth resolution of
1/19 of the history).

Every number above is computed by the script from the seeded world; the JSON report
carries the per-needle rows (fact, question, found).

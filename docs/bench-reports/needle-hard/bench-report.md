# Needle-in-haystack benchmark — HARD variant

Same harness as the easy report, with the difficulty turned up where it can
actually bite: every question is a paraphrase that shares NO content word with
its fact (and carries no name), so full-text search cannot carry the query and
the vector leg has to bridge the rewording semantically. History is 5x deeper
(100 documents per candidate). Found = the needle's exact
fact text is a substring of a returned hit, through the product path.

- Command: `python scripts/eval_needle.py --hard --seed 20261208 --candidates 10 --docs-per-candidate 100 --depths 0.0,0.2,0.4,0.6,0.8,1.0 --limit 10`
- Git sha: `unknown`
- Seed: `20261208`; 10 candidates x 100 documents per cell
- Embedder: `BAAI/bge-small-en-v1.5`; limit 10
- Timestamp: 2026-12-09T02:12:34+00:00

## Recall by depth x needles planted (fraction of needles recalled)

| depth (0 = newest, 1 = oldest) | 1 needle | 2 needles | 3 needles |
|---|---|---|---|
| 0 | 100% | 100% | 90% |
| 0.2 | 100% | 100% | 90% |
| 0.4 | 100% | 100% | 90% |
| 0.6 | 80% | 75% | 97% |
| 0.8 | 80% | 75% | 97% |
| 1 | 80% | 75% | 93% |

Each cell is a scratch database: worlds are built from the same seed, landed, and
dropped, so cells never see each other's chunks. Every needle sits in its own
document; same-depth needles shift to consecutive sequences (a depth resolution of
1/99 of the history).

Every number above is computed by the script from the seeded world; the JSON report
carries the per-needle rows (fact, question, found).

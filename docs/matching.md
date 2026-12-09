# Candidate-to-job matching

Two towers, built independently, scored by cosine, with a cross-encoder on the top 50.

1. Candidate tower: one profile text per person, built from career history, job-relevant facts and evidence chunks (emails, transcript turns, the ATS record). Names, pronouns and photo references are removed before the text is embedded (`matching/strip.py`, `strip_identity`). Embedded with `BAAI/bge-small-en-v1.5`.
2. Search tower: the brief and the must-haves (`matching/profile.py`, `search_text`), embedded with the same model using its query instruction.
3. Score: cosine similarity of the two vectors, over every candidate.
4. Re-rank: `cross-encoder/ms-marco-MiniLM-L-6-v2` (Apache-2.0) re-orders the top 50 by the search text against each profile text. The rest keep cosine order.
5. Hard rules (plain code, no model; `matching/rules.py`): after the re-rank, candidate facts are compared with what the search requires: compensation expectation against the salary range, location against the search location or relocation willingness, and the listed must-haves. A miss never removes the candidate. It attaches a flag (`won't relocate`, `above range`, `missing must-have: ...`) and flagged candidates sort below unflagged ones at similar scores (each flag costs a quarter of the top-50 score range).
6. Explanation: every match carries its top matching facts and chunks, each citing its chunk id (`Match.explanation`).

## Per-domain vectors

One blended vector can blur a detailed profile, so matching can also score four domains separately. Each candidate gets one text and one vector per domain, each search gets the same four, and each is matched to its counterpart (`matching/domains.py`, `TwoTowerMatcher(mode="domains")`):

| Domain | Candidate text | Search text |
|---|---|---|
| skills | skills facts and the sentences that describe recent work | role, must-haves (other than wants) and the brief |
| experience | title, seniority, employer, industry and the career history lines | role, seniority, industry |
| wants | compensation, location and relocation, timing and notice, interest | location, salary ceiling, timing, and the must-haves that mention relocation or pay |
| evidence | the email and transcript quotes behind the facts (quotes that carry a cited fact come first) | the full search text |

Every domain text goes through `strip_identity` like the single profile text, so names, pronouns and photo references never reach the model on any domain. A domain with no text (a candidate with no stated wants, a search with no location) is simply absent: it is not embedded, and the blend leaves it out and re-weights the rest, so missing information neither helps nor hurts.

Score: one cosine per domain, then a weighted mean over the domains both sides have.

| skills 0.30 | experience 0.35 | wants 0.15 | evidence 0.20 |
|---|---|---|---|

The defaults were set from what each domain measures before any benchmark run and were not tuned on it. A search can override them with multipliers, normalised after scaling: `matcher.match(brief, weights={"location": 2})` doubles the wants share (aliases: `location`, `pay`, `comp`, `timing`, `notice`, `interest` for wants; `history` for experience; `quotes` for evidence). The same multipliers can ride on the brief (`SearchBrief.domain_weights`) or on the matcher; the call wins over the brief, the brief over the matcher. The cross-encoder re-rank of the top 50, the hard-rule flags and the name stripping are unchanged in both modes.

Each match in domain mode carries `domain_scores` and `domain_summary()`, for example "strong on skills 0.82, fair on experience 0.60, weak on pay and location fit 0.31, no data on evidence" (strong is 0.70 and up, weak is under 0.50), and `domain_facts`: the facts behind each domain, each citing its chunk id. The single-mode explanation (top facts and chunks) is still attached.

Storage: migration `0011_domain_profiles.sql` adds a text and a `vector(384)` column per domain to `person_profiles`, each with an HNSW cosine index, and keeps the table's row-level security (`agent_readonly` can select, and an insert or update by that role is refused at the database; proven in `tests/test_domain_profiles_live.py`). `matching/store.py` writes the vectors and runs per-domain nearest-neighbour queries.

## Fairness

Scores use job-relevant facts only. Names, pronouns and photos are stripped before scoring. No protected attributes are given to the model. Placement outcomes include human decisions outside the system, so the learning loop measures whether job-fit predicted success and is not tuned to reproduce past placement patterns.

The stripping is rule based: it removes the name variants it is given, so the identity step passes every variant it knows. It is covered by `tests/test_matching_strip.py`.

## The facts seam

Facts are read as `Fact(field, value, chunk_id)` rows. Until structured extraction writes its rows to the database, `matching/facts.py` extracts them from chunk text with deterministic rules (title, employer, industry, seniority tier, relocation stance, compensation, skills). Hard rules read facts through the `FactSource` protocol in `matching/rules.py`; the in-memory `StaticFactSource` serves tests and the benchmark, and a source that reads extraction rows implements the same one method (`facts_for(person_id)`). Nothing else changes when it is swapped in.

## Benchmark

The matcher is the `after` retriever of the harness in `docs/benchmark.md`. Ground truth is the generator's `fits.jsonl`: a right fit has the same seniority tier as the search, works in the same industry, is not already employed by the client, and can work in the search city — lives there or is open to relocating. The exact criterion is repeated in every row. Identity: the generator's resolved clusters stand in for the identity-resolution step; right-fit marks are used only for grading; candidate attributes come from the world's text, not from the ground truth.

Command (on the generated world, seed 20261208):

    rcl-generate-world --seed 20261208 --out world --ground-truth gt
    python -m recruiting_context_layer.matching.bench --world world --ground-truth gt --out docs/bench-reports/search-matching

Hard rules are part of this run: the bench passes each search's requirements (salary band, location) and the world's extracted facts to the matcher, so the flags fire and flagged candidates sort below unflagged ones.

<!-- results:start -->
## Measured result

Generated by the command above from the report `docs/bench-reports/search-matching/bench-report.json` (code `70c971e`, 3000 candidates, 120 searches, embedder `BAAI/bge-small-en-v1.5`, re-ranker `cross-encoder/ms-marco-MiniLM-L-6-v2`). Each search has 2 to 37 ground-truth right fits (median 15), so the share of the top 10 that are right fits (precision@10) is the comparable number; recall@10 is capped at 10 divided by the right-fit count.

| Metric | before (keyword) | after, cosine only | after (cosine + cross-encoder) |
|---|---|---|---|
| right fits in the top 10 (precision@10) | 0.6% | 1.4% | 1.5% |
| right fits in the top 25 (precision@25) | 0.7% | 1.6% | 1.5% |
| recall@10 (harness) | 0.2% | 1.2% | 1.5% |
| recall@25 (harness) | 1.1% | 2.8% | 3.0% |

The five-method comparison — random, keyword, cosine, cosine+re-rank and the learned ranker, each with precision@10 and recall@50, measured on the same held-out searches — is in the full report (`matching/ranker.py` trains on a split of the searches and is graded only on searches it never saw).

The ranker's four structured features are the same dimensions the generated truth uses, so 73.8% shows the system extracts those facts and learns their weights from labelled outcomes. It is not a real-world accuracy figure; on a real firm, the labels are past placements and the weights are learned from those. No number goes in the README without that sentence beside it.

Full report: `docs/bench-reports/search-matching/bench-report.md`. Placement uplift is not claimed.
<!-- results:end -->

## A/B: single vector against four domains

Same generated world, same searches, same embedder and cross-encoder; only the scoring differs. Four arms: single vector and four domains, each with and without the re-rank. Time per search is one `rank` call (query embedding, scoring all candidates, and the re-rank when on), on CPU with the models on a shared server, so compare the columns with each other and not with another machine.

    rcl-generate-world --seed 20261208 --out world --ground-truth gt
    python -m recruiting_context_layer.matching.domain_bench --world world --ground-truth gt --out docs/bench-reports/domain-vectors --docs docs/matching.md

The generated searches carry location, pay and timing, so the wants domain has real text to search on; per-search weights still matter most on real recruiter searches, where wants are stated explicitly.

<!-- domain-results:start -->
### A/B result: single vector against four domains

Generated by the command above from `docs/bench-reports/domain-vectors/bench-report.json` (git sha `unknown`, 3000 candidates, 120 searches, embedder `BAAI/bge-small-en-v1.5`, re-ranker `cross-encoder/ms-marco-MiniLM-L-6-v2`).

| Metric | single vector, cosine only | single vector + re-rank | four domains, cosine only | four domains + re-rank |
|---|---|---|---|---|
| precision@10 | 1.4% | 1.5% | 1.2% | 1.6% |
| precision@25 | 1.6% | 1.5% | 2.1% | 1.8% |
| recall@10 | 1.2% | 1.5% | 0.8% | 1.5% |
| time per search (median, p90) | 57 ms, 62 ms | 2.57 s, 2.78 s | 166 ms, 177 ms | 2.41 s, 2.80 s |

Default: `single`. Full report: `docs/bench-reports/domain-vectors/bench-report.md`.
<!-- domain-results:end -->

### Recommendation

Keep the single vector as the default. Four domains lose on precision@10 without the re-rank (1.2% against 1.4%) and gain only 0.1 points with it (1.6% against 1.5% — better on 4 searches, worse on 3, equal on 113), which is inside what a different world seed could move. Precision@25 favours the domains in both settings (2.1% against 1.6% cosine only, 1.8% against 1.5% with the re-rank), but the default rule is precision@10, and four domains cost about three times as much per search before the re-rank (166 ms against 57 ms) and 615 s against 168 s to index. The world is no longer thin for this design: every one of the 3000 candidates has skills, experience, wants and evidence text, and the searches state location, pay and timing. The per-domain mode, per-search weights and the explanation fields ship behind `mode="domains"`; the question to re-run on real recruiter searches is whether weighting wants and evidence higher pays off where those searches do state them.

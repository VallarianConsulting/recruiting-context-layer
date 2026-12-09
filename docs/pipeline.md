# The automatic downstream pipeline

After a sync lands new raw records, everything downstream happens by itself: people are resolved, documents are
chunked and tagged, threads are extracted, chunks are embedded, candidate profiles are rebuilt and open searches are
re-scored. Nothing in this chain is run by hand, and running it again with no new data changes nothing.

Code: `src/recruiting_context_layer/pipeline/`. Dagster wiring: `pipeline/dagster_defs.py`.
Install: `pip install -e '.[db,extraction,identity,orchestration]'` (plus `lever` to run the Lever connector).

## The flow

```mermaid
flowchart TD
    L[Lever sync] --> RAW[(raw_records, identities,<br/>interactions, documents)]
    T[Transcript ingest] --> RAW
    RAW --> S1[1 identity<br/>resolve_new_identities]
    S1 -->|people, links, redirects,<br/>audit log, review queue| S2[2 chunks<br/>chunk_new_documents]
    S2 -->|person-tagged chunks| S3[3 extraction<br/>extract_changed_threads]
    S2 --> S4[4 embeddings<br/>embed_new_chunks]
    S3 -->|extractions rows| S5[5 profiles<br/>refresh_profiles]
    S4 --> S5
    S5 -->|person_profiles:<br/>text + 4 domain vectors| S6[6 rescore<br/>rescore_open_searches]
    S3 -.->|DbFactSource:<br/>hard-rule flags| S6
    S6 --> SC[(scores)]
```

| # | Stage | Function | Finds its work by | Writes |
|---|---|---|---|---|
| 1 | Identity | `resolve_new_identities` | identities with no person | `people`, `identities.person_id`, `person_redirects`, `audit_log`, `identity_review` |
| 2 | Chunks | `chunk_new_documents` | a document whose chunk signature changed | `chunks` (text, `person_ids`, `resolved`) |
| 3 | Extraction | `extract_changed_threads` | a (candidate, thread) whose chunk signature or model changed | `extractions` |
| 4 | Embeddings | `embed_new_chunks` | resolved chunks with a null embedding | `chunks.embedding` |
| 5 | Profiles | `refresh_profiles` | a candidate whose chunks, accepted facts, names or headlines changed | `person_profiles` |
| 6 | Re-score | `rescore_open_searches` | an open search whose inputs changed (itself, any profile, any extraction) | `scores` |

Every stage takes a database connection and returns a `StageResult` (`processed`, `skipped_reason`, `errors`,
`details`). `run_downstream(conn, since=None, ...)` runs all six in order, commits after each, and records a stage's
error without stopping the others, so a model outage never blocks embeddings. The next run picks up what failed.

## Why every stage is idempotent

Each unit of work has a **signature**, a hash of everything its output depends on, stored in `pipeline_state`
(migration `0013`). A stage redoes a unit only when its current signature differs from the stored one:

| Stage | The signature covers |
|---|---|
| chunks | document text, interaction subject, participants and date, and the person each party resolves to |
| extraction | the thread's chunk ids, text and people, and the extraction model name |
| profiles | the person's resolved chunks, accepted extraction rows, names and Lever headlines |
| re-score | the search and its company, and the count and newest timestamp of profiles and extractions |

Identity resolution needs no signature: it runs when some identity has no person and does nothing otherwise.
Embeddings need none: a chunk with an embedding is done, and rewriting a chunk with changed text clears its vector.
The results of an idempotent re-run are byte-identical (the end-to-end test compares every table before and after).
A thread whose model answer was refused after the retries is stored as `failed` and not paid for again until its
chunks change; a transient error (network, key) stores nothing and is retried on the next run.

## What each stage decides

**Identity.** Loads every live identity (deleted source records are tombstones and are skipped) and resolves them with
the M3 resolution: exact email, phone and LinkedIn rules, then Splink when there are enough records to train it
(`MIN_TRAINING_RECORDS`, 200) and rules only below that; the stage reports which it used. Lever records contribute every
email, phone and LinkedIn link kept in their landed payload (the identity row keeps only the first email), and a CoRecruit
speaker takes the email the export lists for their name, so a speaker links to a Lever candidate by exact email instead of
by name alone. `apply_resolution` keeps ids stable: the earliest person survives a merge, absorbed ids redirect for good,
splits mint new ids, every change is audited, middle-band pairs go to `identity_review`.

**Chunks.** `write_document_chunks` for each pending document. A speaker whose identity gains a person later makes the
document pending again, so unresolved chunks resolve themselves once identity catches up.

**Extraction.** Subjects are *candidates*: people with a Lever record (`CANDIDATE_SQL`). The identity step creates every
cluster as kind `candidate`, interviewers included, so the pipeline narrows to people the applicant tracking system
knows; pass `candidate_sql=` (a boolean expression over `people p`) when a firm's data differs. A thread is extracted for
each candidate who wrote at least one chunk of it (a transcript turn they spoke, an email they sent). The model client is
built only when a thread needs it.

**Embeddings.** `embed_pending_chunks`. Nothing pending means the model is never loaded. Without pgvector the stage is skipped,
with the reason.

**Profiles.** `build_profile` over the person's resolved chunks and the facts the database holds, stripped of names; the
single vector and the four domain vectors (skills, experience, wants, evidence) are written to `person_profiles`.
Profiles of merged-away or soft-deleted people are removed. Changing the embedder means clearing the `profile` rows of
`pipeline_state` (and `rescore`) so profiles are rebuilt with the new vectors; the stored model name is in `person_profiles.model`.

**Re-score.** For each open search the database finds the nearest profiles per domain (HNSW), the domain cosines are
blended with the search's weights, the hard rules flag candidates (won't relocate, above range) and sort flagged ones
lower, and the top `top_k` (default 25) are written to `scores`: `score` is the blended cosine x 100, and
`rationale` holds `rank` (the final order after the rules), the per-domain scores and a plain-words summary, the flags,
and the facts behind the score each with its chunk id. Candidates that fell out of the shortlist are removed; scores of
a search that has since been closed are kept.

## Matching reads extraction rows: `DbFactSource`

Matching reads a candidate's facts through the `FactSource` seam (`matching/rules.py`). `matching/facts.py` now holds two
implementations: the rule-based stand-in (`extract_facts` over text, used by the benchmark) and `DbFactSource`, which
reads the `extractions` table and is what the pipeline uses (`default_fact_source(conn)` returns it whenever a connection
is given).

| Extraction field | Matching fact |
|---|---|
| `current_title` | `title`, plus `seniority` from the title |
| `current_company` | `employer`, plus `industry` when the company is in `companies` |
| `location` | `location` |
| `relocation` `open` / `not_open` | `relocation`: "open to relocating" / "not relocating" |
| `compensation` | `compensation`, as "$294-330k base" (annualised if the period is not a year) |
| `skills` | `skills` |

Notice period, interest level and objections are stored but not used by matching. Rows in review (`queued`) and
`rejected` rows are left out unless `include_queued=True`: a fact nobody has accepted does not set a hard-rule flag.
For single-valued fields (title, company, location, relocation, compensation) the newest statement wins, by the date of
the chunk it cites. Each fact carries the chunk id of its first citation.

## How to run it

One call, from Python:

```python
import psycopg
from recruiting_context_layer.pipeline import run_downstream

with psycopg.connect(DATABASE_URL) as conn:
    result = run_downstream(conn)            # catch up on everything pending
    print(result.as_dict())                  # per stage: processed, skipped_reason, errors, details
```

With no arguments it uses bge-small for embeddings (`pip install sentence-transformers`; `RCL_EMBEDDER=stub` swaps in the
deterministic stub) and OpenRouter for extraction (`OPENROUTER_API_KEY`, `RCL_EXTRACTION_MODEL`, ...). Pass `embedder=` and
`llm=` (an instance or a zero-argument factory) to choose others, `stages=("chunks", "embeddings")` to run a subset, and
`since=<datetime>` to look only at documents that landed, or whose speakers were linked, at or after that time (chunk and
extraction stages). Run the pipeline as the `admin` database role (it writes people, chunks, extractions, profiles and
scores; `pipeline_state` is admin-write, recruiter-read, hidden from `agent_readonly`).

Under Dagster (`dagster dev -m recruiting_context_layer.orchestration`) the same stages are six assets in the `pipeline`
group, registered with the connector assets:

| Asset | Depends on | Stage |
|---|---|---|
| `identity_resolution` | `lever_landing`, `transcripts_landing` | 1 |
| `document_chunks` | `identity_resolution` | 2 |
| `thread_extractions` | `document_chunks` | 3 |
| `chunk_embeddings` | `document_chunks` | 4 |
| `person_profile_vectors` | `thread_extractions`, `chunk_embeddings` | 5 |
| `match_scores` | `person_profile_vectors` | 6 |

`pipeline_downstream_job` materializes the six. `pipeline_after_landing_sensor` starts it when either landing asset
materializes; `pipeline_downstream_hourly` (`15 * * * *`) is a catch-up for anything a run left behind. Both ship
**STOPPED**, like the connector schedules: turn them on under Automation. A stage with errors fails its asset (the
metadata lists them) and the next run retries those units. Resources: `postgres` (shared, `DATABASE_URL`), `embedder`
(`EmbedderResource`, `kind` = `stub` / `bge` / empty to follow `RCL_EMBEDDER`), `model` (`ModelResource`; subclass it and
override `client()` to supply another client).

## Tests

```bash
RCL_TEST_DATABASE_URL=postgresql://... python -m pytest -q tests/test_pipeline_*.py
```

- `test_pipeline_e2e_live.py`: a generated world (150 candidates, 40 interview transcripts) landed through the real
  Lever sync (against the in-process compatible server) and transcript ingest, then `run_downstream` with a stubbed
  model and the stub embedder. Asserts chunks with person ids, extraction rows, embeddings, profiles and a ranked match
  for a search; re-runs and asserts nothing changed (every table compared, and no model call); then lands a new note
  and asserts only that document is chunked and embedded.
- `test_pipeline_stages.py`: each stage alone on hand-made rows (what it does, that the second run does nothing, what
  makes it redo work, how it fails).
- `test_pipeline_facts.py`: `DbFactSource` (pure conversions; review states; newest wins; hard rules on database facts).
- `test_pipeline_dagster.py`: the assets, chain, STOPPED sensor and schedule, and the six assets run as a job twice.

The live tests skip, naming `RCL_TEST_DATABASE_URL`, when it is unset; the vector tests also skip where pgvector is absent.

## Not covered yet

- Gmail and Calendar connectors do not exist yet; the chunk and extraction stages already follow their contract
  (`threadId` on message records, participants keyed `<message id>:from`), so their data flows through without changes.
- Transcript speakers without an email (Zoom, Meet) link to candidates only through name evidence, which
  rarely reaches the merge threshold; applying approved review-queue pairs as merges is not part of this pipeline.
- Searches are read from the `searches` and `companies` tables; no connector fills them yet.

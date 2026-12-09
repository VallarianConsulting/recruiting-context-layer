# LLM structured extraction

Extraction turns a whole email thread or interview call into typed facts about one candidate. Each fact carries
the chunk id(s) it came from, a confidence and the quoted words that state it.

Code: `src/recruiting_context_layer/extraction/`. Grader and report: `scripts/eval_extraction.py`.
Install: `pip install -e '.[extraction,db]'`.

## Fields

`current_title`, `current_company`, `compensation` (amount min/max, currency, period), `notice_period` (amount,
unit), `location`, `relocation` (`open` / `not_open`), `interest_level` (`high` / `medium` / `low`), `objections`
(list), `skills` (list). A field that is not stated is null; the model is told never to infer it.

## How it runs

1. The thread is loaded whole (`store.load_thread`): every chunk with the same `thread_id`, in time order, each
   labelled with its author (the person's `id_code`) and marked SUBJECT or OTHER PERSON. The author comes from the
   resolved identity of the chunk (transcript speaker; email sender = the participant keyed `<message id>:from`).
   An author that cannot be resolved is never the subject.
2. One call to OpenRouter (`anthropic/claude-haiku-5.5`, temperature 0) with a JSON-schema response format. Chunk
   text is HTML-escaped inside the prompt, so text containing a chunk delimiter cannot forge or close a chunk; a
   chunk containing one is flagged suspicious and any fact citing it goes to review.
3. The answer is validated with pydantic. Malformed JSON, an unknown field, an out-of-range confidence, a missing
   or empty citation list, or a citation to a chunk that is not in the thread is refused: the call is retried
   (`max_retries`, default 1) and then raises `ExtractionError`. Nothing partial is stored.
4. Attribution guard: citations to chunks the subject did not write are removed; a fact left with no citation is
   dropped.
5. Review routing: a fact is queued (`extractions.review_state = 'queued'`) when its confidence is below the
   threshold (`RCL_EXTRACTION_REVIEW_THRESHOLD`, default 0.70), its evidence is empty or not found in the cited
   chunk, its value (text, list items, compensation or notice numbers) is not visible in the cited text, or it cites
   a suspicious chunk. Enum values (relocation, interest) are checked through the evidence quote only.

## Storage

The existing `extractions` table is used as is (no migration). One row per fact: `chunk_id` is the first citation,
`value` holds the typed value plus all citations, the evidence and the review reasons. `store.save_result` replaces
a person's unreviewed (`auto`, `queued`) rows for the thread's documents in one transaction; `approved` and
`rejected` rows are never touched. `store.review_queue` lists queued rows, lowest confidence first.
`agent_readonly` cannot insert (tested).

## Evaluation

    python scripts/eval_extraction.py --world <world dir> --ground-truth <ground-truth dir> --out docs/eval

Grades the 200 held-out labelled documents (`labels.jsonl`) and writes `docs/eval/extraction-report.md`: accuracy
per field (WEAK below 90%), per-candidate fact recall, facts attributed to the wrong person (must be 0), review
routing, token and cost totals. `--limit N` runs a small dry run; `--max-cost` (default 5 USD) stops a run at the
cap; per-document results are cached so a re-run does not pay twice. The model is read from
`RCL_EXTRACTION_MODEL`; the key from `OPENROUTER_API_KEY`.

In the evaluation, chunk authorship comes from `document_people.jsonl`, which plays the role identity resolution
plays in the database. Eval chunks are built with the repo's own chunkers. The generator's Zoom and CoRecruit files
are read directly (voice tags and `segments`) because their layout differs slightly from what the strict
importers accept.

## Tests

    python -m pytest -q tests/test_extraction_pure.py tests/test_extraction_live.py

The pure file stubs the model (no network). The live file needs `RCL_TEST_DATABASE_URL` and otherwise skips with
that reason named.

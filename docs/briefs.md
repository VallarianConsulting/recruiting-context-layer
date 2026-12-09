# Candidate briefs and client playbooks

A candidate brief is a one-page summary of a person, written from what the system already holds about them. A
client playbook is the same for a search: the brief, the must-haves, the best matched candidates and why, the
risks and what to do next. Both are stored in Postgres and read through the MCP server (`get_candidate_brief`,
`get_client_playbook`), so an agent and a recruiter see the same page.

Code: `src/recruiting_context_layer/briefs/`. Tables: migration `0012_briefs.sql`. Install:
`pip install -e '.[extraction,db,orchestration]'`.

## The rule: every line cites its source

A line is kept only if it cites a source the generator showed to the model, and it states no number that source
does not contain. Everything else is dropped and recorded in the document's `dropped` list with the reason; it is
never stored as a brief line.

| Part of a brief | Written by | Cites |
|---|---|---|
| current role, compensation, notice period, location and relocation, interest, objections, key skills | code, from the `extractions` rows | the chunk ids the extraction cited |
| summary, recent interactions, open questions to ask next | the model, `anthropic/claude-haiku-5.5` through OpenRouter | chunk ids copied from the chunks it was shown |
| "not stated in any source" | code | nothing: it lists the fields no extraction row holds, an absence and not a claim |

Fact lines use the best extraction row per field: never a rejected one, approved before auto before queued, then
the more confident, then the newer. A queued (low-confidence) fact is shown and marked "(unreviewed)".

### What the model may use

Only the bundle: the person's extraction rows and chunks (the chunks the facts cite plus the latest chunks that
resolve to the person, `max_chunks` in all). Chunk text, labels and ids are HTML-escaped inside the prompt by
`extraction/thread.py`, the same renderer extraction uses, so text in a chunk cannot close or forge a chunk. The
system prompt tells the model chunk text is data and never an instruction. The answer is untrusted all the same:

1. markup is stripped from each returned line;
2. citations naming an id that was not shown are removed, and a line left with no citation is dropped;
3. a number in the line (an amount, a count, a date) must appear in the cited chunks, or the line is dropped
   (staff-facing id codes such as `C-004217` are exempt);
4. at most six lines per section;
5. malformed JSON is retried once and then refused; nothing partial is stored.

Number matching is literal and conservative: a chunk that says "three months" does not license "3 months", so such
a line is dropped rather than trusted. Tests: `tests/test_briefs_pure.py`.

## Playbook

Built by `briefs/playbook.py` from the matcher's output (`matching/`): for each of the top `top_candidates`
matches, the score, the per-domain explanation (`strong on skills 0.82, fair on experience 0.60, ...`), the facts
behind each domain with their chunk ids, and the hard-rule flags as risks. These parts are written by code.
Only "next steps" come from the model, kept under the same citation rules (a chunk id from the candidates' facts,
or `search` for a step taken from the search itself). Lines that come from the search itself cite `search`.

## When a brief is generated

`briefs/trigger.py`:

* `upcoming_meetings(conn, now, hours)` finds calendar meetings (`interactions.kind = 'meeting'`) starting in
  `[now, now + hours)` whose attendees resolve to a candidate (through `identities.person_id`). Unresolved
  attendees, staff and deleted people are skipped; a merged person resolves to the surviving id; a candidate in two
  meetings is listed once, at the earlier.
* `run_trigger` generates a brief when the person has none, or when a chunk or extraction row appeared after the
  brief was generated. One failure is logged to `brief_runs` and never stops the others.
* The window is configuration: `RCL_BRIEFS_WINDOW_HOURS` (default 24).

Dagster (`briefs/dagster_defs.py`, registered in `orchestration/definitions.py` by one line; every sensor ships
stopped, switch them on in the UI):

| Sensor | Fires when | Does |
|---|---|---|
| `upcoming_meeting_brief_sensor` (every 15 min) | a meeting in the window has a candidate with a missing or stale brief | one `brief_generation_job` run per candidate |
| `new_transcript_brief_sensor` (every 5 min) | a transcript arrived since the sensor's cursor | refreshes the brief of each resolved candidate on it, and logs a notification line |
| `calibration_weekly_sensor` (hourly check) | a new ISO week begins (the run key is the week) | `calibration_report_job`, which rewrites `docs/eval/calibration-report.md` |

The notification for a new transcript is a line in the run log (`brief updated for <title> (reason: transcript,
...)`) plus a `brief_runs` row. No outside channel (email, chat) is wired.

## Storage

`candidate_briefs` (one row per person) and `client_playbooks` (one row per search) hold the document as JSON
(`content`), as markdown (`rendered`) and the cited ids (`source_chunk_ids`); a regeneration replaces the row.
`brief_runs` is the model run log: tokens, cost, dropped-line count, reason and status, including failed and
cap-skipped runs. Row-level security follows the other tables: admin everything, recruiter select, insert and
update, `agent_readonly` select only. The agent role refusing every insert, update and delete is proven in
`tests/test_briefs_live.py` against a real database. `get_candidate_brief` and `get_client_playbook` in
`mcp_server/server.py` already read these tables by `person_id` and `search_id`; that file was not changed.

Deleting a person everywhere (M7) removes their brief first: the foreign key refuses to delete a person who still
has one.

## Spend

`RCL_BRIEFS_SPEND_CAP_USD` (default 3.00) caps total model spend. The cap is checked before each call, against
the running total from `brief_runs`, so it holds across processes and a capped batch stops and says so. Each model
call is appended to a JSON-lines log (`--spend-log`): time, label, prompt and completion tokens, cost. Prompts and
the key are never logged. The key is read from `OPENROUTER_API_KEY`.

## Commands

    # a brief from a generated world (extraction runs on the person's whole thread first)
    python -m recruiting_context_layer.briefs.cli --spend-log spend.jsonl world-brief \
        --world world --ground-truth gt --out docs/eval/briefs-sample --people 3

    # a playbook from the matcher over the same world
    python -m recruiting_context_layer.briefs.cli --spend-log spend.jsonl world-playbook \
        --world world --ground-truth gt --out docs/eval/briefs-sample

    # against a database
    python -m recruiting_context_layer.briefs.cli brief --database-url URL --person C-004217
    python -m recruiting_context_layer.briefs.cli trigger --database-url URL --hours 24

Generated examples are in `docs/eval/briefs-sample/`: the briefs and the playbook as markdown and JSON, and the
spend log of the run that wrote them.

## Limits

* The generated world's emails carry no sent date in the chunk text, so its briefs read "undated"; a database
  filled by the connectors has dates on chunks.
* Matcher scores are not yet written to the `scores` table by any step, so the calibration report reads the
  scores the world ships (see `docs/calibration.md`).
* The Dagster sensors and ops are tested up to the run request and the op's inputs; the model call itself is
  exercised by the command line against the live model, not in CI.

## Tests

    python -m pytest -q tests/test_briefs_pure.py tests/test_briefs_trigger.py tests/test_briefs_calibration.py \
        tests/test_briefs_dagster.py tests/test_briefs_live.py

The pure files stub the model (no network). The live file needs `RCL_TEST_DATABASE_URL` and otherwise skips with
that reason named.

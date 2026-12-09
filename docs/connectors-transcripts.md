# Transcript connector

`recruiting_context_layer.connectors.transcripts.ingest_dir(path, dsn)` reads a directory of transcript
exports (Zoom VTT, Meet entries JSON, CoRecruit JSON; see `docs/transcript-importers.md`) and lands them in
the M2 landing zone (migration 0007), then the normalized tables. Requires the `db` extra
(`pip install -e '.[db]'`). It is a function, not a service; scheduling is a separate step.

## Per file, one transaction
1. `raw_records`: `source` = detected vendor (`zoom`, `meet`, `corecruit`), `record_type` = `transcript`,
   `source_record_id` = the importer's `transcript_id`. Payload: `{filename, format, text, occurred_at,
   occurred_at_source}` (`text` is the file untouched); `payload_hash` = sha256 of the file bytes.
2. `interactions`: one row, `kind='transcript'`, `subject` = transcript id, `participants` = sorted distinct
   speakers.
3. `documents`: one row, `format='json'`, `content` = the normalized turns as a JSON array
   (`turn_index, speaker, start, end, text`). JSON keeps start/end and the speaker attribution so M5 can chunk
   by speaker turn; chunking is not done here.
4. `identities`: one `transcript_speaker` row per distinct non-null speaker
   (`source_record_id = "<transcript_id>#<speaker>"`). No `people` rows, no matching (M3).
5. The bookmark, in the same transaction (below).

All writes are upserts on the existing unique keys, so a changed file updates in place.

## Meeting time (`occurred_at`)
The importers return offsets, not wall time. The time is taken from, in order:
1. a sidecar `<file>.meta.json` containing `{"occurred_at": "<ISO 8601 with time zone>"}`;
2. else the file's mtime (UTC).

The choice is stored in the raw payload as `occurred_at_source` (`sidecar` or `mtime`). A sidecar without a
time zone or with bad JSON dead-letters the file. No date is invented.

## Bookmark
`sync_state.cursor` for each source holds a JSON manifest `{relative path: {fingerprint, record_id}}`.
The fingerprint is sha256 over the file bytes and the sidecar bytes (mtime is not part of it, so touching a
file does not re-ingest it). An unchanged file is skipped with no writes, so a second run changes nothing.
The manifest moves in the same transaction as the data, so a crash between files leaves a state that a
re-run completes (tested by injecting an exception after file k).

## Removed files
A path in the manifest that is no longer on disk: `raw_records.deleted_at` is set (the row is kept). The
normalized `documents` and `interactions` tables have no `deleted_at` column, so those two rows are deleted
(chunks and extractions cascade from the document). Speaker identities are kept. Putting the file back
re-ingests it and clears `deleted_at`.

## Bad files
A file that fails (`TranscriptError` with `file:line`, unknown format, bad sidecar, or a transcript id already
taken by another path) goes to `dead_letter` (`source_record_id` = relative path, payload has the sha256, `error`
= the message). The other files still land and the bad file's bookmark is not advanced. An unchanged bad file is
recorded once, not on every run; when the file is fixed and ingested, its dead letters get `resolved_at`.

## Errors that stop the run before any write
`IngestError` for a directory that does not exist, or a database that cannot be reached.

## Tests
`tests/test_transcript_ingest_live.py` (needs `RCL_TEST_DATABASE_URL`, scratch database per test) and
`tests/test_transcript_ingest_offline.py`.

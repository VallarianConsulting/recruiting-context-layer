# Lever connector

Reads a Lever-API-compatible server (the local one in `lever_compat/`, or Lever's own sandbox) into the
landing zone (`raw_records`, `sync_state`, `dead_letter`, migration 0007) and then into the normalized
tables. It creates no `people` rows and does no identity matching; that is the identity-resolution step.

```bash
pip install -e '.[db,lever]'
export LEVER_BASE_URL=http://127.0.0.1:8765/v1 LEVER_API_KEY=local-key DATABASE_URL=postgresql://...
python -m recruiting_context_layer.connectors.lever --page-size 100 --reconcile
```

Moving to Lever's sandbox changes `LEVER_BASE_URL` (`https://api.lever.co/v1`) and `LEVER_API_KEY` only.
Exit codes: 0 done, 2 configuration/auth/unreachable error (message on stderr), 3 rate-limited and stopped.

## What lands where

| Source | `raw_records.record_type` / `source_record_id` | Normalized |
|---|---|---|
| opportunity | `opportunity` / opportunity id | `identities` (source `lever`, kind `candidate_record`: email, phone, LinkedIn link, name; `raw` = the opportunity) |
| note | `note` / `<opportunity id>/<note id>` | `interactions` (kind `call_note`) and `documents` (format `plain`, the note text) |

Every raw row carries `payload_hash` (sha256 of the canonical JSON). A fetch whose hash is unchanged
writes nothing: not the raw row, not the normalized rows. Normalized rows are upserted on their unique
`(source, source_record_id)` keys, so a replay cannot duplicate.

## Backfill, incremental, resume

One algorithm covers all three. The opportunity list is ordered by creation time, not by `updatedAt`, so
a watermark advanced part-way through a listing could skip records. Therefore:

- Each page (opportunities, their notes, the normalized rows, and the cursor) commits in one transaction.
  `sync_state.cursor` (JSON: next page token, the `updated_at_start` used, the max `updatedAt` seen, the run start)
  moves with the page. A crash (tested with SIGKILL) resumes from the cursor.
- `sync_state.watermark` moves in the transaction of the last page of the listing, to
  `max(previous watermark, min(max updatedAt seen, run start - 60 s))`. The 60 s allowance covers an edit that lands on an
  already-read record while the run is in flight; the cost is re-reading a few records that are then no-ops by hash.
- No watermark means backfill (no `updated_at_start`). Otherwise the list is asked for
  `updated_at_start=<watermark>`. The list is always requested with `confidentiality=all`; Lever's default
  would silently omit confidential opportunities.
- Notes are re-listed for every opportunity returned. A note gone at the source gets `deleted_at` and its
  interaction/document is removed.

## Deletes

`/opportunities/deleted` is read when a listing ends. For an opportunity that is live in `raw_records`:
its `deleted_at` (and its notes') is set from Lever's `deletedAt`; the normalized notes (interactions and
documents) are removed; the `identities` row is kept as a tombstone with email, phone, LinkedIn link and
name cleared and `raw = {"deleted": true, "deletedAt": ...}`. Kept rather than removed so M3 links to it
stay valid; cleared because a deleted candidate's contact details must not stay searchable.
The untouched payload stays in `raw_records` (the landing contract is soft delete); purging it is a policy decision not made here.

## Rate limits and failures

- 429: sleep `Retry-After` (injectable `sleeper`), up to 5 attempts per request, then a `dead_letter` row and a
  clean stop (`status="rate_limited"`). Pages already committed stay; the watermark is not advanced; the next run resumes.
- A record that fails to normalize (bad timestamp, no id) goes to `dead_letter` (one unresolved row per record,
  `attempts` counted); its raw copy still lands and the rest of the page proceeds. A later run retries it and resolves the row.
- Wrong API key: `LeverAuthError`, nothing written, bookmark untouched. Server unreachable: `LeverUnavailable`, nothing written.

## Reconciliation

`reconcile(conn, client)` returns, per record type, the count the source reports, the count of non-deleted
`raw_records`, and whether they match. `--reconcile` prints it after a run.

## Tests

```bash
RCL_TEST_DATABASE_URL=postgresql://... python -m pytest -q tests/test_lever_sync_live.py tests/test_lever_sync_kill.py
```

`test_lever_sync_kill.py` runs the real server and a real sync process, SIGKILLs the sync mid-backfill,
re-runs it, and compares the result with a clean run into a second database (same rows and hashes, zero duplicates).

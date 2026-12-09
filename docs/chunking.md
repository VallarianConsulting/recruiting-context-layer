# Chunking that never blurs candidates

Chunking turns landed `documents` into `chunks`, each tagged with who it is about before anything is indexed.
Extraction (M4) and embeddings (M5) read these chunks; neither is part of this step. Requires the `db` extra.

## Rules (what makes a chunk)

| Document | Interaction kind | Chunk |
|---|---|---|
| One email message (plain text; sender and recipients in `interactions.participants`) | `email` | exactly one chunk per message, prefixed `Subject: ...`. Messages are never split or merged. A very long message stays whole; its size is recorded in `token_count`. A blank body yields no chunk. |
| Transcript (`format='json'`, array of turns, see `docs/connectors-transcripts.md`) | `transcript` | one chunk per speaker turn, text `Speaker: turn text`, `speaker` column set. Consecutive turns by one speaker stay separate. Blank turns are skipped. A turn with no speaker is kept and never resolves. |
| Lever note | `call_note` | exactly one chunk per note. |

`token_count` is `ceil(len(text) / 4)` (`chunking.estimate_tokens`): an approximation for batching, with no
tokenizer dependency.

## Tags (migration 0008)

`chunks` gains `source`, `thread_id`, `occurred_at`, `search_id`, `speaker`, `person_ids uuid[]` (GIN indexed) and
`resolved boolean`. The row is tagged from its interaction: `source` and `search_id` as stored, `occurred_at` from the
interaction, and `thread_id`:

- transcript: the transcript id;
- Lever note: the opportunity id (the part of `<opportunity id>/<note id>` before the slash);
- email: `payload.threadId` of the `raw_records` row (`record_type='message'`) when present, else the message id
  (a lone message is its own thread). This is the contract the future Gmail connector has to meet.

`person_ids` come only from `identities.person_id` for that chunk's parties: the transcript speaker identity
`<transcript_id>#<speaker>`, or the interaction's `participants` entries (`{source, source_record_id}`). A party
whose identity has no `person_id` (M3 has not resolved it) or no identity row contributes nothing, and the chunk gets
`resolved=false`. `resolved` is true only when every party of the chunk maps to a person and none is unattributed.
Nothing is ever guessed. A transcript chunk has one speaker, so it carries at most one person id; an email or note chunk
carries the people on that one message.

RLS is unchanged: `chunks` policies are in 0003 and `agent_readonly` stays select-only (0008 adds no policy and no
grant; a static test and a live test check both).

## Writing

`write_document_chunks(conn, document_id)` (one transaction) upserts on `(document_id, seq)` and removes seqs past the
new end, so a re-run produces the same rows and ids. When the `embedding` column from 0005 exists, a chunk whose text
changed has its embedding cleared. Re-run it for a document after M3 resolves its identities to pick up the new
`person_ids` and `resolved`. Deleting the document cascades its chunks.

## Person search

`chunks_for_person(conn, person_id, search_id=None, limit=None)` filters on `person_ids @> array[person_id]` and
`resolved`. Unresolved chunks are excluded from person search until M3 resolves them. A soft-deleted person returns nothing.

## Tests

```
RCL_TEST_DATABASE_URL=postgresql://... python -m pytest -q tests/test_chunking_pure.py tests/test_chunking_live.py
```

The live file contains the no-blur proof (two candidates in one transcript: no chunk carries both ids, and person
search for one returns none of the other's turns) and the OFF state (`agent_readonly` cannot insert or update chunks).

# Backup and restore — runbook

The context-layer database is the firm's memory: every person, conversation,
embedding and score the system holds. This runbook is the proof that the memory
survives a backup: a script dumps the database, restores it into a throwaway
Postgres database, and compares the two.

## What the check does

`scripts/backup_restore.py` runs five steps:

1. **Source.** Either an existing RCL database (`--source-dsn`) or a throwaway
   one it seeds itself: a small generated world landed through the real
   connectors, then the full downstream pipeline (identity resolution with
   Splink, chunking, extraction, embeddings, profiles, re-scoring).
2. **Dump.** `pg_dump --format=custom --no-owner --no-privileges` — schema,
   data, pgvector vectors and all, in one portable file.
3. **Restore.** `pg_restore --exit-on-error` into a freshly created throwaway
   database on the target server (any server: `--target-server-dsn`).
4. **Compare — row counts.** Every user table in the public schema, counted on
   both sides. A missing or miscounted table is a mismatch.
5. **Compare — one search.** The product retrieval path (`hybrid_search`:
   pgvector cosine + full-text, fused with RRF) runs the same query against
   both databases. The query is derived deterministically from the oldest
   resolved chunk's own words, so it always has something to find. The two
   result sets must be identical; both search timings are recorded.

The check exits non-zero on ANY difference. Result sets are compared as sets,
not sequences: the vector leg rides an approximate HNSW index, whose tie order
can differ between two physical copies of identical data — order is not what a
backup check proves.

## Running it

Needs the `pg_dump`/`pg_restore` binaries and the server extras
(`db`, `extraction`, `identity`, `orchestration`) for the seeding path.

```bash
# Self-contained: seeds a throwaway source, backs it up, restores, compares, cleans up.
python scripts/backup_restore.py --server-dsn postgresql://user:pw@host/db

# A real database instead of a seeded one:
python scripts/backup_restore.py --source-dsn postgresql://user:pw@host/rcl \
    --target-server-dsn postgresql://user:pw@host/other

# The red proof: restore, drop one table from the copy, and the compare must fail.
python scripts/backup_restore.py --server-dsn ... --break-table chunks

# Keep the databases and the dump file for inspection:
python scripts/backup_restore.py --server-dsn ... --keep
```

## Measured numbers

Run on the test database server (Postgres 17, pgvector), seed 20261208,
150-candidate world, full pipeline, stub embedder (deterministic; the check's
own query path uses the same embedder on both sides):

| Step | Measured |
|---|---|
| Seeded source | 21 tables populated — people 154, identities 230, documents 55, chunks 255 (all embedded), extractions 78, profiles 46, scores 150, searches 6, audit log 154 |
| Dump | 270,143 bytes in 0.09 s |
| Restore | 0.38 s |
| Row counts | 21 of 21 tables identical |
| Search query | `Spoke briefly; wants to hear about` (derived from the oldest resolved chunk) |
| Search results | 10 hits on each side, result sets identical |
| Search timings | source 5.7 ms / restored 5.5 ms |
| Verdict | exit 0 — MATCH |

## The red side, proven

A backup that restores silently is not a backup. The same run with
`--break-table chunks` (the `chunks` table — text, tags and embeddings —
dropped from the restored copy after the restore) must fail, and it does:

```
broke the copy: dropped chunks (red proof)
  chunks                       source=      255  restored=  MISSING  MISMATCH
  ...
  source:   10 hits in 5.8 ms
  restored: 1 hits in 0.0 ms
  result sets identical: False
  first difference:
    source:   09b9843c-... 'Spoke briefly; wants to hear about senior roles.'
    restored: error 'UndefinedTable: relation "chunks" does not exist ...'
VERDICT: MISMATCH — see above        (exit code 1)
```

Exit code 1. Both checks caught it independently: the row-count comparison
reports `chunks source=255 restored=MISSING MISMATCH`, and the search against
the broken copy fails outright (`relation "chunks" does not exist`), which the
compare records as a difference rather than ignoring.

## Caveats

- This proves schema, data and embeddings came back byte-identical where it
  checks, and that the product search answers the same on the copy. It does
  not prove a full byte-for-byte database comparison; row counts plus one
  search is the specified proof.
- The seeding path uses the deterministic stub embedder so the check needs no
  model download and gives stable numbers. Against a real database embedded
  with the shipped bge model, pass `--real-embedder` to run the search query
  through it; the comparison logic is unchanged.
- Timings are one measurement on the check machine, not a benchmark.

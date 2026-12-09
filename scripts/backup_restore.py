#!/usr/bin/env python3
"""Backup + restore check for the context-layer database (M7).

Dumps a populated RCL database (schema, pgvector data and all) with
``pg_dump``, restores it into a throwaway database with ``pg_restore``, and
proves the copy matches the original:

  1. per-table row counts, source vs restored copy;
  2. one hybrid search (the product retrieval path) answered against both,
     with the two result sets required to be identical and both timings
     recorded.

Run it with no source and it seeds a throwaway source database first (a small
generated world landed through the real connectors, the full pipeline with the
stub embedder and the rule-based stand-in model) — the whole check is then
self-contained and repeatable. Point ``--source-dsn`` at a real database to
check a real backup instead.

The check fails (exit 1) on ANY difference: a missing or miscounted table, or
a search whose result sets differ. ``--break-table NAME`` drops a table from
the restored copy before comparing, which is how the red side of this check is
proved: the compare must exit non-zero.

Needs the ``pg_dump``/``pg_restore`` binaries and the db/extraction/identity/
orchestration extras (the seeding path uses the real connectors and Splink).

Usage:
    python scripts/backup_restore.py --server-dsn postgresql://user:pw@host/db
        [--target-server-dsn postgresql://...]   # throwaway target server (default: same)
        [--source-dsn postgresql://user:pw@host/db]  # existing RCL db (default: seeded)
        [--break-table chunks]                   # red proof: drop a table from the copy
        [--real-embedder]                        # query with bge instead of the stub
        [--keep]                                 # keep source/target databases + dump
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "src"))
sys.path.insert(0, str(REPO_ROOT))

import psycopg  # noqa: E402

from recruiting_context_layer.search import MODEL_DIM, StubEmbedder  # noqa: E402
from recruiting_context_layer.search.db import hybrid_search  # noqa: E402

USER_TABLES_SQL = (
    "select table_name from information_schema.tables "
    "where table_schema = 'public' and table_type = 'BASE TABLE' order by table_name"
)


def fail(msg: str) -> None:
    print(f"FAIL: {msg}", flush=True)


def run(cmd: list[str]) -> None:
    """Run a command, failing loudly with its output."""
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        fail(f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stderr[-2000:]}")
        sys.exit(1)


def server_part(dsn: str) -> str:
    """The DSN with its database name replaced by ``postgres`` (userinfo and query
    parameters kept), for connecting to the server itself rather than one database."""
    scheme, rest = dsn.split("://", 1)
    head, sep, tail = rest.rpartition("/")
    if not sep:
        return dsn
    db, qmark, query = tail.partition("?")
    suffix = f"?{query}" if qmark else ""
    return f"{scheme}://{head}/postgres{suffix}"


def db_name(dsn: str) -> str:
    """The database part of a DSN."""
    return dsn.rsplit("/", 1)[1].split("?")[0]


def seed_source(server_dsn: str) -> str:
    """A small generated world, landed through the real connectors, with the full pipeline run.
    Returns its DSN. The database is dropped again unless --keep."""
    import logging

    logging.getLogger("splink").setLevel(logging.ERROR)  # the pipeline trains Splink; keep the check readable

    from recruiting_context_layer.pipeline import run_downstream
    from tests.test_pipeline_world import RuleLLM, build_world, land, scratch_db, seed_searches

    name, dsn = scratch_db(server_dsn, f"backup_{os.getpid()}")
    with tempfile.TemporaryDirectory() as tmp:
        world = build_world(Path(tmp))
        land(dsn, world)
        with psycopg.connect(dsn) as conn:
            seed_searches(conn, world)
        with psycopg.connect(dsn) as conn:
            result = run_downstream(conn, embedder=StubEmbedder(dim=MODEL_DIM), llm=RuleLLM())
    if not result.ok:
        fail(f"seeding pipeline did not complete cleanly: {result.errors}")
        sys.exit(1)
    with psycopg.connect(dsn, autocommit=True) as conn:
        counts = {t: conn.execute(f'select count(*) from "{t}"').fetchone()[0]
                  for t in (r[0] for r in conn.execute(USER_TABLES_SQL))}
    print(f"seeded source database {name}: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())), flush=True)
    return dsn


def table_counts(dsn: str) -> dict[str, int | str]:
    out: dict[str, int | str] = {}
    with psycopg.connect(dsn, autocommit=True) as conn:
        for (table,) in conn.execute(USER_TABLES_SQL):
            try:
                out[table] = conn.execute(f'select count(*) from "{table}"').fetchone()[0]
            except psycopg.Error:
                out[table] = "MISSING"
    return out


def pick_query(dsn: str) -> tuple[str, str]:
    """A deterministic query taken from the oldest resolved chunk's own words, so the
    search is guaranteed to have something to find."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        row = conn.execute(
            "select content from chunks where resolved order by occurred_at nulls last, id limit 1"
        ).fetchone()
    if row is None:
        fail("no resolved chunks to derive a search query from")
        sys.exit(1)
    words = [w for w in row[0].split() if any(c.isalnum() for c in w)][:6]
    return " ".join(words)


def search_once(dsn: str, query: str, embedder, limit: int = 10):
    """Run the product hybrid search against one database; returns (ids_and_texts, seconds)."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        started = time.perf_counter()
        hits = hybrid_search(conn, embedder, query, limit=limit)
        elapsed = time.perf_counter() - started
    return [(h.chunk_id, h.text) for h in hits], elapsed


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--server-dsn", default=os.environ.get("RCL_TEST_DATABASE_URL", ""),
                    help="server DSN used to create the throwaway databases "
                         "(default: RCL_TEST_DATABASE_URL)")
    ap.add_argument("--source-dsn", default="",
                    help="an existing RCL database to back up (default: seed a throwaway one)")
    ap.add_argument("--target-server-dsn", default="",
                    help="server for the throwaway restore target (default: the source's server)")
    ap.add_argument("--break-table", default="",
                    help="red proof: drop this table from the restored copy before comparing")
    ap.add_argument("--real-embedder", action="store_true",
                    help="run the search with the shipped bge embedder instead of the deterministic stub")
    ap.add_argument("--keep", action="store_true", help="keep the databases and the dump file")
    args = ap.parse_args()
    if not args.server_dsn and not args.source_dsn:
        ap.error("no DSN: pass --server-dsn or --source-dsn (or set RCL_TEST_DATABASE_URL)")

    # 1. Source: seeded throwaway, or the database that was pointed at.
    seeded = not args.source_dsn
    if seeded:
        source_dsn = seed_source(args.server_dsn)
    else:
        source_dsn = args.source_dsn
    target_server = args.target_server_dsn or server_part(source_dsn)

    # 2. Dump (schema + data, custom format; no owner/privilege noise).
    dump_path = Path(tempfile.mkdtemp(prefix="rcl-backup-")) / "rcl.dump"
    print(f"dumping {source_dsn} ...", flush=True)
    started = time.perf_counter()
    run(["pg_dump", "--format=custom", "--no-owner", "--no-privileges",
         "--file", str(dump_path), source_dsn])
    dump_seconds = time.perf_counter() - started
    dump_bytes = dump_path.stat().st_size
    print(f"dump ok: {dump_bytes:,} bytes in {dump_seconds:.2f}s", flush=True)

    # 3. Restore into a throwaway database on the target server.
    target_name = f"rcl_restore_check_{os.getpid()}"
    target_dsn = f"{server_part(target_server).rsplit('/', 1)[0]}/{target_name}"
    with psycopg.connect(server_part(target_server), autocommit=True) as conn:
        conn.execute(f'drop database if exists "{target_name}" with (force)')
        conn.execute(f'create database "{target_name}"')
    print(f"restoring into {target_name} ...", flush=True)
    started = time.perf_counter()
    run(["pg_restore", "--no-owner", "--no-privileges", "--exit-on-error",
          "--dbname", target_dsn, str(dump_path)])
    restore_seconds = time.perf_counter() - started
    print(f"restore ok in {restore_seconds:.2f}s", flush=True)

    # 4. Red proof hook: break the copy before comparing.
    if args.break_table:
        with psycopg.connect(target_dsn, autocommit=True) as conn:
            conn.execute(f'drop table if exists "{args.break_table}" cascade')
        print(f"broke the copy: dropped {args.break_table} (red proof)", flush=True)

    # 5. Compare: per-table row counts, then one search against both.
    ok = True
    src_counts = table_counts(source_dsn)
    tgt_counts = table_counts(target_dsn)
    print(f"\nper-table row counts ({len(src_counts)} tables):", flush=True)
    for table in sorted(src_counts):
        s, t = src_counts[table], tgt_counts.get(table, "MISSING")
        mark = "ok" if s == t else "MISMATCH"
        if s != t:
            ok = False
        print(f"  {table:<28} source={s!s:>9}  restored={t!s:>9}  {mark}", flush=True)

    embedder = StubEmbedder(dim=MODEL_DIM)
    if args.real_embedder:
        from recruiting_context_layer.search import SentenceTransformerEmbedder
        embedder = SentenceTransformerEmbedder()
    query = pick_query(source_dsn)
    print(f"\nsearch query (derived from the oldest resolved chunk): {query!r}", flush=True)
    src_hits, src_seconds = search_once(source_dsn, query, embedder)
    try:
        tgt_hits, tgt_seconds = search_once(target_dsn, query, embedder)
    except psycopg.Error as exc:
        tgt_hits, tgt_seconds = [("error", f"{type(exc).__name__}: {exc}")], 0.0
    # Compared as SETS: the vector leg rides an approximate HNSW index, whose
    # tie order can differ between two physical copies of identical data.
    # Same answer = same hits; order is not what a backup check proves.
    same = sorted(src_hits) == sorted(tgt_hits)
    ok = ok and same
    print(f"  source:   {len(src_hits)} hits in {src_seconds * 1000:.1f} ms", flush=True)
    print(f"  restored: {len(tgt_hits)} hits in {tgt_seconds * 1000:.1f} ms", flush=True)
    print(f"  result sets identical: {same}", flush=True)
    if not same:
        for (sid, stext), (tid, ttext) in zip(sorted(src_hits), sorted(tgt_hits)):
            if (sid, stext) != (tid, ttext):
                print(f"  first difference:\n    source:   {sid} {stext[:60]!r}\n    restored: {tid} {ttext[:60]!r}", flush=True)
                break

    # 6. Clean up.
    if not args.keep:
        with psycopg.connect(server_part(target_server), autocommit=True) as conn:
            conn.execute(f'drop database if exists "{target_name}" with (force)')
        if seeded:
            with psycopg.connect(server_part(source_dsn), autocommit=True) as conn:
                conn.execute(f'drop database if exists "{db_name(source_dsn)}" with (force)')
        dump_path.unlink(missing_ok=True)
        try:
            dump_path.parent.rmdir()  # missing_ok does not exist on Path.rmdir until 3.14
        except OSError:
            pass

    print(f"\ndump: {dump_bytes:,} bytes in {dump_seconds:.2f}s; restore in {restore_seconds:.2f}s; "
          f"search source {src_seconds * 1000:.1f} ms, restored {tgt_seconds * 1000:.1f} ms", flush=True)
    verdict = "MATCH — the restored copy is identical where it was checked" if ok else "MISMATCH — see above"
    print(f"VERDICT: {verdict}", flush=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

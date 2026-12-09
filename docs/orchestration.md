# Orchestration (Dagster)

`recruiting_context_layer.orchestration` is a Dagster `Definitions` module that runs the two connectors on a
schedule and shows, per source, whether the data is fresh. It calls the connector entry points
(`connectors.lever.run_sync` / `reconcile`, `connectors.transcripts.ingest_dir`); it contains no sync logic.

```bash
pip install -e '.[db,lever,orchestration]'
export DATABASE_URL=postgresql://...  LEVER_BASE_URL=http://127.0.0.1:8765/v1  LEVER_API_KEY=local-key
export TRANSCRIPTS_DIR=/path/to/transcript/drop
export DAGSTER_HOME=$HOME/dagster_home && mkdir -p "$DAGSTER_HOME"   # keeps run history across restarts
dagster dev -m recruiting_context_layer.orchestration                # UI on http://127.0.0.1:3000
dagster definitions validate -m recruiting_context_layer.orchestration
```

`dagster dev -m <module>` is the form the Dagster CLI reference documents for loading a module's top-level
`Definitions`; `[tool.dagster] module_name` in `pyproject.toml` is documented for `dg` component discovery, not for
`dagster dev`, so this repo does not set it. `dagster dev` starts the webserver and the daemon; schedules and
freshness evaluation both need the daemon.

Moving to Lever's sandbox changes `LEVER_BASE_URL` and `LEVER_API_KEY` only.

## Resources (`orchestration/resources.py`)

| Resource | Setting (field, then environment variable) |
|---|---|
| `postgres` | `dsn`, else `DATABASE_URL` |
| `lever` | `base_url` / `api_key`, else `LEVER_BASE_URL` / `LEVER_API_KEY` |
| `transcripts` | `directory`, else `TRANSCRIPTS_DIR` |

Each validates in `setup_for_execution`, so a run missing a setting fails when the resource initialises, before
any sync step, with `ConfigurationError: <what> is not configured: set the environment variable <NAME>`.

## Assets (`orchestration/assets.py`)

| Asset | Runs | Materialization metadata |
|---|---|---|
| `lever_landing` | `run_sync` (backfill on the first run, incremental after, resumes an interrupted run) | `status`, `pages`, `opportunities`, `notes`, `records_written`, `dead_letters`, `deleted`, `watermark` |
| `lever_reconciliation` (depends on `lever_landing`) | `reconcile` | `<type>_source` and `<type>_landed` for `opportunity` and `note`; asset check `counts_match_source` (ERROR when any type differs) |
| `transcripts_landing` | `ingest_dir(TRANSCRIPTS_DIR, DATABASE_URL)` | `files_ingested`, `files_skipped`, `files_dead_lettered`, `files_removed`, `dead_lettered_paths` |

A Lever run that stops on rate limiting (`status="rate_limited"`; pages already committed stay, the next run
resumes) is raised as a failed step, not a materialization, so a partial run never counts as fresh. Transcript
files that dead-letter are recorded in `dead_letter` by the connector and reported in the metadata; the run itself succeeds.

## Schedules (`orchestration/definitions.py`)

All three are defined with `default_status=STOPPED` (turn them on in the UI under Automation, or change the default),
in UTC.

| Schedule | Cron | Job |
|---|---|---|
| `lever_incremental_every_15_min` | `*/15 * * * *` | `lever_sync_job` (`lever_landing`) |
| `transcripts_every_30_min` | `*/30 * * * *` | `transcripts_ingest_job` (`transcripts_landing`) |
| `lever_reconciliation_nightly` | `0 2 * * *` | `lever_reconciliation_job` (`lever_reconciliation`) |

The assets are not partitioned, so these are plain `ScheduleDefinition`s over `define_asset_job`, not
`build_schedule_from_partitioned_job`.

## Freshness

Mechanism: `FreshnessPolicy.time_window` on the asset. Dagster's docs say freshness policies superseded freshness
checks (`build_last_update_freshness_checks` and its sensor) from 1.12, with no sensor needed; the daemon evaluates the
state and the UI shows it per asset (PASS, WARN, FAIL, UNKNOWN before the first materialization).

| Asset | SLA (FAIL after) | WARN after |
|---|---|---|
| `lever_landing` | 1 hour | 30 minutes (two missed ticks) |
| `transcripts_landing` | 2 hours | 1 hour |
| `lever_reconciliation` | 26 hours | none |

The values are the `*_FRESHNESS` constants at the top of `assets.py`.

## Retries and overlap

`lever_landing` and `transcripts_landing` carry `RetryPolicy(max_retries=3, delay=30, backoff=EXPONENTIAL, jitter=PLUS_MINUS)`
for crashes; 429s are handled inside the Lever connector. Both sit in a concurrency pool (`rcl_lever_sync`,
`rcl_transcripts_ingest`). Dagster leaves an unconfigured pool unlimited, so to forbid overlapping runs set a limit of 1:
`dagster instance concurrency set rcl_lever_sync 1` (and the same for `rcl_transcripts_ingest`).

## Tests

```bash
RCL_TEST_DATABASE_URL=postgresql://... python -m pytest -q tests/test_orchestration_defs.py tests/test_orchestration_live.py
```

- `test_orchestration_defs.py`: the definitions load and validate; SLAs and retry policy; each schedule is STOPPED and
  evaluates to one `RunRequest`; a missing `DATABASE_URL`, `LEVER_*` or `TRANSCRIPTS_DIR` is refused with the variable named.
- `test_orchestration_live.py`: both Lever assets materialized against an in-process Lever-API-compatible server and a
  scratch database (metadata compared with the store's own counts; the check passes; with a landed record removed the
  check fails); transcripts on the fixture files, including a file that dead-letters; a rate-limited run fails and is
  retried three times with growing delay; the freshness policy evaluated with Dagster's own evaluator is UNKNOWN before the
  first run, PASS right after, WARN at 31 minutes and FAIL at 61 minutes (the clock is moved, not slept).
  The evaluator and executor clock are private Dagster modules; the two imports are isolated in that test and the retry test.

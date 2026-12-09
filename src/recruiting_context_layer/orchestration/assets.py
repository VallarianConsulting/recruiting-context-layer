"""Assets: one per connector run, plus the reconciliation. The sync logic stays in `connectors/`;
these only call it and report what it did."""

from __future__ import annotations

from datetime import timedelta

import dagster as dg

from recruiting_context_layer.connectors.lever import reconcile, run_sync
from recruiting_context_layer.connectors.transcripts import ingest_dir

from .resources import LeverResource, PostgresResource, TranscriptsResource

# Freshness SLAs (docs/orchestration.md). Fail = the SLA; warn = two missed schedule ticks.
LEVER_FRESHNESS = dg.FreshnessPolicy.time_window(fail_window=timedelta(hours=1), warn_window=timedelta(minutes=30))
TRANSCRIPTS_FRESHNESS = dg.FreshnessPolicy.time_window(fail_window=timedelta(hours=2), warn_window=timedelta(hours=1))
RECONCILIATION_FRESHNESS = dg.FreshnessPolicy.time_window(fail_window=timedelta(hours=26))

# Covers a crash of the run or the database connection. A 429 is handled inside the connector.
SYNC_RETRY = dg.RetryPolicy(max_retries=3, delay=30, backoff=dg.Backoff.EXPONENTIAL, jitter=dg.Jitter.PLUS_MINUS)

LEVER_PAGE_SIZE = 100


@dg.asset(group_name="lever", freshness_policy=LEVER_FRESHNESS, retry_policy=SYNC_RETRY, pool="rcl_lever_sync",
          description="Lever opportunities and notes in the landing zone (backfill on first run, then incremental).")
def lever_landing(postgres: PostgresResource,
                  lever: LeverResource) -> dg.MaterializeResult:
    client = lever.client()
    with postgres.connect() as conn:
        res = run_sync(conn, client, page_size=LEVER_PAGE_SIZE)
        watermark = conn.execute("select watermark from sync_state where source = 'lever'").fetchone()
    metadata = {
        "status": res.status,
        "pages": res.pages,
        "opportunities": res.opportunities,
        "notes": res.notes,
        "records_written": res.raw_written,
        "dead_letters": res.dead_lettered,
        "deleted": res.deleted,
        "watermark": dg.MetadataValue.text(watermark[0].isoformat() if watermark and watermark[0] else "none"),
    }
    if res.status != "ok":
        # A partial run is not a fresh asset: fail it so freshness keeps counting and the retry/next tick resumes.
        raise dg.Failure(description=f"Lever sync stopped: {res.status}: {res.error}", metadata=metadata)
    return dg.MaterializeResult(metadata=metadata)


@dg.asset(group_name="lever", freshness_policy=RECONCILIATION_FRESHNESS, deps=[lever_landing],
          check_specs=[dg.AssetCheckSpec("counts_match_source", asset="lever_reconciliation",
                                         description="Per record type, the source count equals the landed (non-deleted) count.")],
          description="Per record type: the count the source reports against the count landed.")
def lever_reconciliation(postgres: PostgresResource, lever: LeverResource):
    client = lever.client()
    with postgres.connect() as conn:
        counts = reconcile(conn, client)
    metadata: dict = {}
    for rtype, c in counts.items():
        metadata[f"{rtype}_source"] = c["source"]
        metadata[f"{rtype}_landed"] = c["landed"]
    mismatched = sorted(t for t, c in counts.items() if not c["match"])
    yield dg.MaterializeResult(metadata=metadata)
    yield dg.AssetCheckResult(
        check_name="counts_match_source", asset_key="lever_reconciliation", passed=not mismatched,
        severity=dg.AssetCheckSeverity.ERROR, metadata={**metadata, "mismatched_types": ", ".join(mismatched) or "none"},
        description="source and landed counts agree" if not mismatched else f"counts differ for: {', '.join(mismatched)}")


@dg.asset(group_name="transcripts", freshness_policy=TRANSCRIPTS_FRESHNESS, retry_policy=SYNC_RETRY,
          pool="rcl_transcripts_ingest",
          description="Transcript exports from the drop directory in the landing zone.")
def transcripts_landing(postgres: PostgresResource,
                        transcripts: TranscriptsResource) -> dg.MaterializeResult:
    res = ingest_dir(transcripts.path(), postgres.url())
    return dg.MaterializeResult(metadata={
        "files_ingested": len(res.ingested),
        "files_skipped": len(res.skipped),
        "files_dead_lettered": len(res.dead_lettered),
        "files_removed": len(res.removed),
        "dead_lettered_paths": dg.MetadataValue.json(res.dead_lettered),
    })

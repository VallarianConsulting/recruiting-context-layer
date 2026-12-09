"""The Definitions object: assets, jobs, schedules, resources."""

from __future__ import annotations

import dagster as dg

from .assets import lever_landing, lever_reconciliation, transcripts_landing
from ..pipeline.dagster_defs import pipeline_definitions
from .resources import LeverResource, PostgresResource, TranscriptsResource

lever_sync_job = dg.define_asset_job("lever_sync_job", selection=[lever_landing], description="Lever sync (incremental).")
transcripts_ingest_job = dg.define_asset_job("transcripts_ingest_job", selection=[transcripts_landing])
lever_reconciliation_job = dg.define_asset_job("lever_reconciliation_job", selection=[lever_reconciliation])

# Schedules ship STOPPED: switch them on in the UI (Automation tab) or set default_status to RUNNING.
lever_incremental_schedule = dg.ScheduleDefinition(
    name="lever_incremental_every_15_min", job=lever_sync_job, cron_schedule="*/15 * * * *",
    execution_timezone="UTC", default_status=dg.DefaultScheduleStatus.STOPPED)
transcripts_schedule = dg.ScheduleDefinition(
    name="transcripts_every_30_min", job=transcripts_ingest_job, cron_schedule="*/30 * * * *",
    execution_timezone="UTC", default_status=dg.DefaultScheduleStatus.STOPPED)
reconciliation_schedule = dg.ScheduleDefinition(
    name="lever_reconciliation_nightly", job=lever_reconciliation_job, cron_schedule="0 2 * * *",
    execution_timezone="UTC", default_status=dg.DefaultScheduleStatus.STOPPED)


def build_definitions(resources: dict | None = None) -> dg.Definitions:
    return dg.Definitions.merge(dg.Definitions(
        assets=[lever_landing, lever_reconciliation, transcripts_landing],
        jobs=[lever_sync_job, transcripts_ingest_job, lever_reconciliation_job],
        schedules=[lever_incremental_schedule, transcripts_schedule, reconciliation_schedule],
        sensors=__import__("recruiting_context_layer.briefs.dagster_defs", fromlist=["SENSORS"]).SENSORS,  # M6
        resources=resources if resources is not None else {
            "postgres": PostgresResource(), "lever": LeverResource(), "transcripts": TranscriptsResource()},
    ), pipeline_definitions(resources))

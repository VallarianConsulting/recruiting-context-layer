"""Dagster automations for M6, in this module so orchestration/ stays untouched except for one registration line.

The module imports nothing from orchestration/ (ops and sensors ask for the shared `postgres` resource by key),
so orchestration/definitions.py can import it without a cycle. Three sensors, all shipped STOPPED like the M2 schedules (switch them on in the UI):
  * upcoming_meeting_brief_sensor: every 15 minutes, finds meetings in the next N hours (RCL_BRIEFS_WINDOW_HOURS,
    default 24) with a resolved candidate whose brief is missing or stale, and requests a run per candidate.
  * new_transcript_brief_sensor: finds transcripts that arrived since its cursor, and requests a brief refresh
    for each person on them. The run logs a notification line naming the person and the reason.
  * calibration_weekly_sensor: once per ISO week, regenerates docs/eval/calibration-report.md from the scores and outcomes tables.
"""

import os
from datetime import datetime, timezone

import dagster as dg



class GenerateBriefsConfig(dg.Config):
    person_ids: list[str]
    reason: str = "meeting"
    interaction_id: str = ""


@dg.op(required_resource_keys={"postgres"})
def generate_briefs_op(context: dg.OpExecutionContext, config: GenerateBriefsConfig) -> None:
    from ..extraction.client import OpenRouterClient
    from ..extraction.config import ExtractionConfig
    from .config import BriefConfig
    from .generate import build_candidate_brief
    from .loaders import load_bundle
    from .store import save_brief, tracker_from_db

    cfg = BriefConfig.from_env()
    client = OpenRouterClient(ExtractionConfig(model=cfg.model, base_url=cfg.base_url, max_output_tokens=cfg.max_output_tokens))
    with context.resources.postgres.connect() as conn:
        spend = tracker_from_db(conn, cfg.spend_cap_usd)
        for pid in config.person_ids:
            doc = build_candidate_brief(load_bundle(conn, pid, cfg.max_chunks), client, cfg, spend)
            save_brief(conn, doc, config.reason, config.interaction_id or None)
            conn.commit()
            # The notification: a run-log line (and the brief_runs row). No outside channel is wired.
            context.log.info(f"brief updated for {doc.title} (reason: {config.reason}, "
                             f"{len(doc.cited_ids())} sources cited, {len(doc.dropped)} lines dropped)")


@dg.job
def brief_generation_job():
    generate_briefs_op()


def meeting_run_requests(conn, now: datetime, hours: float) -> list[dg.RunRequest]:
    """One run request per candidate with a meeting in the window whose brief is missing or stale."""
    from .trigger import needs_brief, upcoming_meetings

    return [dg.RunRequest(
        run_key=f"meeting:{m.interaction_id}:{m.person_id}:{now:%Y%m%d%H}",
        run_config={"ops": {"generate_briefs_op": {"config": {
            "person_ids": [m.person_id], "reason": "meeting", "interaction_id": m.interaction_id}}}})
        for m in upcoming_meetings(conn, now, hours) if needs_brief(conn, m.person_id)]


def transcript_run_requests(conn, cursor: str) -> tuple[list[dg.RunRequest], str]:
    """Transcripts created after `cursor` (an ISO timestamp), each with its resolved candidates. Returns the
    requests and the new cursor (the newest transcript seen, or the old cursor when there is none)."""
    rows = conn.execute(
        "select i.id::text, i.created_at, array_agg(distinct idn.person_id::text) "
        "from interactions i, jsonb_array_elements(i.participants) part "
        "join identities idn on idn.source = part->>'source' and idn.source_record_id = part->>'source_record_id' "
        "join people p on p.id = idn.person_id and p.kind = 'candidate' and p.deleted_at is null "
        "where i.kind = 'transcript' and i.created_at > %s::timestamptz group by i.id, i.created_at "
        "order by i.created_at limit 50", (cursor,)).fetchall()
    reqs = [dg.RunRequest(run_key=f"transcript:{iid}", run_config={"ops": {"generate_briefs_op": {"config": {
        "person_ids": pids, "reason": "transcript", "interaction_id": iid}}}}) for iid, _, pids in rows]
    return reqs, (rows[-1][1].isoformat() if rows else cursor)


@dg.sensor(job=brief_generation_job, minimum_interval_seconds=900, default_status=dg.DefaultSensorStatus.STOPPED,
           required_resource_keys={"postgres"})
def upcoming_meeting_brief_sensor(context: dg.SensorEvaluationContext):
    from .config import BriefConfig

    with context.resources.postgres.connect() as conn:
        yield from meeting_run_requests(conn, datetime.now(timezone.utc), BriefConfig.from_env().window_hours)


@dg.sensor(job=brief_generation_job, minimum_interval_seconds=300, default_status=dg.DefaultSensorStatus.STOPPED,
           required_resource_keys={"postgres"})
def new_transcript_brief_sensor(context: dg.SensorEvaluationContext):
    """Cursor = created_at of the newest transcript already handled (ISO string)."""
    with context.resources.postgres.connect() as conn:
        reqs, cursor = transcript_run_requests(conn, context.cursor or "1970-01-01T00:00:00+00:00")
    yield from reqs
    context.update_cursor(cursor)


@dg.op(required_resource_keys={"postgres"})
def calibration_report_op(context: dg.OpExecutionContext) -> None:
    from pathlib import Path

    from . import calibration

    out = os.environ.get("RCL_CALIBRATION_OUT", "docs/eval/calibration-report.md")
    with context.resources.postgres.connect() as conn:
        rows, pending = calibration.load_database(conn)
    res = calibration.analyse(rows, pending)
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    Path(out).write_text(calibration.render(
        res, "the `scores` and `outcomes` tables", "dagster job calibration_report_job", calibration._git_sha(),
        len(rows) + pending), encoding="utf-8")
    context.log.info(f"calibration report written to {out}: {res['n']} rows with outcomes, verdict {res['verdict']}")


@dg.job
def calibration_report_job():
    calibration_report_op()


@dg.sensor(job=calibration_report_job, minimum_interval_seconds=3600, default_status=dg.DefaultSensorStatus.STOPPED)
def calibration_weekly_sensor(context: dg.SensorEvaluationContext):
    """Once per ISO week: the run key is the week, and Dagster never starts a run key twice. A sensor rather
    than a schedule so that registering M6 in orchestration/definitions.py stays a one-line change."""
    year, week, _ = datetime.now(timezone.utc).isocalendar()
    yield dg.RunRequest(run_key=f"calibration:{year}-W{week:02d}")


JOBS = [brief_generation_job, calibration_report_job]
SENSORS = [upcoming_meeting_brief_sensor, new_transcript_brief_sensor, calibration_weekly_sensor]

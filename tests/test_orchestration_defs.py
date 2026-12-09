"""Orchestration definitions: they load, the schedules and freshness SLAs are what the docs say, and a
missing setting stops the run at resource initialisation with a message naming the variable."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

dg = pytest.importorskip("dagster")

from recruiting_context_layer.orchestration import defs  # noqa: E402
from recruiting_context_layer.orchestration.assets import lever_landing, transcripts_landing  # noqa: E402
from recruiting_context_layer.orchestration.resources import (  # noqa: E402
    ConfigurationError, LeverResource, PostgresResource, TranscriptsResource)


def test_definitions_validate():
    dg.Definitions.validate_loadable(defs)
    graph = defs.resolve_asset_graph()
    # the connector assets are there; the downstream pipeline's assets are registered beside them (test_pipeline_dagster.py)
    assert {"lever_landing", "lever_reconciliation", "transcripts_landing"} <= {
        k.to_user_string() for k in graph.get_all_asset_keys()}
    # the reconciliation depends on the landing asset, and carries the count check
    assert dg.AssetKey("lever_landing") in graph.get(dg.AssetKey("lever_reconciliation")).parent_keys
    assert [s.name for s in graph.get(dg.AssetKey("lever_reconciliation")).check_keys] == ["counts_match_source"] \
        or [k.name for k in graph.get(dg.AssetKey("lever_reconciliation")).check_keys] == ["counts_match_source"]


def test_freshness_slas_and_retry_policies():
    graph = defs.resolve_asset_graph()
    expected = {"lever_landing": (timedelta(hours=1), timedelta(minutes=30)),
                "transcripts_landing": (timedelta(hours=2), timedelta(hours=1))}
    for name, (fail, warn) in expected.items():
        policy = graph.get(dg.AssetKey(name)).freshness_policy
        assert policy.fail_window.to_timedelta() == fail and policy.warn_window.to_timedelta() == warn
    for a in (lever_landing, transcripts_landing):
        assert a.op.retry_policy is not None and a.op.retry_policy.max_retries == 3


@pytest.mark.parametrize("name,cron,job", [
    ("lever_incremental_every_15_min", "*/15 * * * *", "lever_sync_job"),
    ("transcripts_every_30_min", "*/30 * * * *", "transcripts_ingest_job"),
    ("lever_reconciliation_nightly", "0 2 * * *", "lever_reconciliation_job")])
def test_schedule_is_stopped_and_yields_a_run_request(name, cron, job, tmp_path):
    sched = defs.get_schedule_def(name)
    assert sched.cron_schedule == cron and sched.job_name == job
    assert sched.default_status == dg.DefaultScheduleStatus.STOPPED
    with dg.DagsterInstance.local_temp(str(tmp_path)) as instance:
        ctx = dg.build_schedule_context(instance=instance,
                                        scheduled_execution_time=datetime(2026, 12, 8, 2, 0, tzinfo=timezone.utc))
        data = sched.evaluate_tick(ctx)
    assert len(data.run_requests) == 1 and isinstance(data.run_requests[0], dg.RunRequest)


def test_missing_database_url_fails_at_resource_init(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(Exception) as exc:
        dg.materialize([transcripts_landing], resources={
            "postgres": PostgresResource(), "transcripts": TranscriptsResource(directory=str(tmp_path))})
    chain, e = [], exc.value
    while e is not None:
        chain.append(str(e))
        e = e.__cause__
    assert any("DATABASE_URL" in m for m in chain), chain


def test_missing_lever_and_transcript_settings_are_named(monkeypatch):
    for var in ("LEVER_BASE_URL", "LEVER_API_KEY", "TRANSCRIPTS_DIR"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(ConfigurationError, match="LEVER_BASE_URL"):
        LeverResource().settings()
    with pytest.raises(ConfigurationError, match="LEVER_API_KEY"):
        LeverResource(base_url="http://x/v1").settings()
    with pytest.raises(ConfigurationError, match="TRANSCRIPTS_DIR"):
        TranscriptsResource().path()

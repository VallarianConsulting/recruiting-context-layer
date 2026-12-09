"""Materialize the assets in-process against a Lever-API-compatible server and a scratch database,
and prove the freshness state flips from PASS to FAIL when the last materialization is older than the SLA."""

from __future__ import annotations

import asyncio
import shutil
import socket
import threading
import time
from pathlib import Path
from unittest import mock

import psycopg
import pytest

dg = pytest.importorskip("dagster")
pytest.importorskip("fastapi")
uvicorn = pytest.importorskip("uvicorn")

from recruiting_context_layer.lever_compat import Store, create_app  # noqa: E402
from recruiting_context_layer.lever_compat.webhooks import Webhooks  # noqa: E402
from recruiting_context_layer.orchestration import build_definitions  # noqa: E402
from recruiting_context_layer.orchestration.assets import (  # noqa: E402
    lever_landing, lever_reconciliation, transcripts_landing)
from recruiting_context_layer.orchestration.resources import (  # noqa: E402
    LeverResource, PostgresResource, TranscriptsResource)
from tests.lever_sync_helpers import FIXTURE, KEY, create_scratch_db, drop_scratch_db, reset  # noqa: E402

TX = Path(__file__).parent / "fixtures" / "transcripts"
GOOD = ["zoom_interview_a.transcript.vtt", "meet_entries_a.json", "corecruit_export_a.json"]


@pytest.fixture(scope="module")
def dsn(database_url):
    name, scratch = create_scratch_db(database_url, "orch")
    yield scratch
    drop_scratch_db(database_url, name)


@pytest.fixture(scope="module")
def lever_url():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    store = Store.from_file(FIXTURE, lambda: int(time.time() * 1000), Webhooks(sender=lambda *a: 200, synchronous=True))
    server = uvicorn.Server(uvicorn.Config(create_app(store, [KEY], rate=10_000, burst=10_000),
                                           host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    assert server.started, "in-process Lever-compatible server did not start"
    yield f"http://127.0.0.1:{port}/v1", store
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def resources(dsn, lever_url, tmp_path):
    reset(dsn)
    d = tmp_path / "transcripts"
    d.mkdir()
    for n in GOOD:
        shutil.copy(TX / n, d / n)
    return {"postgres": PostgresResource(dsn=dsn), "lever": LeverResource(base_url=lever_url[0], api_key=KEY),
            "transcripts": TranscriptsResource(directory=str(d))}


def metadata_of(result: dg.ExecuteInProcessResult, asset: str) -> dict:
    for ev in result.get_asset_materialization_events():
        if ev.asset_key == dg.AssetKey(asset):
            return {k: v.value for k, v in ev.materialization.metadata.items()}
    raise AssertionError(f"no materialization for {asset}")


def test_lever_landing_and_reconciliation_pass(resources, lever_url, dsn):
    store = lever_url[1]
    n_opps = len(store.opportunities)
    n_notes = sum(len(v) for v in store.notes.values())
    res = dg.materialize([lever_landing, lever_reconciliation], resources=resources)
    assert res.success
    landing = metadata_of(res, "lever_landing")
    assert landing["status"] == "ok" and landing["pages"] >= 1
    assert landing["opportunities"] == n_opps and landing["notes"] == n_notes
    assert landing["records_written"] == n_opps + n_notes and landing["dead_letters"] == 0
    with psycopg.connect(dsn) as c:
        wm = c.execute("select watermark from sync_state where source='lever'").fetchone()[0]
    assert landing["watermark"] == wm.isoformat()
    rec = metadata_of(res, "lever_reconciliation")
    assert rec == {"opportunity_source": n_opps, "opportunity_landed": n_opps,
                   "note_source": n_notes, "note_landed": n_notes}
    checks = res.get_asset_check_evaluations()
    assert [(c.check_name, c.passed) for c in checks] == [("counts_match_source", True)]
    # the next tick is incremental: nothing new written
    again = dg.materialize([lever_landing], resources=resources)
    assert metadata_of(again, "lever_landing")["records_written"] == 0


def test_reconciliation_check_fails_on_mismatch(resources, dsn):
    assert dg.materialize([lever_landing], resources=resources).success
    with psycopg.connect(dsn, autocommit=True) as c:  # a landed record goes missing
        c.execute("update raw_records set deleted_at = now() where ctid = "
                  "(select ctid from raw_records where record_type = 'opportunity' limit 1)")
    res = dg.materialize([lever_reconciliation], resources=resources)
    (check,) = res.get_asset_check_evaluations()
    assert check.passed is False
    assert check.metadata["mismatched_types"].value == "opportunity"
    assert metadata_of(res, "lever_reconciliation")["opportunity_source"] \
        == metadata_of(res, "lever_reconciliation")["opportunity_landed"] + 1


class FastClock:
    """Stands in for `time` inside dagster's executor so the retry back-off is recorded, not slept."""

    def __init__(self):
        self.offset, self.sleeps = 0.0, []

    def time(self):
        return time.time() + self.offset

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.offset += seconds


def test_lever_rate_limit_is_a_failed_run_not_a_fresh_asset_and_is_retried(resources):
    from recruiting_context_layer.connectors.lever import SyncResult

    limited = SyncResult(status="rate_limited", error="429 on /opportunities", pages=1)
    clock = FastClock()
    with mock.patch("recruiting_context_layer.orchestration.assets.run_sync", return_value=limited) as run, \
            mock.patch("dagster._core.execution.plan.active.time", clock):
        res = dg.materialize([lever_landing], resources=resources, raise_on_error=False)
    assert not res.success and not res.get_asset_materialization_events()
    assert run.call_count == 4  # first attempt + RetryPolicy(max_retries=3)
    assert len(clock.sleeps) == 3 and clock.sleeps[0] < clock.sleeps[1] < clock.sleeps[2]  # exponential back-off


def test_transcripts_landing(resources, tmp_path):
    d = Path(resources["transcripts"].directory)
    shutil.copy(TX / "zoom_bad_timestamp.vtt", d / "zoom_bad_timestamp.vtt")
    res = dg.materialize([transcripts_landing], resources=resources)
    assert res.success
    m = metadata_of(res, "transcripts_landing")
    assert (m["files_ingested"], m["files_skipped"], m["files_dead_lettered"], m["files_removed"]) == (3, 0, 1, 0)
    assert m["dead_lettered_paths"] == ["zoom_bad_timestamp.vtt"]
    m2 = metadata_of(dg.materialize([transcripts_landing], resources=resources), "transcripts_landing")
    assert (m2["files_ingested"], m2["files_skipped"]) == (0, 3)


def test_freshness_policy_is_fail_when_stale_and_pass_when_fresh(resources, tmp_path):
    """The freshness state the UI shows is computed by the daemon from the last materialization time with
    dagster's own evaluator; here the same evaluator runs against a test instance with the clock moved."""
    from dagster._core.definitions.freshness import FreshnessState
    from dagster._core.definitions.freshness_evaluator import TimeWindowFreshnessPolicyEvaluator
    from dagster._core.loader import LoadingContextForTest

    defs = build_definitions(resources)
    graph = defs.resolve_asset_graph()
    key = dg.AssetKey("lever_landing")

    def state(instance, offset_seconds=0.0) -> FreshnessState:
        real = time.time
        with mock.patch("dagster._core.definitions.freshness_evaluator.get_current_timestamp",
                        lambda: real() + offset_seconds):
            return asyncio.run(TimeWindowFreshnessPolicyEvaluator().evaluate_freshness(
                LoadingContextForTest(instance), graph.get(key)))

    home = tmp_path / "dagster-home"
    home.mkdir()
    with dg.DagsterInstance.local_temp(str(home)) as instance:
        assert state(instance) == FreshnessState.UNKNOWN  # never materialized
        assert dg.materialize([lever_landing], resources=resources, instance=instance).success
        assert state(instance) == FreshnessState.PASS
        assert state(instance, 31 * 60) == FreshnessState.WARN  # 30 min warn window
        assert state(instance, 61 * 60) == FreshnessState.FAIL  # 1 h SLA

"""The M6 Dagster module loads, is registered in the shared definitions, and ships stopped."""

from __future__ import annotations

import pytest

dg = pytest.importorskip("dagster")

from recruiting_context_layer.briefs import dagster_defs  # noqa: E402
from recruiting_context_layer.orchestration import defs  # noqa: E402


def test_definitions_still_validate_with_the_m6_sensors():
    dg.Definitions.validate_loadable(defs)
    names = {s.name for s in defs.sensors}
    assert {"upcoming_meeting_brief_sensor", "new_transcript_brief_sensor", "calibration_weekly_sensor"} <= names
    for job in ("brief_generation_job", "calibration_report_job"):
        assert defs.resolve_job_def(job).name == job


def test_sensors_ship_stopped_and_target_the_right_jobs():
    for s in dagster_defs.SENSORS:
        assert s.default_status == dg.DefaultSensorStatus.STOPPED
    targets = {s.name: s.job_name for s in dagster_defs.SENSORS}
    assert targets["upcoming_meeting_brief_sensor"] == "brief_generation_job"
    assert targets["calibration_weekly_sensor"] == "calibration_report_job"


def test_weekly_sensor_run_key_is_the_iso_week():
    ctx = dg.build_sensor_context()
    reqs = list(dagster_defs.calibration_weekly_sensor(ctx))
    assert len(reqs) == 1 and reqs[0].run_key.startswith("calibration:") and "-W" in reqs[0].run_key


def test_orchestration_diff_is_one_registration_line():
    from pathlib import Path
    src = (Path(dagster_defs.__file__).parents[1] / "orchestration" / "definitions.py").read_text()
    assert src.count("briefs.dagster_defs") == 1

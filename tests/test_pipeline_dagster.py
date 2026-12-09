"""The pipeline's Dagster definitions: registered, chained, STOPPED by default, and runnable as one job.

The definition tests need no database. The run test materializes the six pipeline assets in process against a scratch
database with the stub model and embedder, then runs them again (a second run changes nothing); it skips, naming
the reason, when RCL_TEST_DATABASE_URL is unset.
"""

from __future__ import annotations

import json

import dagster as dg
import psycopg
import pytest

from recruiting_context_layer.orchestration import defs
from recruiting_context_layer.orchestration.resources import PostgresResource
from recruiting_context_layer.pipeline.dagster_defs import (PIPELINE_ASSETS, EmbedderResource, ModelResource,
                                                            downstream_catch_up_schedule, downstream_job,
                                                            pipeline_definitions)
from tests.test_pipeline_stages import SAID, lever, transcript
from tests.test_pipeline_world import RuleLLM, drop_db, scratch_db

NAMES = ["identity_resolution", "document_chunks", "thread_extractions", "chunk_embeddings", "person_profile_vectors",
         "match_scores"]


def test_pipeline_assets_are_registered_beside_the_connectors_and_chained():
    graph = defs.resolve_asset_graph()
    keys = {k.to_user_string() for k in graph.get_all_asset_keys()}
    assert set(NAMES) | {"lever_landing", "transcripts_landing"} <= keys
    parents = lambda n: {k.to_user_string() for k in graph.get(dg.AssetKey(n)).parent_keys}  # noqa: E731
    assert parents("identity_resolution") == {"lever_landing", "transcripts_landing"}
    assert parents("document_chunks") == {"identity_resolution"}
    assert parents("thread_extractions") == {"document_chunks"} == parents("chunk_embeddings")
    assert parents("person_profile_vectors") == {"thread_extractions", "chunk_embeddings"}
    assert parents("match_scores") == {"person_profile_vectors"}
    dg.Definitions.validate_loadable(defs)


def test_sensor_and_schedule_ship_stopped():
    sensor = defs.get_sensor_def("pipeline_after_landing_sensor")
    assert sensor.default_status == dg.DefaultSensorStatus.STOPPED
    assert downstream_catch_up_schedule.default_status == dg.DefaultScheduleStatus.STOPPED
    assert downstream_job.name == "pipeline_downstream_job"
    assert {s.name for s in defs.schedules} >= {"lever_incremental_every_15_min", "pipeline_downstream_hourly"}


def test_custom_resources_given_to_the_connector_definitions_are_not_duplicated():
    custom = {"postgres": PostgresResource(dsn="x"), "embedder": EmbedderResource(kind="stub"), "model": ModelResource()}
    own = pipeline_definitions(custom)
    assert not own.resources
    assert set(pipeline_definitions().resources) == {"embedder", "model"}


def test_the_sensor_skips_until_a_landing_asset_has_materialized():
    with dg.instance_for_test() as instance:
        sensor = defs.get_sensor_def("pipeline_after_landing_sensor")
        ctx = dg.build_multi_asset_sensor_context(
            monitored_assets=[dg.AssetKey("lever_landing"), dg.AssetKey("transcripts_landing")], instance=instance,
            repository_def=defs.get_repository_def())
        first = sensor(ctx)
        assert isinstance(first, dg.SkipReason)
        instance.report_runless_asset_event(dg.AssetMaterialization("transcripts_landing"))
        request = sensor(dg.build_multi_asset_sensor_context(
            monitored_assets=[dg.AssetKey("lever_landing"), dg.AssetKey("transcripts_landing")], instance=instance,
            repository_def=defs.get_repository_def()))
        assert isinstance(request, dg.RunRequest) and request.run_key.startswith("landing-")


class _StubModel(ModelResource):
    def client(self):
        return RuleLLM()


@pytest.fixture(scope="module")
def dsn(database_url):
    name, url = scratch_db(database_url, "dagster")
    yield url
    drop_db(database_url, name)


def test_the_six_assets_run_as_a_job_and_a_second_run_is_quiet(dsn):
    with psycopg.connect(dsn, autocommit=True) as c:
        if not c.execute("select 1 from information_schema.tables where table_name = 'person_profiles'").fetchone():
            pytest.skip("pgvector extension not available in this Postgres")
        c.execute("truncate people, identities, documents, interactions, chunks, extractions, scores, pipeline_state, "
                  "audit_log, identity_review, searches, companies, person_profiles cascade")
        lever(c, "L1", "Pat Quill", "pat@example.org")
        transcript(c, "T1", [("Rae Recruiter", "Tell me about your role."), ("Pat Quill", SAID)])
        # a CoRecruit export lists each participant's email, which is what links the speaker to the Lever record
        c.execute("update interactions set source = 'corecruit'")
        c.execute("update documents set source = 'corecruit'")
        c.execute("update identities set raw = jsonb_build_object('transcript_id', 'T1'), source = 'corecruit' where source = 'zoom'")
        c.execute("insert into raw_records (source, source_record_id, record_type, payload, payload_hash) values "
                  "('corecruit', 'T1', 'transcript', %s, 'h')",
                  (json.dumps({"text": json.dumps({"participants": [{"name": "Pat Quill", "email": "pat@example.org"}]})}),))
        c.execute("insert into companies (name, industry, city) values ('Orbit Labs', 'software', 'Boston')")
        c.execute("insert into searches (company_id, role_title, status) select id, 'VP of Data', 'open' from companies")
    resources = {"postgres": PostgresResource(dsn=dsn), "embedder": EmbedderResource(kind="stub"), "model": _StubModel()}

    def run():
        return dg.materialize(PIPELINE_ASSETS, resources=resources, raise_on_error=False)

    first = run()
    assert first.success, [e.event_specific_data for e in first.get_step_failure_events()]
    meta = {e.asset_key.to_user_string(): e.materialization.metadata["processed"].value
            for e in first.get_asset_materialization_events()}
    assert meta["identity_resolution"] == 3 and meta["document_chunks"] == 1 and meta["thread_extractions"] == 1
    assert meta["chunk_embeddings"] == 2 and meta["person_profile_vectors"] == 1 and meta["match_scores"] == 1
    again = run()
    assert again.success
    assert {e.materialization.metadata["processed"].value for e in again.get_asset_materialization_events()} == {0}

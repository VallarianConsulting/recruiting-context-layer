"""Dagster assets, a job, a sensor and a schedule for the downstream pipeline (docs/pipeline.md).

One asset per stage, chained by dependency: identity -> chunks -> (extraction, embeddings) -> profiles -> scores.
The assets call the stage functions in ``pipeline/`` and contain no pipeline logic. The sensor starts the job when
either landing asset (Lever, transcripts) materializes; a slower schedule catches up on anything a run missed.
Both ship STOPPED, like the connector schedules.
"""

from __future__ import annotations

from typing import Any

import dagster as dg

from ..orchestration.assets import SYNC_RETRY, lever_landing, transcripts_landing
from ..orchestration.resources import PostgresResource
from .chunks import chunk_new_documents
from .common import StageResult
from .embed import embed_new_chunks
from .extract import extract_changed_threads
from .identity import resolve_new_identities
from .profiles import refresh_profiles
from .rescore import rescore_open_searches


class EmbedderResource(dg.ConfigurableResource):
    """The embedding model. ``kind``: "stub" (deterministic, for tests), "bge" (bge-small on CPU), or empty to follow
    the RCL_EMBEDDER environment variable (default bge)."""

    kind: str = ""

    def get(self) -> Any:
        from ..search.embedder import MODEL_DIM, SentenceTransformerEmbedder, StubEmbedder

        from .common import default_embedder

        if self.kind == "stub":
            return StubEmbedder(dim=MODEL_DIM)
        if self.kind == "bge":
            return SentenceTransformerEmbedder()
        return default_embedder()


class ModelResource(dg.ConfigurableResource):
    """The extraction model client (OpenRouter; OPENROUTER_API_KEY and RCL_EXTRACTION_* from the environment).
    Tests subclass it and override ``client``."""

    def client(self) -> Any:
        from .common import default_llm

        return default_llm()

    def config(self) -> Any:
        from ..extraction import ExtractionConfig

        return ExtractionConfig.from_env()


def _report(res: StageResult) -> dg.MaterializeResult:
    metadata = {"processed": res.processed, "skipped_reason": res.skipped_reason or "",
                "details": dg.MetadataValue.json(res.details)}
    if res.errors:
        # a stage with errors is not a fresh asset: fail it so the next run retries the units that failed
        raise dg.Failure(description=f"{res.name}: {len(res.errors)} error(s): {res.errors[0]}",
                         metadata={**metadata, "errors": dg.MetadataValue.json(res.errors[:20])})
    return dg.MaterializeResult(metadata=metadata)


_KW = dict(group_name="pipeline", retry_policy=SYNC_RETRY)


@dg.asset(deps=[lever_landing, transcripts_landing], pool="rcl_pipeline_identity",
          description="Identity resolution for source records that have no person yet.", **_KW)
def identity_resolution(postgres: PostgresResource) -> dg.MaterializeResult:
    with postgres.connect() as conn:
        return _report(resolve_new_identities(conn))


@dg.asset(deps=[identity_resolution], description="Person-tagged chunks for new or changed documents.", **_KW)
def document_chunks(postgres: PostgresResource) -> dg.MaterializeResult:
    with postgres.connect() as conn:
        return _report(chunk_new_documents(conn))


@dg.asset(deps=[document_chunks], description="Structured extraction for threads that are new or changed.", **_KW)
def thread_extractions(postgres: PostgresResource, model: ModelResource) -> dg.MaterializeResult:
    with postgres.connect() as conn:
        return _report(extract_changed_threads(conn, model.client, config=model.config()))


@dg.asset(deps=[document_chunks], description="Embeddings for resolved chunks that have none.", **_KW)
def chunk_embeddings(postgres: PostgresResource, embedder: EmbedderResource) -> dg.MaterializeResult:
    with postgres.connect() as conn:
        return _report(embed_new_chunks(conn, embedder.get))


@dg.asset(deps=[thread_extractions, chunk_embeddings],
          description="Per-person profile text and domain vectors, rebuilt when the evidence changed.", **_KW)
def person_profile_vectors(postgres: PostgresResource, embedder: EmbedderResource) -> dg.MaterializeResult:
    with postgres.connect() as conn:
        return _report(refresh_profiles(conn, embedder.get))


@dg.asset(deps=[person_profile_vectors],
          description="Scores of every candidate against each open search, with hard-rule flags and cited facts.", **_KW)
def match_scores(postgres: PostgresResource, embedder: EmbedderResource) -> dg.MaterializeResult:
    with postgres.connect() as conn:
        return _report(rescore_open_searches(conn, embedder.get))


PIPELINE_ASSETS = [identity_resolution, document_chunks, thread_extractions, chunk_embeddings,
                   person_profile_vectors, match_scores]

downstream_job = dg.define_asset_job("pipeline_downstream_job", selection=PIPELINE_ASSETS,
                                     description="Everything downstream of the landing zone.")


@dg.multi_asset_sensor(monitored_assets=[lever_landing.key, transcripts_landing.key], job=downstream_job,
                       name="pipeline_after_landing_sensor", minimum_interval_seconds=60,
                       default_status=dg.DefaultSensorStatus.STOPPED,
                       description="Starts the downstream job when a sync lands new data (Lever or transcripts).")
def after_landing_sensor(context: dg.MultiAssetSensorEvaluationContext):
    latest = context.latest_materialization_records_by_key()
    records = [r for r in latest.values() if r is not None]
    if not records:
        return dg.SkipReason("no new landing since the last tick")
    context.advance_all_cursors()
    # one run per batch of new materializations; the key makes a replayed tick a no-op
    return dg.RunRequest(run_key="landing-" + "-".join(sorted(str(r.storage_id) for r in records)))


# A catch-up for anything a run left behind (a failed stage, a model that was down).
downstream_catch_up_schedule = dg.ScheduleDefinition(
    name="pipeline_downstream_hourly", job=downstream_job, cron_schedule="15 * * * *", execution_timezone="UTC",
    default_status=dg.DefaultScheduleStatus.STOPPED)


def pipeline_definitions(resources: dict | None = None) -> dg.Definitions:
    """The pipeline's definitions. ``resources`` is the dict given to the connector definitions: embedder and model
    are added unless it already holds them (the postgres resource is shared and defined there)."""
    own = {"embedder": EmbedderResource(), "model": ModelResource()}
    return dg.Definitions(
        assets=PIPELINE_ASSETS, jobs=[downstream_job], sensors=[after_landing_sensor],
        schedules=[downstream_catch_up_schedule],
        resources={k: v for k, v in own.items() if resources is None or k not in resources})

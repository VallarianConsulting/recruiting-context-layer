"""The automatic downstream pipeline: what happens after a sync lands new raw records.

Six stages, each idempotent and safe to re-run, chained by ``run_downstream``: identity resolution, chunking,
extraction, embeddings, person profiles, re-scoring of open searches. See docs/pipeline.md.
"""

from .chunks import chunk_new_documents
from .common import CANDIDATE_SQL, StageResult
from .embed import embed_new_chunks
from .extract import extract_changed_threads
from .identity import resolve_new_identities
from .profiles import refresh_profiles
from .rescore import OpenSearch, load_open_searches, match_search, rescore_open_searches
from .run import STAGES, DownstreamResult, run_downstream

__all__ = [
    "CANDIDATE_SQL", "DownstreamResult", "OpenSearch", "STAGES", "StageResult", "chunk_new_documents",
    "embed_new_chunks", "extract_changed_threads", "load_open_searches", "match_search", "refresh_profiles",
    "rescore_open_searches", "resolve_new_identities", "run_downstream",
]

"""Transcript file connector: a directory of exports -> raw_records -> interactions/documents/identities."""

from .ingest import IngestError, IngestResult, ingest_dir

__all__ = ["ingest_dir", "IngestResult", "IngestError"]

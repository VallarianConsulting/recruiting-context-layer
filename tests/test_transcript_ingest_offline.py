"""Offline off-state checks (no database needed)."""

import pytest

from recruiting_context_layer.connectors.transcripts import IngestError, ingest_dir


def test_missing_dir_is_a_clear_error(tmp_path):
    with pytest.raises(IngestError, match="does not exist"):
        ingest_dir(tmp_path / "nope", "postgresql://x@127.0.0.1:1/x")


def test_unreachable_database_is_a_clear_error(tmp_path):
    with pytest.raises(IngestError, match="database unreachable"):
        ingest_dir(tmp_path, "postgresql://nobody@127.0.0.1:1/none")

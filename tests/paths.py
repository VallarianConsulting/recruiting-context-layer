"""Shared paths for the test suite (importable as tests.paths)."""

from __future__ import annotations

from pathlib import Path

MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[1]
    / "src" / "recruiting_context_layer" / "schema" / "migrations"
)
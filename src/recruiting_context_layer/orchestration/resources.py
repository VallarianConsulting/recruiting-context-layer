"""Dagster resources: where the database and the sources are. All env-driven.

Each resource validates its configuration in `setup_for_execution`, so a run that is missing a
setting fails at resource initialisation with a message naming the variable, before any sync starts.
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

import dagster as dg
import psycopg


class ConfigurationError(dg.DagsterError):
    """A required setting is missing."""


def _setting(value: str, env_name: str, what: str) -> str:
    resolved = value or os.environ.get(env_name, "")
    if not resolved:
        raise ConfigurationError(f"{what} is not configured: set the environment variable {env_name}")
    return resolved


class PostgresResource(dg.ConfigurableResource):
    """The database holding the landing zone. Defaults to the DATABASE_URL environment variable."""

    dsn: str = ""

    def url(self) -> str:
        return _setting(self.dsn, "DATABASE_URL", "the Postgres connection string")

    def setup_for_execution(self, context: dg.InitResourceContext) -> None:
        self.url()

    @contextmanager
    def connect(self):
        with psycopg.connect(self.url(), connect_timeout=10) as conn:
            yield conn


class LeverResource(dg.ConfigurableResource):
    """A Lever-API-compatible server. Defaults to LEVER_BASE_URL and LEVER_API_KEY.

    Pointing at Lever's sandbox is a change of these two settings, nothing else.
    """

    base_url: str = ""
    api_key: str = ""

    def settings(self) -> tuple[str, str]:
        return (_setting(self.base_url, "LEVER_BASE_URL", "the Lever base URL").rstrip("/"),
                _setting(self.api_key, "LEVER_API_KEY", "the Lever API key"))

    def setup_for_execution(self, context: dg.InitResourceContext) -> None:
        self.settings()

    def client(self):
        from recruiting_context_layer.connectors.lever import LeverClient

        return LeverClient.from_config(*self.settings())


class TranscriptsResource(dg.ConfigurableResource):
    """The directory transcript exports are dropped into. Defaults to TRANSCRIPTS_DIR."""

    directory: str = ""

    def path(self) -> Path:
        return Path(_setting(self.directory, "TRANSCRIPTS_DIR", "the transcript directory"))

    def setup_for_execution(self, context: dg.InitResourceContext) -> None:
        self.path()

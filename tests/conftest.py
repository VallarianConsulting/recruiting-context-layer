"""Shared fixtures. The live Postgres tests are gated on RCL_TEST_DATABASE_URL;
without it they skip WITH the reason named (never silently)."""

from __future__ import annotations

import os

import pytest


@pytest.fixture(scope="session")
def database_url() -> str:
    url = os.environ.get("RCL_TEST_DATABASE_URL", "")
    if not url:
        pytest.skip("RCL_TEST_DATABASE_URL not set — live Postgres RLS tests skipped")
    return url
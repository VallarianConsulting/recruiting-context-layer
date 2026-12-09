"""Smoke test: the package imports and exposes a version."""

import recruiting_context_layer


def test_package_imports():
    assert recruiting_context_layer.__version__ == "0.1.0"
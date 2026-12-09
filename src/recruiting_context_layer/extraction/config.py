"""Extraction configuration. Everything tunable lives here, none of it hard-coded at a call site."""

from __future__ import annotations

import os
from dataclasses import dataclass

DEFAULT_MODEL = "anthropic/claude-haiku-5.5"
DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
API_KEY_ENV = "OPENROUTER_API_KEY"


@dataclass(frozen=True)
class ExtractionConfig:
    model: str = DEFAULT_MODEL
    base_url: str = DEFAULT_BASE_URL
    # A fact below this confidence goes to the review queue instead of being accepted.
    review_threshold: float = 0.7
    # Extra attempts after a malformed model answer. The answer is never repaired by guessing.
    max_retries: int = 1
    temperature: float = 0.0
    max_output_tokens: int = 2000
    timeout_s: float = 90.0
    # Price per token, used only when the API does not report a cost.
    prompt_price: float = 0.0000001
    completion_price: float = 0.0000005

    @classmethod
    def from_env(cls) -> "ExtractionConfig":
        def f(name: str, default: float) -> float:
            return float(os.environ.get(name, default))

        return cls(
            model=os.environ.get("RCL_EXTRACTION_MODEL", DEFAULT_MODEL),
            base_url=os.environ.get("RCL_EXTRACTION_BASE_URL", DEFAULT_BASE_URL),
            review_threshold=f("RCL_EXTRACTION_REVIEW_THRESHOLD", 0.7),
            max_retries=int(os.environ.get("RCL_EXTRACTION_MAX_RETRIES", 1)),
        )


def api_key() -> str:
    key = os.environ.get(API_KEY_ENV, "")
    if not key:
        raise RuntimeError(f"{API_KEY_ENV} is not set")
    return key

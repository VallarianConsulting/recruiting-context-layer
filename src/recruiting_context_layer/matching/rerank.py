"""Cross-encoder re-ranking of the top candidates per search."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from ..search.embedder import tokens

CROSS_ENCODER_NAME = "cross-encoder/ms-marco-MiniLM-L-6-v2"


@runtime_checkable
class Reranker(Protocol):
    name: str

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        """Higher is better; one score per passage."""
        ...


class StubReranker:
    """Deterministic token-overlap scorer for tests."""
    name = "stub-overlap-reranker"

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        q = set(tokens(query))
        return [len(q & set(tokens(p))) / (len(q) or 1) for p in passages]


class CrossEncoderReranker:
    """cross-encoder/ms-marco-MiniLM-L-6-v2 (Apache-2.0) on CPU."""
    name = CROSS_ENCODER_NAME

    def __init__(self, model_name: str = CROSS_ENCODER_NAME, batch_size: int = 16, max_length: int = 512):
        from sentence_transformers import CrossEncoder  # lazy: heavy import, optional dependency

        self._model = CrossEncoder(model_name, device="cpu", max_length=max_length)
        self._batch = batch_size

    def score(self, query: str, passages: Sequence[str]) -> list[float]:
        scores = self._model.predict([(query, p) for p in passages], batch_size=self._batch,
                                     show_progress_bar=False)
        return [float(s) for s in scores]

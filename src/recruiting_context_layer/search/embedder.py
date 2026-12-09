"""Embedders: the real local model, and a tiny deterministic stub for tests.

The system embeds with ``BAAI/bge-small-en-v1.5`` (MIT) through sentence-transformers, on CPU. The model is
loaded lazily so importing this package never downloads anything. ``StubEmbedder`` hashes tokens into a
fixed-size vector: no model, no network, the same output on every run, which is what the unit tests need.
"""
from __future__ import annotations

import math
import re
import zlib
from collections.abc import Sequence
from typing import Protocol, runtime_checkable

MODEL_NAME = "BAAI/bge-small-en-v1.5"
MODEL_DIM = 384
# bge asks short search queries to carry this instruction; passages are embedded as is.
QUERY_INSTRUCTION = "Represent this sentence for searching relevant passages: "

_TOKEN = re.compile(r"[a-z0-9]+")


@runtime_checkable
class Embedder(Protocol):
    name: str
    dim: int

    def encode(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float]]:
        """Unit-length vectors, one per text, in order."""
        ...


def tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def normalize(vec: Sequence[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    return [x / norm for x in vec] if norm else list(vec)


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity (works for any length-matched vectors, unit length or not)."""
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / (na * nb) if na and nb else 0.0


class StubEmbedder:
    """Deterministic bag-of-words hashing embedder. Texts sharing words get a high cosine."""
    name = "stub-hash-embedder"

    def __init__(self, dim: int = 64):
        self.dim = dim

    def encode(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float]]:
        out = []
        for text in texts:
            v = [0.0] * self.dim
            for tok in tokens(text):
                v[zlib.crc32(tok.encode()) % self.dim] += 1.0
            out.append(normalize(v))
        return out


class SentenceTransformerEmbedder:
    """The shipped embedder: bge-small-en-v1.5 on CPU. Small batches keep memory modest."""
    name = MODEL_NAME
    dim = MODEL_DIM

    def __init__(self, model_name: str = MODEL_NAME, batch_size: int = 16, max_seq_length: int = 256):
        from sentence_transformers import SentenceTransformer  # lazy: heavy import, optional dependency

        self._model = SentenceTransformer(model_name, device="cpu")
        self._model.max_seq_length = max_seq_length
        self._batch = batch_size

    def encode(self, texts: Sequence[str], *, is_query: bool = False) -> list[list[float]]:
        items = [QUERY_INSTRUCTION + t for t in texts] if is_query else list(texts)
        arr = self._model.encode(items, batch_size=self._batch, normalize_embeddings=True,
                                 show_progress_bar=False, convert_to_numpy=True)
        return [row.tolist() for row in arr]


def to_pgvector(vec: Sequence[float]) -> str:
    """Text literal for a pgvector column: cast with ``%s::vector`` (no client-side vector type needed)."""
    return "[" + ",".join(f"{x:.7g}" for x in vec) + "]"

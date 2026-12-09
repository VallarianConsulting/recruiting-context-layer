"""Pure chunkers: document content in, chunks out. No database, no identity lookup.

A chunk names the parties it is about as identity keys `(source, source_record_id)`.
The writer resolves those keys to person ids; nothing here guesses a person.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from typing import Any, Iterable

# Characters per token for English prose. An approximation, documented in docs/chunking.md;
# it is a size hint for M5 batching, not a billing number, so no tokenizer dependency.
CHARS_PER_TOKEN = 4

IdentityKey = tuple[str, str]


class ChunkingError(ValueError):
    """A document that cannot be chunked (bad JSON, wrong shape). Never swallowed."""


@dataclass(frozen=True)
class Chunk:
    seq: int
    content: str
    token_count: int
    speaker: str | None = None
    parties: tuple[IdentityKey, ...] = ()
    # True when some speaker/participant of this chunk is unknown (no identity at all),
    # which forces resolved=false regardless of the others.
    unattributed: bool = False


def estimate_tokens(text: str) -> int:
    """ceil(len(text) / 4), at least 1 for non-empty text."""
    return max(1, math.ceil(len(text) / CHARS_PER_TOKEN)) if text else 0


def _parties(participants: Iterable[Any]) -> tuple[tuple[IdentityKey, ...], bool]:
    keys: list[IdentityKey] = []
    bad = False
    for p in participants or []:
        if (isinstance(p, dict) and isinstance(p.get("source"), str) and p["source"]
                and isinstance(p.get("source_record_id"), str) and p["source_record_id"]):
            key = (p["source"], p["source_record_id"])
            if key not in keys:
                keys.append(key)
        else:
            bad = True
    return tuple(keys), bad


def _single(text: str, *, header: str | None, participants: Iterable[Any]) -> list[Chunk]:
    body = (text or "").strip()
    if not body:
        return []
    content = f"{header}\n\n{body}" if header else body
    parties, bad = _parties(participants)
    return [Chunk(0, content, estimate_tokens(content), None, parties,
                  unattributed=bad or not parties)]


def chunk_email(content: str, *, subject: str | None = None, participants: Iterable[Any] = ()) -> list[Chunk]:
    """One email message (one document) -> exactly one chunk. Messages are never split or merged.

    A very long message stays whole; its size is recorded in token_count. A blank body yields no chunk.
    `participants` is the interaction's participant list (`[{source, source_record_id}]`: sender and recipients).
    """
    header = f"Subject: {subject.strip()}" if subject and subject.strip() else None
    return _single(content, header=header, participants=participants)


def chunk_note(content: str, *, participants: Iterable[Any] = ()) -> list[Chunk]:
    """One Lever note (one document) -> exactly one chunk."""
    return _single(content, header=None, participants=participants)


def chunk_transcript(content: str, *, source: str, transcript_id: str) -> list[Chunk]:
    """Transcript document (JSON array of turns) -> one chunk per speaker turn.

    The speaker is attributed in the chunk text ("Name: ...") and in `speaker`. Consecutive turns by the
    same speaker stay separate chunks. A turn with no speaker is kept, marked unattributed, and never
    resolves. Blank turns are skipped.
    """
    try:
        turns = json.loads(content)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ChunkingError(f"transcript {transcript_id}: content is not JSON ({exc})") from exc
    if not isinstance(turns, list):
        raise ChunkingError(f"transcript {transcript_id}: expected a JSON array of turns")
    out: list[Chunk] = []
    for i, turn in enumerate(turns):
        if not isinstance(turn, dict) or not isinstance(turn.get("text"), str):
            raise ChunkingError(f"transcript {transcript_id}: turn {i} has no text")
        text = turn["text"].strip()
        if not text:
            continue
        speaker = turn.get("speaker")
        if speaker is not None and (not isinstance(speaker, str) or not speaker.strip()):
            speaker = None
        if speaker is None:
            body, parties, unattributed = text, (), True
        else:
            body = f"{speaker}: {text}"
            parties, unattributed = ((source, f"{transcript_id}#{speaker}"),), False
        out.append(Chunk(len(out), body, estimate_tokens(body), speaker, parties, unattributed))
    return out

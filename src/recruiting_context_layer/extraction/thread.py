"""A thread or call as the extractor sees it: every chunk, in order, each tagged with who wrote it.

Extraction never sees a single chunk in isolation. The subject is the person the facts are about; a chunk
is marked `by_subject` only when identity resolution says the subject wrote or spoke it.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass

_DELIM = re.compile(r"</?\s*chunk", re.I)


@dataclass(frozen=True)
class ThreadChunk:
    chunk_id: str
    text: str
    author_label: str  # how the chunk's author is shown to the model, e.g. "C-004217" or "C-000012"
    by_subject: bool
    when: str = ""  # ISO date of the message or call, so the model can prefer the most recent statement

    @property
    def suspicious(self) -> bool:
        """The text contains the prompt's own chunk delimiter: an attempt to forge or close a chunk."""
        return bool(_DELIM.search(self.text))


@dataclass(frozen=True)
class Thread:
    subject_label: str  # the label of the person the facts are about
    chunks: tuple[ThreadChunk, ...]

    def chunk_ids(self) -> set[str]:
        return {c.chunk_id for c in self.chunks}

    def by_id(self) -> dict[str, ThreadChunk]:
        return {c.chunk_id: c for c in self.chunks}

    def render(self) -> str:
        parts = [f"SUBJECT: {html.escape(self.subject_label)}", ""]
        esc = lambda x: html.escape(x, quote=True)  # noqa: E731  (text, labels and ids can never close a tag)
        for c in self.chunks:
            role = "SUBJECT" if c.by_subject else "OTHER PERSON"
            parts.append(f'<chunk id="{esc(c.chunk_id)}" author="{esc(c.author_label)}" role="{role}" date="{esc(c.when)}">')
            parts.append(esc(c.text))
            parts.append("</chunk>")
            parts.append("")
        return "\n".join(parts)

"""Normalized transcript records and errors."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

Source = Literal["zoom", "meet", "corecruit"]


@dataclass(frozen=True)
class Turn:
    """One speaker turn.

    start/end are seconds (float). Zoom and CoRecruit: offset from recording
    start. Meet: offset from the earliest startTime in the file (the API gives
    wall-clock times only). speaker is the raw label as given, or None when the
    source carries no label for the cue.
    """

    source: Source
    transcript_id: str
    turn_index: int
    speaker: str | None
    start: float
    end: float
    text: str


class TranscriptError(Exception):
    """Base error. Always carries the file and, when known, the 1-based line."""

    def __init__(self, path: str | Path, message: str, line: int | None = None):
        self.path = str(path)
        self.line = line
        self.message = message
        where = f"{self.path}:{line}" if line is not None else self.path
        super().__init__(f"{where}: {message}")


class MalformedTranscriptError(TranscriptError):
    """The file claims a known format but breaks it."""


class EmptyTranscriptError(TranscriptError):
    """The file is empty or holds no transcript entries."""


class UnknownFormatError(TranscriptError):
    """The file matches none of the supported formats."""

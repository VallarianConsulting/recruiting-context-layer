"""Transcript file importers: Zoom (VTT), Google Meet (API JSON), CoRecruit (JSON)."""

from __future__ import annotations

import json
from pathlib import Path

from .corecruit import import_corecruit
from .meet import import_meet
from .merge import merge_same_speaker
from .models import (
    EmptyTranscriptError,
    MalformedTranscriptError,
    TranscriptError,
    Turn,
    UnknownFormatError,
)
from .zoom import import_zoom

__all__ = [
    "Turn", "TranscriptError", "MalformedTranscriptError", "EmptyTranscriptError",
    "UnknownFormatError", "import_transcript", "import_zoom", "import_meet",
    "import_corecruit", "detect_format", "merge_same_speaker",
]


def detect_format(path: str | Path) -> str:
    """Return "zoom", "meet" or "corecruit" from file content (not the name)."""
    p = Path(path)
    text = p.read_text(encoding="utf-8").lstrip("﻿")
    if not text.strip():
        raise EmptyTranscriptError(p, "file is empty")
    stripped = text.lstrip()
    if stripped.startswith("WEBVTT"):
        return "zoom"
    if stripped[0] in "{[":
        try:
            doc = json.loads(text)
        except json.JSONDecodeError as exc:
            raise MalformedTranscriptError(p, f"invalid JSON: {exc.msg}", exc.lineno) from None
        if isinstance(doc, dict) and "transcriptEntries" in doc:
            return "meet"
        if isinstance(doc, dict) and "segments" in doc:
            return "corecruit"
        if isinstance(doc, list) and doc and isinstance(doc[0], dict) and "participant" in doc[0]:
            return "meet"
    raise UnknownFormatError(p, "not WebVTT, Meet transcriptEntries JSON or CoRecruit JSON", 1)


def import_transcript(path: str | Path, merge: bool = True) -> list[Turn]:
    """Auto-detect the format and return normalized turns."""
    fmt = detect_format(path)
    return {"zoom": import_zoom, "meet": import_meet, "corecruit": import_corecruit}[fmt](path, merge)

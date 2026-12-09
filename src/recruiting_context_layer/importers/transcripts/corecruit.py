"""CoRecruit export (format assumed; unverified against a real export).

No public CoRecruit transcript export specification was found (see
docs/transcript-importers.md). This module reads a JSON shape defined by this
repo, nothing more. Keeping it in one file means a real format is a swap of
this module only.

Assumed shape:
    {"format": "corecruit-export-assumed", "transcript_id": "...",
     "segments": [{"speaker": "Name" | null,
                   "start_seconds": 1.5, "end_seconds": 4.0, "text": "..."}]}
"""

from __future__ import annotations

import json
from pathlib import Path

from .merge import merge_same_speaker
from .models import EmptyTranscriptError, MalformedTranscriptError, Turn

FORMAT_MARKER = "corecruit-export-assumed"


def _num(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def parse_corecruit_json(doc: object, path: str | Path, merge: bool = True) -> list[Turn]:
    path = Path(path)
    if not isinstance(doc, dict) or not isinstance(doc.get("segments"), list):
        raise MalformedTranscriptError(path, "expected object with 'segments' array")
    segs = doc["segments"]
    if not segs:
        raise EmptyTranscriptError(path, "no segments")
    tid = str(doc.get("transcript_id") or path.stem)
    cues = []
    for idx, s in enumerate(segs):
        if not isinstance(s, dict):
            raise MalformedTranscriptError(path, f"segment {idx}: not an object")
        if not _num(s.get("start_seconds")) or not _num(s.get("end_seconds")):
            raise MalformedTranscriptError(path, f"segment {idx}: bad start_seconds/end_seconds")
        if s["end_seconds"] < s["start_seconds"]:
            raise MalformedTranscriptError(path, f"segment {idx}: end before start")
        if not isinstance(s.get("text"), str):
            raise MalformedTranscriptError(path, f"segment {idx}: missing text")
        spk = s.get("speaker")
        if spk is not None and not isinstance(spk, str):
            raise MalformedTranscriptError(path, f"segment {idx}: speaker must be string or null")
        cues.append(Turn("corecruit", tid, idx, spk or None, float(s["start_seconds"]),
                         float(s["end_seconds"]), s["text"].strip()))
    return merge_same_speaker(cues) if merge else cues


def import_corecruit(path: str | Path, merge: bool = True) -> list[Turn]:
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    if not text.strip():
        raise EmptyTranscriptError(p, "file is empty")
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MalformedTranscriptError(p, f"invalid JSON: {exc.msg}", exc.lineno) from None
    return parse_corecruit_json(doc, p, merge)

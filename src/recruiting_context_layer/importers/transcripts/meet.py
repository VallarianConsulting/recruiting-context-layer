"""Google Meet REST API v2 conferenceRecords.transcripts.entries.list output."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from .merge import merge_same_speaker
from .models import EmptyTranscriptError, MalformedTranscriptError, Turn


def _ts(value: object, key: str, path: Path, idx: int) -> datetime:
    if not isinstance(value, str):
        raise MalformedTranscriptError(path, f"entry {idx}: {key} missing or not a string")
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise MalformedTranscriptError(path, f"entry {idx}: bad {key} {value!r}") from None
    if dt.tzinfo is None:
        raise MalformedTranscriptError(path, f"entry {idx}: {key} has no timezone")
    return dt


def parse_meet_json(doc: object, path: str | Path, merge: bool = True) -> list[Turn]:
    path = Path(path)
    if isinstance(doc, dict):
        entries = doc.get("transcriptEntries")
    else:
        entries = doc  # a bare list of entries (several pages concatenated)
    if not isinstance(entries, list):
        raise MalformedTranscriptError(path, "expected 'transcriptEntries' array")
    if not entries:
        raise EmptyTranscriptError(path, "no transcript entries")

    parsed = []
    for idx, e in enumerate(entries):
        if not isinstance(e, dict) or not isinstance(e.get("text"), str):
            raise MalformedTranscriptError(path, f"entry {idx}: missing text")
        parsed.append((e, _ts(e.get("startTime"), "startTime", path, idx),
                       _ts(e.get("endTime"), "endTime", path, idx)))
    origin = min(s for _, s, _ in parsed)

    transcript_id = path.stem
    name = parsed[0][0].get("name")
    if isinstance(name, str) and "/transcripts/" in name:
        transcript_id = name.split("/transcripts/")[1].split("/")[0]

    cues = []
    for idx, (e, s, en) in enumerate(parsed):
        if en < s:
            raise MalformedTranscriptError(path, f"entry {idx}: endTime before startTime")
        cues.append(Turn("meet", transcript_id, idx, e.get("participant") or None,
                         (s - origin).total_seconds(), (en - origin).total_seconds(),
                         e["text"].strip()))
    return merge_same_speaker(cues) if merge else cues


def import_meet(path: str | Path, merge: bool = True) -> list[Turn]:
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    if not text.strip():
        raise EmptyTranscriptError(p, "file is empty")
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise MalformedTranscriptError(p, f"invalid JSON: {exc.msg}", exc.lineno) from None
    return parse_meet_json(doc, p, merge)

"""Zoom cloud-recording transcript (WebVTT, file_type TRANSCRIPT)."""

from __future__ import annotations

import re
from pathlib import Path

from .merge import merge_same_speaker
from .models import EmptyTranscriptError, MalformedTranscriptError, Turn

_TS = r"(?:(\d{1,2}):)?(\d{2}):(\d{2})\.(\d{3})"
_TIMING = re.compile(rf"^{_TS}\s+-->\s+{_TS}(?:\s.*)?$")
_SPEAKER = re.compile(r"^([^:]{1,60}?):\s+(\S.*)$")


def _secs(h: str | None, m: str, s: str, ms: str) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def parse_zoom_vtt(text: str, path: str | Path, merge: bool = True) -> list[Turn]:
    path = Path(path)
    if not text.strip():
        raise EmptyTranscriptError(path, "file is empty")
    lines = text.lstrip("﻿").splitlines()
    first = next((i for i, ln in enumerate(lines) if ln.strip()), 0)
    if not lines[first].startswith("WEBVTT"):
        raise MalformedTranscriptError(path, "missing WEBVTT header", first + 1)

    transcript_id = path.name.split(".")[0] or path.stem
    cues: list[Turn] = []
    i = first + 1
    n = len(lines)
    while i < n:
        if not lines[i].strip():
            i += 1
            continue
        # one block: lines up to the next blank line
        start_i = i
        block: list[str] = []
        while i < n and lines[i].strip():
            block.append(lines[i].strip())
            i += 1
        if block[0].startswith(("NOTE", "STYLE", "REGION")):
            continue
        t_idx = next((k for k, ln in enumerate(block) if "-->" in ln), None)
        if t_idx is None or t_idx > 1:
            raise MalformedTranscriptError(path, "cue has no timing line", start_i + 1)
        if t_idx == 1 and not block[0].isdigit() and "-->" in block[0]:
            raise MalformedTranscriptError(path, "bad cue identifier", start_i + 1)
        line_no = start_i + t_idx + 1
        m = _TIMING.match(block[t_idx])
        if not m:
            raise MalformedTranscriptError(
                path, f"bad timestamp: {block[t_idx]!r}", line_no
            )
        g = m.groups()
        start, end = _secs(*g[:4]), _secs(*g[4:])
        if end < start:
            raise MalformedTranscriptError(path, "cue end is before its start", line_no)
        body = block[t_idx + 1 :]
        if not body:
            raise MalformedTranscriptError(path, "cue has no text", line_no)
        speaker: str | None = None
        sm = _SPEAKER.match(body[0])
        if sm:
            speaker = sm.group(1).strip()
            body = [sm.group(2), *body[1:]]
        cues.append(
            Turn("zoom", transcript_id, len(cues), speaker, start, end, " ".join(body))
        )
    if not cues:
        raise EmptyTranscriptError(path, "WEBVTT file has no cues")
    return merge_same_speaker(cues) if merge else cues


def import_zoom(path: str | Path, merge: bool = True) -> list[Turn]:
    p = Path(path)
    return parse_zoom_vtt(p.read_text(encoding="utf-8"), p, merge)

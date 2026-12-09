"""Merge consecutive cues from the same speaker into one turn."""

from __future__ import annotations

from dataclasses import replace

from .models import Turn


def merge_same_speaker(cues: list[Turn]) -> list[Turn]:
    """Merge adjacent cues with the same non-None speaker.

    The merged turn keeps the first cue's start and the last cue's end (file
    order, not min/max, so out-of-order input stays visible), text joined with a
    space. Cues with speaker None are never merged: nothing says they belong
    together. turn_index is renumbered from 0.
    """
    out: list[Turn] = []
    for cue in cues:
        prev = out[-1] if out else None
        if prev is not None and cue.speaker is not None and prev.speaker == cue.speaker:
            out[-1] = replace(prev, end=cue.end, text=f"{prev.text} {cue.text}")
        else:
            out.append(cue)
    return [replace(t, turn_index=i) for i, t in enumerate(out)]

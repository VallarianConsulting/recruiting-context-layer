"""Citation enforcement. A line that does not cite a known source is dropped, and a number the sources do
not contain is treated as invented."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence

_TAG = re.compile(r"<[^>]*>")
_WS = re.compile(r"\s+")
_NUM = re.compile(r"\d[\d,.]*")


def clean_text(text: str) -> str:
    """Model text as stored: markup removed (so it can never forge a prompt delimiter later), one line."""
    return _WS.sub(" ", _TAG.sub("", str(text))).strip()


def parse_json(text: str):
    """The model's JSON answer; a wrapping ``` fence is tolerated, anything else malformed raises ValueError."""
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", t)
    return json.loads(t)


def _numbers(text: str) -> set[str]:
    out = set()
    for m in _NUM.findall(text):
        n = m.replace(",", "").rstrip(".")
        if n:
            out.add(n)
            if n.endswith("000") and len(n) > 3:
                out.add(n[:-3])      # "294000" is stated as "$294k"
    return out


def enforce(raw: Iterable[Mapping], sources: Mapping[str, str], section: str, limit: int,
            check_numbers: bool = True, allow_numbers_from: str = "") -> tuple[list[tuple[str, tuple[str, ...]]], list[dict]]:
    """Keep the lines that cite at least one known source and state no number the cited sources lack.

    `raw`: model lines, each {"text": str, "citations": [ids]}. `sources`: id -> the text that id stands for. `allow_numbers_from`: extra text whose numbers are
    always allowed (staff-facing labels such as C-004217).
    Returns (kept [(text, citations)], dropped [{section, text, reason}]). Unknown ids are removed from a line;
    a line left with none is dropped.
    """
    kept: list[tuple[str, tuple[str, ...]]] = []
    dropped: list[dict] = []
    for item in raw:
        text = clean_text(item.get("text", "")) if isinstance(item, Mapping) else ""
        cites = item.get("citations") if isinstance(item, Mapping) else None
        if not text:
            dropped.append({"section": section, "text": "", "reason": "empty line"})
            continue
        if not isinstance(cites, Sequence) or isinstance(cites, str) or not cites:
            dropped.append({"section": section, "text": text, "reason": "no citation"})
            continue
        known = tuple(dict.fromkeys(str(c) for c in cites if str(c) in sources))
        if not known:
            dropped.append({"section": section, "text": text, "reason": "cites only unknown ids"})
            continue
        if check_numbers:
            haystack = _numbers(" ".join(sources[c] for c in known) + " " + allow_numbers_from)
            stray = sorted(n for n in _numbers(text) if n not in haystack)
            if stray:
                dropped.append({"section": section, "text": text, "reason": f"number not in cited sources: {stray[0]}"})
                continue
        if len(kept) >= limit:
            dropped.append({"section": section, "text": text, "reason": "over the line limit"})
            continue
        kept.append((text, known))
    return kept, dropped

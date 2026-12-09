"""Pure mapping from Lever objects to rows of the normalized tables. No people rows, no matching."""

from __future__ import annotations

import datetime as dt
from typing import Any


class NormalizeError(ValueError):
    pass


def ts(ms: Any, field: str) -> dt.datetime:
    if isinstance(ms, bool) or not isinstance(ms, int):
        raise NormalizeError(f"{field} must be a millisecond timestamp, got {ms!r}")
    return dt.datetime.fromtimestamp(ms / 1000, tz=dt.timezone.utc)


def _first(values: Any, key: str = "value") -> str | None:
    if not values:
        return None
    if not isinstance(values, list):
        raise NormalizeError(f"expected a list, got {type(values).__name__}")
    v = values[0]
    if isinstance(v, dict):
        v = v.get(key)
    return v if isinstance(v, str) and v else None


def identity_row(opp: dict) -> dict:
    if not isinstance(opp.get("id"), str) or not opp["id"]:
        raise NormalizeError("opportunity has no id")
    name = opp.get("name")
    if name is not None and not isinstance(name, str):
        raise NormalizeError(f"name must be a string, got {name!r}")
    links = opp.get("links") or []
    if not isinstance(links, list):
        raise NormalizeError("links must be a list")
    linkedin = next((u for u in links if isinstance(u, str) and "linkedin.com" in u.lower()), None)
    email = _first(opp.get("emails"))
    return {
        "source_record_id": opp["id"],
        "email": email.lower() if email else None,
        "phone": _first(opp.get("phones")),
        "linkedin_url": linkedin,
        "display_name": name,
        "occurred_at": ts(opp.get("createdAt"), "createdAt"),
    }


def note_rows(opp_id: str, note: dict) -> tuple[dict, dict]:
    """(interaction, document) for one note. The note id is namespaced by its opportunity."""
    nid, text = note.get("id"), note.get("text")
    if not isinstance(nid, str) or not nid:
        raise NormalizeError("note has no id")
    if not isinstance(text, str) or not text.strip():
        raise NormalizeError(f"note {nid} has no text")
    when = ts(note.get("createdAt"), "createdAt")
    srid = f"{opp_id}/{nid}"
    subject = text.strip().splitlines()[0][:120]
    return ({"source_record_id": srid, "occurred_at": when, "subject": subject,
             "participants": [{"source": "lever", "source_record_id": opp_id}]},
            {"source_record_id": srid, "content": text, "occurred_at": when, "title": subject})

"""Stage 1: identity resolution for records that have no person yet."""

from __future__ import annotations

import json
from typing import Any

from ..identity import resolve_records
from ..identity.apply import apply_resolution
from ..identity.records import IdentityRecord, norm_email, norm_linkedin, norm_phone
from ..identity.splink_model import MIN_TRAINING_RECORDS, splink_scorer
from .common import StageResult, rows

# A deleted source record is reduced to a tombstone (every personal field cleared); it carries nothing to resolve.


def _live(alias: str = "") -> str:
    a = f"{alias}." if alias else ""
    return f"({a}display_name is not null or {a}email is not null or {a}phone is not null or {a}linkedin_url is not null)"


def pending_identities(conn: Any) -> int:
    return rows(conn, f"select count(*) from identities where person_id is null and {_live()}")[0][0]


def _values(items: Any) -> list[str]:
    """Strings out of a list of strings or {"value": ...} objects (the two shapes Lever uses)."""
    out = []
    for it in items if isinstance(items, list) else []:
        v = it.get("value") if isinstance(it, dict) else it
        if isinstance(v, str) and v.strip():
            out.append(v)
    return out


def _participant_emails(payload_text: str | None) -> dict[str, str]:
    """name (lower case) -> email, from the participant list some transcript exports carry (CoRecruit)."""
    try:
        doc = json.loads(payload_text or "")
    except ValueError:
        return {}
    parts = doc.get("participants") if isinstance(doc, dict) else None
    return {p["name"].lower(): p["email"] for p in parts or []
            if isinstance(p, dict) and isinstance(p.get("name"), str) and isinstance(p.get("email"), str)}


def load_identity_records(conn: Any) -> list[IdentityRecord]:
    """Every live identity row as the resolver's record type.

    The identity row keeps one email; the landed source record keeps them all, so Lever records contribute every
    email, phone and LinkedIn link in their payload, and a transcript speaker takes the email the export lists for
    their name (when it lists one). More identifiers means more exact-match links and fewer name-only guesses.
    """
    out = []
    for source, srid, kind, name, email, phone, linkedin, at, raw, transcript_text in rows(
            conn, "select i.source, i.source_record_id, i.kind, i.display_name, i.email, i.phone, i.linkedin_url, "
                  "i.occurred_at, i.raw, t.payload->>'text' from identities i "
                  "left join raw_records t on t.record_type = 'transcript' and t.source = i.source "
                  "and t.source_record_id = i.raw->>'transcript_id' "
                  f"where {_live('i')} "
                  "order by i.source, i.source_record_id"):
        raw = raw if isinstance(raw, dict) else {}
        emails = [e for e in (norm_email(x) for x in [email, *_values(raw.get("emails"))]) if e]
        if kind == "transcript_speaker" and name:
            extra = norm_email(_participant_emails(transcript_text).get(name.lower()))
            if extra:
                emails.append(extra)
        phones = [p for p in [phone, *_values(raw.get("phones"))] if p]
        links = [u for u in [linkedin, *[x for x in _values(raw.get("links")) if "linkedin.com" in x.lower()]] if u]
        out.append(IdentityRecord(
            source=source, source_record_id=srid, kind=kind, display_name=name,
            emails=tuple(dict.fromkeys(emails)), phone=norm_phone(phones[0]) if phones else None,
            linkedin_url=norm_linkedin(links[0]) if links else None, occurred_at=at.isoformat() if at else None))
    return out


def resolve_new_identities(conn: Any, *, scorer: Any = "auto", actor: str = "pipeline") -> StageResult:
    """Resolve the identity table and write people, links, redirects, the audit log and the review queue.

    Runs only when some identity has no person yet; resolution then covers every live identity, so a new
    record can join an existing person (the apply layer keeps ids stable: the earliest person survives a merge,
    absorbed ids redirect forever). With nothing unresolved it does nothing, so a re-run is a no-op.

    ``scorer``: "auto" (Splink when there are enough records to train it, else exact-identifier rules only),
    "deterministic", a callable ``scorer(records, union_find)``, or None for rules only.
    """
    result = StageResult("identity")
    pending = pending_identities(conn)
    result.details["pending"] = pending
    if not pending:
        result.skipped_reason = "no identity without a person"
        return result
    records = load_identity_records(conn)
    if scorer == "auto":
        use = splink_scorer if len(records) >= MIN_TRAINING_RECORDS else None
        result.details["scorer"] = "splink" if use else "deterministic (fewer records than Splink needs to train)"
    elif scorer in (None, "deterministic"):
        use = None
        result.details["scorer"] = "deterministic"
    else:
        use = scorer
        result.details["scorer"] = "custom"
    resolution = resolve_records(records, scorer=use)
    with conn.transaction():
        summary = apply_resolution(conn, resolution, actor=actor)
    result.processed = pending
    result.details.update(clusters=summary["clusters"], people_created=summary["people_created"],
                          merges=len(summary["merges"]), splits=len(summary["splits"]),
                          review_queued=summary["review_queued"])
    return result

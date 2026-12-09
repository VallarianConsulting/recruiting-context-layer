"""Identity records: one per person-mention in a source system.

The shape mirrors what the M2 connectors emit (and what the M1 ground truth's
identity observations carry), so resolution runs on connector output without
knowing where it came from. Record ids follow the same scheme as the ground
truth's observations, which is what lets the eval grade a resolution against
`clusters.jsonl` key for key:

- lever:       the candidate record id
- gmail:       "{message_id}:from" / "{message_id}:to" (":to:{j}" when a
               message carries more than one receiver)
- calendar:    "{event_id}:att:{j}"
- zoom/corecruit: "{transcript_id}:spk:{idx}" — idx is the zero-based position
               of the speaker among the distinct speakers of that transcript,
               in first-appearance order.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class IdentityRecord:
    source: str
    source_record_id: str
    kind: str
    display_name: str | None = None
    emails: tuple[str, ...] = ()
    phone: str | None = None
    linkedin_url: str | None = None
    occurred_at: str | None = None

    @property
    def key(self) -> tuple[str, str]:
        return (self.source, self.source_record_id)

    @property
    def first_name(self) -> str:
        return _name_parts(self.display_name)[0]

    @property
    def surname(self) -> str:
        return _name_parts(self.display_name)[1]


_PUNCT = re.compile(r"[^a-z']", re.UNICODE)


def _name_parts(display_name: str | None) -> tuple[str, str]:
    """Split a display name into (first, surname), lowercased and stripped.

    "R. Smith" -> ("r", "smith"); single-token names yield ("token", "").
    """
    if not display_name:
        return ("", "")
    toks = [t for t in re.split(r"\s+", display_name.strip()) if t]
    if not toks:
        return ("", "")
    first = _PUNCT.sub("", toks[0].lower())
    last = _PUNCT.sub("", toks[-1].lower()) if len(toks) > 1 else ""
    return (first, last)


def norm_email(email: str | None) -> str | None:
    if not email:
        return None
    e = email.strip().lower()
    return e or None


def norm_phone(phone: str | None) -> str | None:
    if not phone:
        return None
    digits = re.sub(r"\D", "", phone)
    return digits or None


def norm_linkedin(url: str | None) -> str | None:
    if not url:
        return None
    u = url.strip().lower().rstrip("/")
    return u or None


def _jsonl(path: Path):
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                yield json.loads(line)


def load_world_records(world_dir: str | Path) -> list[IdentityRecord]:
    """Load every person-mention from a generated world directory.

    This is the loader the eval grades with; an M2 connector writing the same
    files produces the same records.
    """
    root = Path(world_dir)
    records: list[IdentityRecord] = []

    # --- Lever: one candidate_record per candidate, carrying every email ---
    lever_dir = root / "lever"
    if (lever_dir / "candidates.jsonl").exists():
        for d in _jsonl(lever_dir / "candidates.jsonl"):
            emails = tuple(
                e for e in (norm_email(x.get("value")) for x in d.get("emails", [])) if e
            )
            phones = [p.get("value") for p in d.get("phoneNumbers", []) if p.get("value")]
            linkedin = None
            for u in d.get("urls", []):
                val = u.get("value", "")
                if u.get("related_type") == "profile" and "linkedin.com" in val:
                    linkedin = norm_linkedin(val)
                    break
            records.append(IdentityRecord(
                source="lever",
                source_record_id=d["id"],
                kind="candidate_record",
                display_name=d.get("name"),
                emails=emails,
                phone=norm_phone(phones[0]) if phones else None,
                linkedin_url=linkedin,
                occurred_at=None,
            ))

    # --- Gmail: one message_participant per from/to participant ---
    messages = root / "gmail" / "messages.jsonl"
    if messages.exists():
        for d in _jsonl(messages):
            mid = d["id"]
            frm = d.get("from") or {}
            records.append(IdentityRecord(
                source="gmail",
                source_record_id=f"{mid}:from",
                kind="message_participant",
                display_name=frm.get("name"),
                emails=(norm_email(frm.get("email")),) if frm.get("email") else (),
                occurred_at=d.get("date"),
            ))
            receivers = d.get("to") or []
            for j, t in enumerate(receivers):
                rid = f"{mid}:to" if len(receivers) == 1 else f"{mid}:to:{j}"
                records.append(IdentityRecord(
                    source="gmail",
                    source_record_id=rid,
                    kind="message_participant",
                    display_name=t.get("name"),
                    emails=(norm_email(t.get("email")),) if t.get("email") else (),
                    occurred_at=d.get("date"),
                ))

    # --- Calendar: one event_attendee per attendee ---
    events = root / "calendar" / "events.jsonl"
    if events.exists():
        for d in _jsonl(events):
            for j, a in enumerate(d.get("attendees", [])):
                records.append(IdentityRecord(
                    source="calendar",
                    source_record_id=f"{d['id']}:att:{j}",
                    kind="event_attendee",
                    display_name=a.get("displayName"),
                    emails=(norm_email(a.get("email")),) if a.get("email") else (),
                    occurred_at=d.get("start"),
                ))

    # --- Transcripts: one transcript_speaker per distinct speaker ---
    for vendor, pattern in (("zoom", "*.vtt"), ("corecruit", "*.json")):
        tdir = root / vendor / "transcripts"
        if not tdir.exists():
            continue
        for path in sorted(tdir.glob(pattern)):
            transcript_id = path.stem
            if vendor == "zoom":
                speakers, email_by_name = _zoom_speakers(path)
            else:
                speakers, email_by_name = _corecruit_speakers(path)
                transcript_id = json.loads(path.read_text(encoding="utf-8"))["transcript_id"]
            for idx, name in enumerate(speakers):
                records.append(IdentityRecord(
                    source=vendor,
                    source_record_id=f"{transcript_id}:spk:{idx}",
                    kind="transcript_speaker",
                    display_name=name,
                    emails=(norm_email(email_by_name.get(name.lower())),)
                    if email_by_name.get(name.lower()) else (),
                    occurred_at=None,
                ))
    return records


def _zoom_speakers(path: Path) -> tuple[list[str], dict[str, str]]:
    """Distinct speaker names in first-appearance order; VTT carries no emails.

    Parsed with the repo's own Zoom importer — the format contract lives in
    one place, so generator and loader cannot drift apart.
    """
    from recruiting_context_layer.importers.transcripts import zoom as zoom_imp

    turns = zoom_imp.parse_zoom_vtt(path.read_text(encoding="utf-8"), path, merge=False)
    speakers: list[str] = []
    seen: set[str] = set()
    for turn in turns:
        if turn.speaker and turn.speaker not in seen:
            seen.add(turn.speaker)
            speakers.append(turn.speaker)
    return speakers, {}


def _corecruit_speakers(path: Path) -> tuple[list[str], dict[str, str]]:
    """Distinct speaker names in first-appearance order; participants carry
    emails, matched on the exact display name (case-insensitive)."""
    d = json.loads(path.read_text(encoding="utf-8"))
    speakers: list[str] = []
    seen: set[str] = set()
    for seg in d.get("segments", []):
        name = seg.get("speaker")
        if name and name not in seen:
            seen.add(name)
            speakers.append(name)
    email_by_name = {
        p["name"].lower(): p["email"]
        for p in d.get("participants", [])
        if p.get("name") and p.get("email")
    }
    return speakers, email_by_name
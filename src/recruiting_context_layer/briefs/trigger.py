"""Find calendar meetings in the next N hours with a resolved candidate, and (re)generate their briefs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ..extraction.client import LLMClient
from .config import BriefConfig, SpendCapExceeded, SpendTracker
from .generate import build_candidate_brief
from .loaders import load_bundle, resolve_person
from .store import log_run, save_brief, tracker_from_db


@dataclass(frozen=True)
class Meeting:
    interaction_id: str
    person_id: str
    id_code: str
    occurred_at: datetime
    subject: str


def upcoming_meetings(conn: Any, now: datetime, hours: float) -> list[Meeting]:
    """Meetings with `now <= occurred_at < now + hours` that have a resolved, undeleted candidate attendee.
    Attendees that identity resolution has not linked to a person are skipped (never guessed). Merged people
    resolve to the surviving id. A candidate in two meetings in the window appears once, at the earliest."""
    rows = conn.execute(
        "select i.id::text, p.id::text, p.id_code, i.occurred_at, coalesce(i.subject, '') "
        "from interactions i, jsonb_array_elements(i.participants) part "
        "join identities idn on idn.source = part->>'source' and idn.source_record_id = part->>'source_record_id' "
        "join people p on p.id = idn.person_id "
        "where i.kind = 'meeting' and i.occurred_at >= %s and i.occurred_at < %s "
        "and p.kind = 'candidate' and p.deleted_at is null order by i.occurred_at, i.id",
        (now, now + timedelta(hours=hours))).fetchall()
    seen: dict[str, Meeting] = {}
    for iid, pid, code, at, subject in rows:
        pid = resolve_person(conn, pid)
        seen.setdefault(pid, Meeting(iid, pid, code, at, subject))
    return list(seen.values())


def needs_brief(conn: Any, person_id: str) -> bool:
    """No brief yet, or something about the person changed after the brief was generated."""
    row = conn.execute("select generated_at from candidate_briefs where person_id = %s::uuid", (person_id,)).fetchone()
    if row is None:
        return True
    newer = conn.execute(
        "select exists (select 1 from chunks c where c.person_ids @> array[%s::uuid] and c.created_at > %s) "
        "or exists (select 1 from extractions e where e.person_id = %s::uuid and e.created_at > %s)",
        (person_id, row[0], person_id, row[0])).fetchone()[0]
    return bool(newer)


@dataclass(frozen=True)
class TriggerResult:
    meeting: Meeting
    status: str            # generated | fresh | failed | cap_reached
    detail: str = ""


def run_trigger(conn: Any, now: datetime, client_factory: Callable[[], LLMClient], cfg: BriefConfig | None = None,
                reason: str = "meeting", force: bool = False, spend: SpendTracker | None = None) -> list[TriggerResult]:
    """Generate the brief for every candidate with a meeting in the window whose brief is missing or stale
    (or all of them with `force`). One failure never stops the others; hitting the spend cap stops the run."""
    cfg = cfg or BriefConfig()
    spend = spend or tracker_from_db(conn, cfg.spend_cap_usd)
    results: list[TriggerResult] = []
    client = None
    for m in upcoming_meetings(conn, now, cfg.window_hours):
        if not force and not needs_brief(conn, m.person_id):
            results.append(TriggerResult(m, "fresh"))
            continue
        try:
            client = client or client_factory()
            doc = build_candidate_brief(load_bundle(conn, m.person_id, cfg.max_chunks), client, cfg, spend)
            save_brief(conn, doc, reason, m.interaction_id)
            results.append(TriggerResult(m, "generated", f"{len(doc.cited_ids())} sources cited, "
                                                         f"{len(doc.dropped)} lines dropped"))
        except SpendCapExceeded as exc:
            log_run(conn, None, "candidate_brief", m.person_id, cfg.model, reason, "skipped", str(exc))
            results.append(TriggerResult(m, "cap_reached", str(exc)))
            break
        except Exception as exc:    # noqa: BLE001 - one bad person must not stop the batch; the run log keeps it
            log_run(conn, None, "candidate_brief", m.person_id, cfg.model, reason, "failed", f"{type(exc).__name__}: {exc}")
            results.append(TriggerResult(m, "failed", f"{type(exc).__name__}: {exc}"))
    return results

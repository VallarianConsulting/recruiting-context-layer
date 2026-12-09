"""Sync health: per source, the status, the last sync, what is new, whether counts match, and the failed items."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .db import q, q1
from .people import ago, queued_count

log = logging.getLogger("rcl.admin")


@dataclass(frozen=True)
class Source:
    key: str
    label: str
    sources: tuple[str, ...]        # values of raw_records.source / sync_state.source / dead_letter.source
    runnable: bool = True
    slow_after_minutes: int = 60    # "Slow" when the last sync is older than this (about 1.5 to 2 schedule periods)


# The schedules (docs/orchestration.md): Lever every 15 minutes, transcripts every 30, the pipeline hourly.
SOURCES = (
    Source("lever", "Lever", ("lever",), slow_after_minutes=30),
    Source("gmail", "Gmail", ("gmail",), runnable=False, slow_after_minutes=30),
    Source("calendar", "Google Calendar", ("calendar",), runnable=False, slow_after_minutes=30),
    Source("transcripts", "Interview transcripts", ("zoom", "meet", "corecruit", "transcripts"), slow_after_minutes=45),
    Source("scores", "Candidate scores", ("pipeline", "scores"), slow_after_minutes=120),
)
BY_KEY = {s.key: s for s in SOURCES}


def _failed_items(conn: Any, src: Source) -> list[dict]:
    items = [{"where": r["source"], "item": r["source_record_id"] or "(no record id)", "error": r["error"],
              "attempts": r["attempts"], "at": r["created_at"]}
             for r in q(conn, "select source, source_record_id, error, attempts, created_at from dead_letter "
                              "where source = any(%s) and resolved_at is null order by created_at desc limit 200", (list(src.sources),))]
    if src.key == "scores":
        items += [{"where": r["stage"], "item": r["key"], "error": r["detail"] or "failed", "attempts": 1, "at": r["updated_at"]}
                  for r in q(conn, "select stage, key, detail, updated_at from pipeline_state where status = 'failed' "
                                   "order by updated_at desc limit 200")]
    return items


def _transcript_counts(conn: Any) -> tuple[int, int]:
    """(files the source directory last showed, transcripts landed): the connector's manifest against raw_records."""
    seen: set[str] = set()
    for r in q(conn, "select cursor from sync_state where cursor is not null and source = any(%s)", (list(BY_KEY["transcripts"].sources),)):
        try:
            m = json.loads(r["cursor"])
        except ValueError:
            continue
        if isinstance(m, dict) and m.get("kind") == "transcript-manifest":
            seen |= {e["record_id"] for e in m["files"].values()}
    landed = q1(conn, "select count(*) as n from raw_records where source = any(%s) and record_type = 'transcript' and deleted_at is null",
                (list(BY_KEY["transcripts"].sources),))["n"]
    return len(seen), landed


CHECK_STAGE = "source_check"


def stored_check(conn: Any, key: str) -> dict | None:
    """The last "do the landed rows match the source's own count" result a connector or Run now stored, if any."""
    row = q1(conn, "select detail from pipeline_state where stage = %s and key = %s", (CHECK_STAGE, key))
    try:
        return json.loads(row["detail"]) if row and row["detail"] else None
    except ValueError:
        return None


def save_check(conn: Any, key: str, match: bool, detail: str) -> None:
    """Remember a count check (pipeline_state, stage ``source_check``) so the screen shows it after a restart."""
    conn.execute("insert into pipeline_state (stage, key, signature, status, detail) values (%s, %s, %s, 'ok', %s) "
                 "on conflict (stage, key) do update set signature = excluded.signature, detail = excluded.detail, updated_at = now()",
                 (CHECK_STAGE, key, "match" if match else "mismatch", json.dumps({"match": match, "detail": detail})))


def _check_text(check: dict | None) -> str:
    if not check:
        return "Not checked yet"
    return "Yes" if check["match"] else f"No ({check['detail']})"


def source_row(conn: Any, src: Source, stale_minutes: int | None) -> dict:
    srcs = list(src.sources)
    if src.key == "scores":
        last = q1(conn, "select extract(epoch from now() - max(updated_at)) as age from pipeline_state where stage = 'rescore'")
        new = q1(conn, "select count(*) as n from scores where scored_at >= now() - interval '1 day'")["n"]
        has_data = q1(conn, "select exists (select 1 from scores) as x")["x"]
        n_open = q1(conn, "select count(*) as n from searches where status = 'open'")["n"]
        n_scored = q1(conn, "select count(distinct s.search_id) as n from scores s join searches x on x.id = s.search_id and x.status = 'open'")["n"]
        matches = "Yes" if n_open == n_scored else f"No ({n_scored} of {n_open} open searches)"
        if not n_open:
            matches = "No open searches"
    else:
        sync = q1(conn, "select extract(epoch from now() - max(last_success_at)) as age from sync_state where source = any(%s)", (srcs,))
        last = sync
        raw = q1(conn, "select count(*) filter (where fetched_at >= now() - interval '1 day') as new, count(*) as n "
                       "from raw_records where source = any(%s)", (srcs,))
        new, has_data = raw["new"], raw["n"] > 0 or last["age"] is not None
        if src.key == "transcripts":
            seen, landed = _transcript_counts(conn)
            matches = "Yes" if seen == landed else f"No ({landed} of {seen})"
            if not has_data:
                matches = "Not connected"
        elif has_data:
            matches = _check_text(stored_check(conn, src.key))
        else:
            matches = "Not connected"
    age = last["age"] if last else None
    failed = _failed_items(conn, src)
    if failed:
        status, pill = f"{len(failed)} failed item{'s' if len(failed) != 1 else ''}", "bad"
    elif not has_data and age is None:
        status, pill = "Not connected", "warn"
    elif age is None or age > (stale_minutes or src.slow_after_minutes) * 60:
        status, pill = "Slow", "warn"
    else:
        status, pill = "Healthy", "ok"
    return {"key": src.key, "label": src.label, "status": status, "pill": pill, "last": ago(age) if age is not None else "never",
            "new": f"{new:,}", "matches": matches, "failed": len(failed), "runnable": src.runnable}


def sync_health(conn: Any, stale_minutes: int | None) -> dict:
    cards = q1(conn, "select (select count(*) from people where deleted_at is null and not exists "
                     "  (select 1 from person_redirects r where r.old_person_id = people.id)) as people, "
                     "(select count(*) from interactions) as conversations")
    rows = [source_row(conn, s, stale_minutes) for s in SOURCES]
    return {"people": cards["people"], "conversations": cards["conversations"], "waiting": queued_count(conn),
            "failed": sum(r["failed"] for r in rows), "rows": rows}


def failures(conn: Any, key: str) -> list[dict]:
    return _failed_items(conn, BY_KEY[key])


# --------------------------------------------------------------------------------------------------- Run now

@dataclass
class RunBoard:
    """What each source's last "Run now" did. Runs go on a background thread unless ``inline``."""
    inline: bool = False
    state: dict[str, dict] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def start(self, key: str, work: Callable[[], str]) -> str:
        with self._lock:
            if self.state.get(key, {}).get("state") == "running":
                return "already running"
            self.state[key] = {"state": "running", "message": "started"}

        def go() -> None:
            try:
                msg = work()
                self.state[key] = {"state": "done", "message": msg}
            except Exception as exc:   # shown on the screen; the traceback goes to the server log
                log.exception("Run now for %s failed", key)
                self.state[key] = {"state": "failed", "message": f"{type(exc).__name__}: {str(exc)[:300]}"}

        if self.inline:
            go()
        else:
            threading.Thread(target=go, daemon=True, name=f"rcl-admin-run-{key}").start()
        return "started"

    def notices(self) -> list[dict]:
        return [{"key": k, "label": BY_KEY[k].label, **v} for k, v in self.state.items()]

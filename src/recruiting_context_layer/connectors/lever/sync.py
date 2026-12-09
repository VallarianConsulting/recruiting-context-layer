"""Backfill + incremental sync of Lever into the landing zone and the normalized tables.

Listing order is newest-created-first, not by updatedAt, so the watermark can only be advanced once
a whole listing has been read. Within a run the position is the `sync_state.cursor` (JSON), committed
with each page; a crash resumes from it. The watermark moves in the transaction of the LAST page.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import psycopg
from psycopg.types.json import Jsonb

from .client import LeverClient, LeverRateLimited
from .normalize import NormalizeError, identity_row, note_rows, ts

SOURCE = "lever"
SAFETY_MARGIN_MS = 60_000  # clock-skew / in-flight-edit allowance below the run start


@dataclass
class SyncResult:
    status: str = "ok"  # ok | rate_limited
    pages: int = 0
    opportunities: int = 0
    notes: int = 0
    raw_written: int = 0
    dead_lettered: int = 0
    deleted: int = 0
    error: str | None = None


def payload_hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _dead_letter(conn, record_id: str | None, payload, error: str) -> None:
    hit = conn.execute(
        "update dead_letter set attempts = attempts + 1, error = %s, payload = %s "
        "where source = %s and source_record_id is not distinct from %s and resolved_at is null returning 1",
        (error, Jsonb(payload), SOURCE, record_id)).fetchone()
    if not hit:
        conn.execute("insert into dead_letter (source, source_record_id, payload, error) values (%s,%s,%s,%s)",
                     (SOURCE, record_id, Jsonb(payload), error))


def _raw_upsert(conn, rid: str, rtype: str, payload: dict, updated_ms: int | None) -> bool:
    """True when the row is new or its payload changed; an identical re-delivery writes nothing."""
    row = conn.execute(
        "insert into raw_records (source, source_record_id, record_type, payload, payload_hash, source_updated_at) "
        "values (%s,%s,%s,%s,%s, case when %s::bigint is null then null else to_timestamp(%s::double precision/1000.0) end) "
        "on conflict (source, source_record_id, record_type) do update set payload = excluded.payload, "
        "payload_hash = excluded.payload_hash, source_updated_at = excluded.source_updated_at, "
        "fetched_at = now(), deleted_at = null "
        "where raw_records.payload_hash is distinct from excluded.payload_hash returning 1",
        (SOURCE, rid, rtype, Jsonb(payload), payload_hash(payload), updated_ms, updated_ms)).fetchone()
    return row is not None


def _upsert_identity(conn, r: dict, raw: dict) -> None:
    conn.execute(
        "insert into identities (source, source_record_id, kind, email, phone, linkedin_url, display_name, occurred_at, raw) "
        "values ('lever', %(source_record_id)s, 'candidate_record', %(email)s, %(phone)s, %(linkedin_url)s, "
        "%(display_name)s, %(occurred_at)s, %(raw)s) "
        "on conflict (source, source_record_id) do update set email = excluded.email, phone = excluded.phone, "
        "linkedin_url = excluded.linkedin_url, display_name = excluded.display_name, "
        "occurred_at = excluded.occurred_at, raw = excluded.raw, updated_at = now()",
        {**r, "raw": Jsonb(raw)})


def _upsert_note(conn, interaction: dict, document: dict) -> None:
    iid = conn.execute(
        "insert into interactions (kind, occurred_at, subject, participants, source, source_record_id) "
        "values ('call_note', %(occurred_at)s, %(subject)s, %(participants)s, 'lever', %(source_record_id)s) "
        "on conflict (source, source_record_id) do update set occurred_at = excluded.occurred_at, "
        "subject = excluded.subject, participants = excluded.participants returning id",
        {**interaction, "participants": Jsonb(interaction["participants"])}).fetchone()[0]
    conn.execute(
        "insert into documents (interaction_id, source, source_record_id, format, title, content, occurred_at) "
        "values (%s, 'lever', %s, 'plain', %s, %s, %s) "
        "on conflict (source, source_record_id) where source_record_id is not null do update set "
        "interaction_id = excluded.interaction_id, title = excluded.title, content = excluded.content, "
        "occurred_at = excluded.occurred_at",
        (iid, document["source_record_id"], document["title"], document["content"], document["occurred_at"]))


def _unresolved(conn, rid: str) -> bool:
    return conn.execute("select 1 from dead_letter where source = %s and source_record_id = %s and resolved_at is null",
                        (SOURCE, rid)).fetchone() is not None


def _resolve(conn, rid: str) -> None:
    conn.execute("update dead_letter set resolved_at = now() where source = %s and source_record_id = %s "
                 "and resolved_at is null", (SOURCE, rid))


def _drop_notes(conn, srids: list[str]) -> None:
    if srids:
        conn.execute("delete from documents where source = 'lever' and source_record_id = any(%s)", (srids,))
        conn.execute("delete from interactions where source = 'lever' and source_record_id = any(%s)", (srids,))


def _land_opportunity(conn, opp: dict, notes: list[dict], res: SyncResult) -> None:
    oid = opp.get("id")
    if not isinstance(oid, str) or not oid:
        _dead_letter(conn, None, opp, "opportunity has no id")
        res.dead_lettered += 1
        return
    changed = _raw_upsert(conn, oid, "opportunity", opp, opp.get("updatedAt") if isinstance(opp.get("updatedAt"), int) else None)
    res.raw_written += changed
    if changed or _unresolved(conn, oid):
        try:
            with conn.transaction():
                _upsert_identity(conn, identity_row(opp), opp)
            _resolve(conn, oid)
        except (NormalizeError, psycopg.Error) as exc:
            _dead_letter(conn, oid, opp, f"{type(exc).__name__}: {exc}")
            res.dead_lettered += 1
    # notes: land each, normalize changed ones, and retire notes that disappeared at the source
    keep = set()
    for n in notes:
        nid = n.get("id")
        if not isinstance(nid, str) or not nid:
            _dead_letter(conn, f"{oid}/", n, "note has no id")
            res.dead_lettered += 1
            continue
        srid = f"{oid}/{nid}"
        keep.add(srid)
        n_changed = _raw_upsert(conn, srid, "note", n, n.get("createdAt") if isinstance(n.get("createdAt"), int) else None)
        res.raw_written += n_changed
        res.notes += 1
        if n_changed or _unresolved(conn, srid):
            try:
                with conn.transaction():
                    _upsert_note(conn, *note_rows(oid, n))
                _resolve(conn, srid)
            except (NormalizeError, psycopg.Error) as exc:
                _dead_letter(conn, srid, n, f"{type(exc).__name__}: {exc}")
                res.dead_lettered += 1
    gone = [r[0] for r in conn.execute(
        "update raw_records set deleted_at = now() where source = %s and record_type = 'note' "
        "and starts_with(source_record_id, %s) and deleted_at is null and not (source_record_id = any(%s)) "
        "returning source_record_id", (SOURCE, f"{oid}/", list(keep))).fetchall()]
    _drop_notes(conn, gone)


def _apply_deletes(conn, deleted: list[dict], res: SyncResult) -> None:
    """Soft-delete in raw_records; in the normalized tables the candidate's notes are removed and the
    identity is reduced to a tombstone (personal fields cleared, raw replaced by a deleted marker)."""
    for d in deleted:
        oid, at = d.get("id"), d.get("deletedAt")
        if not isinstance(oid, str) or not isinstance(at, int):
            continue
        hit = conn.execute(
            "update raw_records set deleted_at = to_timestamp(%s::double precision/1000.0) where source = %s "
            "and record_type = 'opportunity' and source_record_id = %s and deleted_at is null returning 1",
            (at, SOURCE, oid)).fetchone()
        if not hit:
            continue
        res.deleted += 1
        notes = [r[0] for r in conn.execute(
            "update raw_records set deleted_at = to_timestamp(%s::double precision/1000.0) where source = %s "
            "and record_type = 'note' and starts_with(source_record_id, %s) and deleted_at is null "
            "returning source_record_id", (at, SOURCE, f"{oid}/")).fetchall()]
        _drop_notes(conn, notes)
        conn.execute(
            "update identities set email = null, phone = null, linkedin_url = null, display_name = null, "
            "raw = %s, updated_at = now() where source = 'lever' and source_record_id = %s",
            (Jsonb({"deleted": True, "deletedAt": at}), oid))


def _load_state(conn) -> tuple[dict, int | None]:
    row = conn.execute("select cursor, floor(extract(epoch from watermark) * 1000 + 0.5)::bigint "
                       "from sync_state where source = %s", (SOURCE,)).fetchone()
    if not row:
        return {}, None
    return (json.loads(row[0]) if row[0] else {}), row[1]


def _save_state(conn, *, cursor: dict | None, watermark_ms: int | None, seen: int, finished: bool) -> None:
    conn.execute(
        "insert into sync_state (source, cursor, watermark, last_success_at, records_seen) "
        "values (%(s)s, %(c)s, case when %(w)s::bigint is null then null else to_timestamp(%(w)s::double precision/1000.0) end, "
        "case when %(f)s then now() end, %(n)s) "
        "on conflict (source) do update set cursor = excluded.cursor, "
        "watermark = coalesce(excluded.watermark, sync_state.watermark), "
        "last_success_at = case when %(f)s then now() else sync_state.last_success_at end, "
        "records_seen = sync_state.records_seen + excluded.records_seen, updated_at = now()",
        {"s": SOURCE, "c": json.dumps(cursor) if cursor else None, "w": watermark_ms, "f": finished, "n": seen})


def run_sync(conn, client: LeverClient, *, page_size: int = 100,
             now_ms: Callable[[], int] = lambda: int(time.time() * 1000),
             on_page: Callable[[int], None] | None = None) -> SyncResult:
    """One sync run: resumes an interrupted run if the cursor says so, else starts a backfill
    (no watermark) or an incremental pass (updated_at_start = watermark). Errors other than rate
    limiting (bad key, unreachable) propagate before anything is written for that page."""
    conn.autocommit = True
    res = SyncResult()
    cur, watermark = _load_state(conn)
    if not cur:
        cur = {"offset": None, "since": watermark, "run_max": None, "started": now_ms()}
    try:
        while True:
            params = {"updated_at_start": cur["since"]} if cur["since"] is not None else {}
            body = client.get("/opportunities", {**params, "confidentiality": "all", "limit": page_size,
                                                      **({"offset": cur["offset"]} if cur["offset"] else {})})
            items = body.get("data", [])
            nxt = body.get("next") if body.get("hasNext") else None
            notes = {o["id"]: client.all(f"/opportunities/{o['id']}/notes")
                     for o in items if isinstance(o.get("id"), str)}
            run_max = max([cur["run_max"] or 0] + [o["updatedAt"] for o in items
                                                   if isinstance(o.get("updatedAt"), int)]) or None
            deleted = client.all("/opportunities/deleted") if nxt is None else []
            with conn.transaction():
                for o in items:
                    _land_opportunity(conn, o, notes.get(o.get("id"), []), res)
                if nxt is None:
                    _apply_deletes(conn, deleted, res)
                    wm = max([m for m in (cur["since"], run_max and min(run_max, cur["started"] - SAFETY_MARGIN_MS))
                              if m is not None], default=None)
                    _save_state(conn, cursor=None, watermark_ms=wm, seen=len(items), finished=True)
                else:
                    cur = {**cur, "offset": nxt, "run_max": run_max}
                    _save_state(conn, cursor=cur, watermark_ms=None, seen=len(items), finished=False)
            res.pages += 1
            res.opportunities += len(items)
            if on_page:
                on_page(res.pages)
            if nxt is None:
                return res
    except LeverRateLimited as exc:
        _dead_letter(conn, exc.path, None, str(exc))
        res.status, res.error, res.dead_lettered = "rate_limited", str(exc), res.dead_lettered + 1
        return res


def reconcile(conn, client: LeverClient) -> dict[str, dict]:
    """Source count vs non-deleted raw_records count, per record type."""
    opps = client.all("/opportunities", {"confidentiality": "all"})
    n_notes = sum(len(client.all(f"/opportunities/{o['id']}/notes")) for o in opps)
    out = {}
    for rtype, src in (("opportunity", len(opps)), ("note", n_notes)):
        landed = conn.execute("select count(*) from raw_records where source = %s and record_type = %s "
                              "and deleted_at is null", (SOURCE, rtype)).fetchone()[0]
        out[rtype] = {"source": src, "landed": landed, "match": src == landed}
    return out

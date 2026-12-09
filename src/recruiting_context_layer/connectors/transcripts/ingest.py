"""Directory ingest for transcript exports (Zoom VTT, Meet entries JSON, CoRecruit JSON).

Per file, in ONE transaction: raw_records (untouched file text + provenance), one interaction,
one document (normalized turns as JSON) and one transcript_speaker identity per distinct speaker,
plus the bookmark (sync_state.cursor, a manifest of relative path -> fingerprint). Because the
bookmark moves in the same transaction as the data, a crash can never leave it ahead of the data.
See docs/connectors-transcripts.md.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

from recruiting_context_layer.importers.transcripts import (
    TranscriptError,
    detect_format,
    import_transcript,
)

RECORD_TYPE = "transcript"
SIDECAR_SUFFIX = ".meta.json"
UNKNOWN_SOURCE = "transcripts"  # dead_letter source when the vendor cannot be detected


class IngestError(Exception):
    """Ingest could not start (bad directory, database unreachable). Nothing was written."""


@dataclass
class IngestResult:
    ingested: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    dead_lettered: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _occurred_at(path: Path) -> tuple[datetime, str, bytes]:
    """Meeting time: the sidecar `<file>.meta.json` {"occurred_at": ISO-8601 with zone} wins,
    else the file's mtime. Returns (time, "sidecar"|"mtime", sidecar bytes for the fingerprint)."""
    sidecar = path.with_name(path.name + SIDECAR_SUFFIX)
    if sidecar.exists():
        raw = sidecar.read_bytes()
        try:
            value = json.loads(raw)["occurred_at"]
            when = datetime.fromisoformat(value)
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"{sidecar.name}: needs {{\"occurred_at\": <ISO 8601 with time zone>}} ({exc})") from None
        if when.tzinfo is None:
            raise ValueError(f"{sidecar.name}: occurred_at {value!r} has no time zone")
        return when, "sidecar", raw
    return datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc), "mtime", b""


def _load_manifests(conn) -> dict[str, dict[str, dict]]:
    out: dict[str, dict[str, dict]] = {}
    for source, cursor in conn.execute("select source, cursor from sync_state where cursor is not null"):
        try:
            manifest = json.loads(cursor)
        except ValueError:
            continue
        if isinstance(manifest, dict) and manifest.get("kind") == "transcript-manifest":
            out[source] = manifest["files"]
    return out


def _save_manifest(conn, source: str, files: dict[str, dict]) -> None:
    cursor = json.dumps({"kind": "transcript-manifest", "files": files}, sort_keys=True)
    conn.execute(
        "insert into sync_state (source, cursor, last_success_at, records_seen) values (%s, %s, now(), 1) "
        "on conflict (source) do update set cursor = excluded.cursor, last_success_at = now(), "
        "records_seen = sync_state.records_seen + 1, updated_at = now()",
        (source, cursor),
    )


def _remove_record(conn, source: str, record_id: str) -> None:
    """Mirror a removed source file. raw_records is soft-deleted (kept, deleted_at set); the
    normalized document and interaction have no deleted_at column, so they are deleted (chunks and
    extractions cascade from the document). Speaker identities stay (observations, M3 owns them)."""
    conn.execute(
        "update raw_records set deleted_at = now() where source=%s and source_record_id=%s "
        "and record_type=%s and deleted_at is null", (source, record_id, RECORD_TYPE))
    conn.execute("delete from documents where source=%s and source_record_id=%s", (source, record_id))
    conn.execute("delete from interactions where source=%s and source_record_id=%s", (source, record_id))


def _land(conn, source, rel, fmt, text, file_hash, turns, when, when_src) -> str:
    record_id = turns[0].transcript_id
    speakers = sorted({t.speaker for t in turns if t.speaker is not None})
    payload = {"filename": rel, "format": fmt, "text": text,
               "occurred_at": when.isoformat(), "occurred_at_source": when_src}
    conn.execute(
        "insert into raw_records (source, source_record_id, record_type, payload, payload_hash, source_updated_at) "
        "values (%s,%s,%s,%s,%s,%s) on conflict (source, source_record_id, record_type) do update set "
        "payload=excluded.payload, payload_hash=excluded.payload_hash, source_updated_at=excluded.source_updated_at, "
        "fetched_at=now(), deleted_at=null",
        (source, record_id, RECORD_TYPE, Jsonb(payload), file_hash, when))
    iid = conn.execute(
        "insert into interactions (kind, occurred_at, subject, participants, source, source_record_id) "
        "values ('transcript',%s,%s,%s,%s,%s) on conflict (source, source_record_id) do update set "
        "occurred_at=excluded.occurred_at, subject=excluded.subject, participants=excluded.participants "
        "returning id", (when, record_id, Jsonb(speakers), source, record_id)).fetchone()[0]
    content = json.dumps([
        {"turn_index": t.turn_index, "speaker": t.speaker, "start": t.start, "end": t.end, "text": t.text}
        for t in turns], ensure_ascii=False)
    conn.execute(
        "insert into documents (interaction_id, source, source_record_id, format, title, content, occurred_at) "
        "values (%s,%s,%s,'json',%s,%s,%s) on conflict (source, source_record_id) where source_record_id is not null "
        "do update set interaction_id=excluded.interaction_id, title=excluded.title, content=excluded.content, "
        "occurred_at=excluded.occurred_at", (iid, source, record_id, record_id, content, when))
    keep = []
    for sp in speakers:
        sid = f"{record_id}#{sp}"
        keep.append(sid)
        conn.execute(
            "insert into identities (source, source_record_id, kind, display_name, occurred_at, raw) "
            "values (%s,%s,'transcript_speaker',%s,%s,%s) on conflict (source, source_record_id) do update set "
            "display_name=excluded.display_name, occurred_at=excluded.occurred_at, raw=excluded.raw, updated_at=now()",
            (source, sid, sp, when, Jsonb({"transcript_id": record_id, "speaker": sp})))
    conn.execute(  # a re-ingested file that lost a speaker: drop the unlinked stale observation
        "delete from identities where source=%s and kind='transcript_speaker' and person_id is null "
        "and raw->>'transcript_id'=%s and not (source_record_id = any(%s))", (source, record_id, keep))
    return record_id


def _dead_letter(conn, source: str, rel: str, file_hash: str, error: str) -> bool:
    """Record a bad file once per (path, content): an unchanged bad file is not re-recorded."""
    exists = conn.execute(
        "select 1 from dead_letter where source=%s and source_record_id=%s and resolved_at is null "
        "and payload->>'sha256'=%s", (source, rel, file_hash)).fetchone()
    if exists:
        return False
    conn.execute("insert into dead_letter (source, source_record_id, payload, error) values (%s,%s,%s,%s)",
                 (source, rel, Jsonb({"filename": rel, "sha256": file_hash}), error))
    return True


def ingest_dir(path: str | Path, dsn: str, *,
               after_file: Callable[[int, str], None] | None = None) -> IngestResult:
    """Ingest every new or changed transcript file under `path` (recursive, sidecars and dotfiles skipped).

    `after_file(k, rel)` runs after each file's transaction commits (crash-injection hook for tests).
    """
    root = Path(path)
    if not root.is_dir():
        raise IngestError(f"transcript directory does not exist or is not a directory: {root}")
    files = sorted(p for p in root.rglob("*") if p.is_file() and not p.name.startswith(".")
                   and not p.name.endswith(SIDECAR_SUFFIX))
    try:
        conn = psycopg.connect(dsn, autocommit=True, connect_timeout=10)
    except psycopg.OperationalError as exc:
        raise IngestError(f"database unreachable: {str(exc).strip()}") from None
    result = IngestResult()
    with conn:
        manifests = _load_manifests(conn)
        seen: set[tuple[str, str]] = set()  # (source, rel) present on disk and healthy or bookmarked
        for k, f in enumerate(files):
            rel = f.relative_to(root).as_posix()
            data = f.read_bytes()
            file_hash = _sha(data)
            source = UNKNOWN_SOURCE
            try:
                source = detect_format(f)
                when, when_src, side = _occurred_at(f)
                fingerprint = _sha((file_hash + _sha(side)).encode())
                files_m = manifests.setdefault(source, {})
                seen.add((source, rel))
                if files_m.get(rel, {}).get("fingerprint") == fingerprint:
                    result.skipped.append(rel)
                    continue
                turns = import_transcript(f)
                record_id = turns[0].transcript_id
                clash = [r for r, e in files_m.items() if r != rel and e["record_id"] == record_id]
                if clash:
                    raise TranscriptError(f, f"transcript id {record_id!r} already ingested from {clash[0]}")
                text = data.decode("utf-8")
            except (TranscriptError, ValueError, UnicodeDecodeError) as exc:
                for s, m in manifests.items():  # a bad file keeps its old bookmark entry, so it is not "removed"
                    if rel in m:
                        seen.add((s, rel))
                with conn.transaction():
                    if _dead_letter(conn, source, rel, file_hash, str(exc)):
                        pass
                result.dead_lettered.append(rel)
                continue
            old = files_m.get(rel)
            with conn.transaction():
                if old and old["record_id"] != record_id:
                    _remove_record(conn, source, old["record_id"])
                _land(conn, source, rel, source, text, file_hash, turns, when, when_src)
                conn.execute("update dead_letter set resolved_at=now() where source_record_id=%s "
                             "and source in (%s,%s) and resolved_at is null", (rel, source, UNKNOWN_SOURCE))
                new_files = dict(files_m)
                new_files[rel] = {"fingerprint": fingerprint, "record_id": record_id}
                _save_manifest(conn, source, new_files)
            manifests[source] = new_files
            result.ingested.append(rel)
            if after_file:
                after_file(k, rel)
        for source, files_m in manifests.items():
            gone = [r for r in files_m if (source, r) not in seen]
            if not gone:
                continue
            with conn.transaction():
                new_files = {r: e for r, e in files_m.items() if r not in gone}
                live_ids = {e["record_id"] for e in new_files.values()}
                for r in gone:
                    if files_m[r]["record_id"] not in live_ids:
                        _remove_record(conn, source, files_m[r]["record_id"])
                _save_manifest(conn, source, new_files)
            manifests[source] = new_files
            result.removed.extend(gone)
    return result

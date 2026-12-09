"""Tag and write chunks for a landed document; person-scoped query helper."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from .chunkers import Chunk, ChunkingError, chunk_email, chunk_note, chunk_transcript


def _resolve(conn, keys: set[tuple[str, str]]) -> dict[tuple[str, str], UUID | None]:
    """identity key -> person_id (None while M3 has not linked it). Unknown keys are absent."""
    if not keys:
        return {}
    srcs, ids = zip(*sorted(keys))
    rows = conn.execute(
        "select i.source, i.source_record_id, i.person_id from identities i "
        "join unnest(%s::text[], %s::text[]) k(s, r) on i.source = k.s and i.source_record_id = k.r",
        (list(srcs), list(ids))).fetchall()
    return {(s, r): p for s, r, p in rows}


def _thread_id(conn, kind: str, src: str, srid: str) -> str:
    if kind == "email":
        # Contract for the Gmail connector: the raw message record (record_type 'message') carries
        # the Gmail thread id as payload.threadId. A message with none is its own thread.
        row = conn.execute(
            "select payload->>'threadId' from raw_records where source=%s and source_record_id=%s "
            "and record_type='message'", (src, srid)).fetchone()
        return row[0] if row and row[0] else srid
    if kind == "call_note":
        return srid.split("/", 1)[0]  # Lever note ids are "<opportunity id>/<note id>": the thread is the opportunity
    return srid  # a transcript is its own thread


def write_document_chunks(conn, document_id: UUID) -> int:
    """(Re)build the chunks of one document, tagged with person ids. Idempotent. Returns the chunk count.

    One transaction: upsert on (document_id, seq), then drop seqs past the new end. Chunk ids are stable
    across re-runs; if the chunk has an embedding column and the text changed, the stale embedding is cleared.
    """
    doc = conn.execute(
        "select d.source, d.source_record_id, d.format, d.content, d.occurred_at, "
        "i.kind, i.search_id, i.participants, i.occurred_at, i.source, i.source_record_id, i.subject "
        "from documents d left join interactions i on i.id = d.interaction_id where d.id = %s",
        (document_id,)).fetchone()
    if doc is None:
        raise ChunkingError(f"document {document_id} does not exist")
    (dsrc, dsrid, fmt, content, d_at, kind, search_id, participants, i_at, isrc, isrid, subject) = doc
    if kind is None:
        raise ChunkingError(f"document {document_id} has no interaction; cannot tag its chunks")
    if kind == "email":
        chunks = chunk_email(content, subject=subject, participants=participants)
    elif kind == "call_note":
        chunks = chunk_note(content, participants=participants)
    elif kind == "transcript":
        if fmt != "json":
            raise ChunkingError(f"transcript document {document_id} has format {fmt!r}, expected 'json'")
        chunks = chunk_transcript(content, source=dsrc, transcript_id=dsrid)
    else:
        raise ChunkingError(f"no chunker for interaction kind {kind!r}")
    people = _resolve(conn, {k for c in chunks for k in c.parties})
    thread = _thread_id(conn, kind, isrc, isrid)
    when = i_at or d_at
    has_embedding = conn.execute(
        "select 1 from information_schema.columns where table_schema = current_schema() "
        "and table_name='chunks' and column_name='embedding'").fetchone() is not None
    stale = ", embedding = case when chunks.content is distinct from excluded.content then null else chunks.embedding end" \
        if has_embedding else ""
    with conn.transaction():
        for c in chunks:
            pids, resolved = _tag(c, people)
            conn.execute(
                "insert into chunks (document_id, seq, content, token_count, source, thread_id, occurred_at, "
                "search_id, speaker, person_ids, resolved) values (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
                "on conflict (document_id, seq) do update set content=excluded.content, "
                "token_count=excluded.token_count, source=excluded.source, thread_id=excluded.thread_id, "
                "occurred_at=excluded.occurred_at, search_id=excluded.search_id, speaker=excluded.speaker, "
                f"person_ids=excluded.person_ids, resolved=excluded.resolved{stale}",
                (document_id, c.seq, c.content, c.token_count, isrc, thread, when, search_id,
                 c.speaker, pids, resolved))
        conn.execute("delete from chunks where document_id = %s and seq >= %s", (document_id, len(chunks)))
    return len(chunks)


def _tag(c: Chunk, people: dict[tuple[str, str], UUID | None]) -> tuple[list[UUID], bool]:
    """person_ids for the parties that resolved; resolved only if every party did and none is unattributed."""
    pids: list[UUID] = []
    all_resolved = bool(c.parties) and not c.unattributed
    for key in c.parties:
        pid = people.get(key)
        if pid is None:
            all_resolved = False
        elif pid not in pids:
            pids.append(pid)
    return pids, all_resolved


def chunks_for_person(conn, person_id: UUID, *, search_id: UUID | None = None, limit: int | None = None) -> list[dict[str, Any]]:
    """Chunks about one person: person_ids contains them AND the chunk is fully resolved.

    Unresolved chunks (any speaker/participant not yet linked by M3 identity resolution) are excluded from
    person search until M3 resolves them. A soft-deleted person returns nothing.
    """
    sql = ("select c.id, c.document_id, c.seq, c.content, c.speaker, c.source, c.thread_id, c.occurred_at, "
           "c.search_id, c.person_ids from chunks c "
           "where c.person_ids @> array[%s]::uuid[] and c.resolved "
           "and not exists (select 1 from people p where p.id = %s and p.deleted_at is not null)")
    args: list[Any] = [person_id, person_id]
    if search_id is not None:
        sql += " and c.search_id = %s"
        args.append(search_id)
    sql += " order by c.occurred_at, c.document_id, c.seq"
    if limit is not None:
        sql += " limit %s"
        args.append(limit)
    cols = ("id", "document_id", "seq", "content", "speaker", "source", "thread_id", "occurred_at", "search_id", "person_ids")
    return [dict(zip(cols, r)) for r in conn.execute(sql, args).fetchall()]

"""Stage 2: chunk documents that are new, changed, or whose speakers have since been linked to people."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ..chunking import ChunkingError, write_document_chunks
from .common import StageResult, rows, save_signature, stored_signatures

STAGE = "chunk"

# The signature of a document's chunks: its content, its interaction, and who each party resolves to. It changes
# when the text changes, when a speaker or participant gets (or changes) a person, and never otherwise.
_CURRENT = """
select d.id::text as id,
  md5(coalesce(d.content, '') || '|' || coalesce(i.subject, '') || '|' || coalesce(i.participants::text, '') || '|'
      || coalesce(i.search_id::text, '') || '|' || coalesce(i.occurred_at::text, '') || '|' || coalesce(pa.ids, '')) as sig,
  greatest(pa.ids_at, r.fetched_at) as touched
from documents d
join interactions i on i.id = d.interaction_id
left join lateral (
  select string_agg(x.source || ':' || x.source_record_id || '=' || coalesce(x.person_id::text, ''), ','
                    order by x.source, x.source_record_id) as ids, max(x.updated_at) as ids_at
  from identities x
  where (i.kind = 'transcript' and x.source = d.source and starts_with(x.source_record_id, d.source_record_id || '#'))
     or (i.kind <> 'transcript' and exists (
           select 1 from jsonb_array_elements(i.participants) p
           where jsonb_typeof(p) = 'object' and p->>'source' = x.source and p->>'source_record_id' = x.source_record_id))
) pa on true
left join lateral (
  select max(fetched_at) as fetched_at from raw_records r
  where r.source = d.source and r.source_record_id = d.source_record_id
) r on true
"""


def chunk_new_documents(conn: Any, *, since: datetime | None = None, limit: int | None = None) -> StageResult:
    """(Re)chunk every document whose chunk signature changed since the stage last finished it.

    ``since``: only documents whose raw record landed, or whose parties were linked, at or after that time.
    A document that cannot be chunked is reported in ``errors`` and tried again on the next run.
    """
    result = StageResult(STAGE)
    done = stored_signatures(conn, STAGE)
    current = rows(conn, _CURRENT + " order by d.occurred_at nulls last, d.id")
    pending = [(i, sig) for i, sig, touched in current
               if done.get(i, (None, ""))[0] != sig and (since is None or (touched is not None and touched >= since))]
    result.details["documents_seen"] = len(current)
    result.details["pending"] = len(pending)
    n_chunks = 0
    for doc_id, sig in pending[:limit]:
        try:
            with conn.transaction():
                n_chunks += write_document_chunks(conn, doc_id)
                save_signature(conn, STAGE, doc_id, sig)
        except ChunkingError as exc:
            result.errors.append(f"{doc_id}: {exc}")
            continue
        result.processed += 1
    result.details["chunks_written"] = n_chunks
    if not pending:
        result.skipped_reason = "every document's chunks are current"
    return result

"""Database side of extraction (requires the `db` extra): load a person's thread, write extraction rows,
read the review queue. Uses the existing `extractions` table (migration 0002); no new table is needed.

Row mapping: one row per (field) fact. `chunk_id` is the first citation, `document_id` that chunk's document,
`value` holds the typed value plus every citation, the evidence and any review reasons. `review_state` is
'auto' or 'queued'; reviewers move queued rows to 'approved' or 'rejected', and a re-run never overwrites those.
"""

from __future__ import annotations

import json
from typing import Any

from .extractor import ExtractionResult
from .thread import Thread, ThreadChunk

_FROM_SUFFIX = ":from"  # an email sender's identity key is "<message id>:from"


def _author_person(conn: Any, row: dict) -> str | None:
    """The person who wrote the chunk, or None when it cannot be told. Never guessed."""
    if row["speaker"] is not None:  # transcript turn: one speaker, one person
        ids = row["person_ids"]
        return str(ids[0]) if len(ids) == 1 and row["resolved"] else None
    for p in row["participants"] or []:
        srid = p.get("source_record_id", "")
        if srid.endswith(_FROM_SUFFIX):
            r = conn.execute("select person_id from identities where source=%s and source_record_id=%s",
                             (p.get("source"), srid)).fetchone()
            return str(r[0]) if r and r[0] else None
    return None


def load_thread(conn: Any, person_id: str, thread_id: str) -> tuple[Thread, dict[str, str]]:
    """Every chunk of the thread, in order. Returns the Thread and a chunk_id -> document_id map."""
    cur = conn.execute(
        "select c.id, c.content, c.speaker, c.person_ids, c.resolved, c.document_id, i.participants "
        "from chunks c join documents d on d.id = c.document_id "
        "left join interactions i on i.id = d.interaction_id "
        "where c.thread_id = %s order by c.occurred_at, c.document_id, c.seq", (thread_id,))
    cols = [d.name for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    codes: dict[str, str] = {}
    chunks: list[ThreadChunk] = []
    docs: dict[str, str] = {}
    for row in rows:
        author = _author_person(conn, row)
        label = "unresolved"
        if author:
            if author not in codes:
                codes[author] = conn.execute("select id_code from people where id=%s", (author,)).fetchone()[0]
            label = codes[author]
        cid = str(row["id"])
        chunks.append(ThreadChunk(cid, row["content"], label, author == str(person_id)))
        docs[cid] = str(row["document_id"])
    subject = conn.execute("select id_code from people where id=%s", (person_id,)).fetchone()[0]
    return Thread(subject, tuple(chunks)), docs


def save_result(conn: Any, result: ExtractionResult, person_id: str, docs: dict[str, str]) -> int:
    """Replace this person's unreviewed extractions for the thread's documents, then insert the new facts.
    Approved and rejected rows are never touched. One transaction."""
    with conn.transaction():
        conn.execute(
            "delete from extractions where person_id=%s and document_id = any(%s::uuid[]) "
            "and review_state in ('auto','queued')", (person_id, sorted(set(docs.values()))))
        for f in result.facts:
            value = {**f.value, "citations": list(f.citations), "evidence": f.evidence,
                     "review_reasons": list(f.review_reasons)}
            conn.execute(
                "insert into extractions (document_id, chunk_id, person_id, field, value, confidence, review_state) "
                "values (%s,%s,%s,%s,%s::jsonb,%s,%s)",
                (docs[f.citations[0]], f.citations[0], person_id, f.field, json.dumps(value),
                 round(f.confidence, 3), f.review_state))
    return len(result.facts)


def review_queue(conn: Any, limit: int = 100) -> list[dict]:
    cur = conn.execute(
        "select id, person_id, field, value, confidence, created_at from extractions "
        "where review_state = 'queued' order by confidence, created_at limit %s", (limit,))
    cols = [d.name for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]

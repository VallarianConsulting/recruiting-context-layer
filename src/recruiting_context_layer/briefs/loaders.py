"""Bundles from the database (extraction rows + chunks) and from a generated world directory."""

from __future__ import annotations

from typing import Any

from ..extraction.extractor import ExtractionResult
from ..extraction.thread import Thread, ThreadChunk
from .model import Bundle, FactRow, SourceChunk


def resolve_person(conn: Any, person_id: str) -> str:
    """Follow person_redirects to the surviving person id."""
    cur = str(person_id)
    for _ in range(10):
        row = conn.execute("select new_person_id::text from person_redirects where old_person_id = %s::uuid",
                           (cur,)).fetchone()
        if row is None:
            return cur
        cur = row[0]
    return cur


def load_bundle(conn: Any, person_id: str, max_chunks: int = 40) -> Bundle:
    """The person's non-rejected extraction rows, every chunk they cite, and their latest chunks."""
    from ..extraction.store import _author_person   # same authorship rule extraction uses

    person_id = resolve_person(conn, person_id)
    p = conn.execute("select id_code, display_name from people where id = %s::uuid and deleted_at is null",
                     (person_id,)).fetchone()
    if p is None:
        raise LookupError(f"person {person_id} not found")
    facts: list[FactRow] = []
    for fld, value, conf, state, at, chunk_id in conn.execute(
            "select field, value, confidence, review_state, created_at, chunk_id::text from extractions "
            "where person_id = %s::uuid and review_state <> 'rejected' order by created_at", (person_id,)).fetchall():
        value = dict(value)
        cites = tuple(value.pop("citations", None) or ([chunk_id] if chunk_id else []))
        evidence = value.pop("evidence", "")
        value.pop("review_reasons", None)
        facts.append(FactRow(fld, value, cites, float(conf) if conf is not None else None, state, evidence,
                             at.isoformat()))
    cited = sorted({c for f in facts for c in f.citations})
    cur = conn.execute(
        "select c.id, c.content, c.speaker, c.person_ids, c.resolved, c.occurred_at, c.source, i.participants "
        "from chunks c join documents d on d.id = c.document_id left join interactions i on i.id = d.interaction_id "
        "where c.id = any(%s::uuid[]) or (c.person_ids @> array[%s::uuid] and c.resolved) "
        "order by c.occurred_at desc nulls last limit %s", (cited, person_id, max_chunks + len(cited)))
    cols = [d.name for d in cur.description]
    chunks = []
    for row in (dict(zip(cols, r)) for r in cur.fetchall()):
        when = row["occurred_at"].date().isoformat() if row["occurred_at"] else ""
        chunks.append(SourceChunk(str(row["id"]), row["content"], when, row["source"] or "",
                                  _author_person(conn, row) == person_id))
    return Bundle(person_id, p[0], p[1], facts, chunks)


# ------------------------------------------------------------------------------------------ world files

def facts_from_result(result: ExtractionResult, at: str = "") -> list[FactRow]:
    return [FactRow(f.field, dict(f.value), tuple(f.citations), f.confidence, f.review_state, f.evidence, at)
            for f in result.facts]


def world_thread(person_id: str, id_code: str, raw_chunks: list[tuple[str, str]], max_chars: int = 1500) -> Thread:
    """A person's world chunks as one extraction thread. Every chunk is the person's own words or ATS record
    about them (the world loader keeps only the subject's turns), so each counts as theirs."""
    return Thread(id_code, tuple(ThreadChunk(cid, text[:max_chars], id_code, True) for cid, text in raw_chunks))


def world_bundle(person_id: str, id_code: str, name: str, raw_chunks: list[tuple[str, str]],
                 facts: list[FactRow], max_chars: int = 1500) -> Bundle:
    return Bundle(person_id, id_code, name, facts,
                  [SourceChunk(cid, text[:max_chars], "", cid.split(":")[0], True) for cid, text in raw_chunks])

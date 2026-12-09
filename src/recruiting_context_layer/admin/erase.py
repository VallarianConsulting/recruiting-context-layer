"""Privacy requests: delete one person everywhere, and prove it.

"Everywhere" is every row, chunk, vector and log line that belongs to the person:

* the person row, every person merged into them, their redirects and source records (identities);
* every document they appear in (a chunk of it is tagged with them, or it is their Lever note), with its chunks
  and their vectors, its extractions and its interaction. Other people's lines in those documents go with them: a
  conversation cannot be kept without the words of the person who asked to be forgotten;
* their extractions, scores, outcomes, profile vectors, brief, and brief-run log;
* the landed raw records and dead-letter rows for those source records, the review-queue pairs that name them,
  and the pipeline's bookkeeping for them;
* every audit-log line that names them.

One receipt is written: a hash of the person's id, the retired ID code (so it is never handed out again) and the
row counts. It holds no name, email, phone or message text. ``footprint`` counts what is left, by table, with the
same scope before and after, so the proof is the same query returning more than zero and then zero.

Records that still exist in the source systems come back on the next sync; delete them there too.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass, field
from typing import Any

from ..identity.records import norm_email, norm_phone
from ..pipeline.identity import _values
from .db import q, q1
from .people import AdminError, audit, resolve

RECEIPT_ACTION = "privacy.delete"
log = logging.getLogger("rcl.admin")
MAX_EMAIL = 254


def payload_contacts(payload: Any) -> tuple[set[str], set[str]]:
    """Emails and phone numbers kept on a raw record, read with the pipeline's own list reader. Anything that is not a
    list of strings or {"value": ...} objects, or is not a plausible address or number, is skipped and logged."""
    emails: set[str] = set()
    phones: set[str] = set()
    if not isinstance(payload, dict):
        if payload not in (None, {}):
            log.warning("raw record payload is not an object; skipped")
        return emails, phones
    for key, bucket in (("emails", emails), ("phones", phones)):
        raw = payload.get(key)
        if raw is not None and not isinstance(raw, list):
            log.warning("raw record %s is not a list; skipped", key)
            continue
        for v in _values(raw):
            if key == "emails":
                e = norm_email(v)
                if e and "@" in e and e[0] != "@" and e[-1] != "@" and len(e) <= MAX_EMAIL:
                    bucket.add(e)
                else:
                    log.warning("skipped a malformed email on a raw record")
            else:
                digits = norm_phone(v)
                if digits and len(digits) >= 7:
                    bucket.add(v.strip())
                else:
                    log.warning("skipped a malformed phone number on a raw record")
    return emails, phones


@dataclass
class Scope:
    person_ids: list[str]
    id_codes: list[str]
    emails: list[str]
    phones: list[str]
    linkedins: list[str]
    keys: list[tuple[str, str]]          # (source, source_record_id) of their source records
    doc_ids: list[str]
    interaction_ids: list[str]
    doc_keys: list[tuple[str, str]]      # (source, source_record_id) of those documents
    display_name: str = ""
    name_count: int = 0
    extra: dict = field(default_factory=dict)

    @property
    def key_sources(self) -> list[str]:
        return [k[0] for k in self.keys]

    @property
    def key_ids(self) -> list[str]:
        return [k[1] for k in self.keys]


def _has_column(conn: Any, table: str, column: str) -> bool:
    return bool(q(conn, "select 1 from information_schema.columns where table_schema = current_schema() "
                        "and table_name = %s and column_name = %s", (table, column)))


def _has_table(conn: Any, table: str) -> bool:
    return q1(conn, "select to_regclass(%s) is not null as t", (f"public.{table}",))["t"]


def build_scope(conn: Any, person_id: str, extra_keys: list[tuple[str, str]] | None = None) -> Scope:
    top = resolve(conn, person_id)
    ids = [top]
    frontier = [top]
    while frontier:
        nxt = [r["o"] for r in q(conn, "select old_person_id::text as o from person_redirects where new_person_id = any(%s::uuid[])",
                                 (frontier,)) if r["o"] not in ids]
        ids += nxt
        frontier = nxt
    people = q(conn, "select id_code, display_name, primary_email, phone from people where id = any(%s::uuid[])", (ids,))
    if not people:
        raise AdminError("That person does not exist.")
    ident = q(conn, "select source, source_record_id, email, phone, linkedin_url from identities where person_id = any(%s::uuid[])", (ids,))
    keys = [(r["source"], r["source_record_id"]) for r in ident]
    emails = {(p["primary_email"] or "").lower() for p in people} | {(r["email"] or "").lower() for r in ident}
    phones = {p["phone"] or "" for p in people} | {r["phone"] or "" for r in ident}
    linkedins = {(r["linkedin_url"] or "").lower() for r in ident}
    # Secondary addresses and numbers kept on the person's own linked raw records count too: they widen the list of
    # candidates the admin may tick and what the proof searches for, never what is deleted without a tick.
    for r in q(conn, "select payload from raw_records where (source, source_record_id) in (select * from unnest(%s::text[], %s::text[]))",
               ([k[0] for k in keys], [k[1] for k in keys])):
        e, ph = payload_contacts(r["payload"])
        emails |= e
        phones |= ph
    emails.discard("")
    phones.discard("")
    linkedins.discard("")
    # Only what is already linked to the person (and their own person rows) defines the scope. Records that merely
    # share an email address with them are never swept in; the admin must tick each one (extra_keys).
    if extra_keys:
        allowed = {(m["source"], m["source_record_id"]) for m in unlinked_matches(conn, emails)}
        bad = [k for k in extra_keys if tuple(k) not in allowed]
        if bad:
            raise AdminError("Those records are not unlinked matches for this person: " + ", ".join(f"{a}/{b}" for a, b in bad))
        keys += [tuple(k) for k in extra_keys]
    keys = sorted(set(keys))
    docs = {r["d"] for r in q(conn, "select distinct document_id::text as d from chunks where person_ids && %s::uuid[]", (ids,))}
    for src, srid in keys:
        if src == "lever":
            docs |= {r["d"] for r in q(conn, "select id::text as d from documents where source = 'lever' and starts_with(source_record_id, %s)",
                                       (srid + "/",))}
    docs = sorted(docs)
    inter = {r["i"] for r in q(conn, "select interaction_id::text as i from documents where id = any(%s::uuid[]) and interaction_id is not null", (docs,))}
    inter |= {r["i"] for r in q(
        conn, "select i.id::text as i from interactions i where exists (select 1 from jsonb_array_elements(i.participants) p "
              "where jsonb_typeof(p) = 'object' and (p->>'source', p->>'source_record_id') in "
              "(select * from unnest(%s::text[], %s::text[])))", ([k[0] for k in keys], [k[1] for k in keys]))}
    doc_keys = [(r["source"], r["source_record_id"]) for r in q(
        conn, "select source, source_record_id from documents where id = any(%s::uuid[]) and source_record_id is not null", (docs,))]
    top_row = q1(conn, "select display_name from people where id = %s", (top,))
    return Scope(person_ids=ids, id_codes=sorted(p["id_code"] for p in people), emails=sorted(emails), phones=sorted(phones),
                 linkedins=sorted(linkedins), keys=keys, doc_ids=docs, interaction_ids=sorted(inter), doc_keys=sorted(set(doc_keys)),
                 display_name=top_row["display_name"] if top_row else "")


def unlinked_matches(conn: Any, emails: list[str] | set[str]) -> list[dict]:
    """Source records with no person that carry one of the person's email addresses: possibly theirs, possibly a typo
    or a shared address. They are listed for the admin to tick, never deleted by default."""
    if not emails:
        return []
    return q(conn, "select source, source_record_id, display_name, email from identities where person_id is null "
                   "and lower(email) = any(%s) order by source, source_record_id", (sorted(emails),))


def _patterns(s: Scope) -> list[str]:
    needles = list(s.emails) + [p for p in s.phones if len(p) >= 7] + s.linkedins
    return ["%" + n.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for n in needles]


def unticked_possible_matches(conn: Any, s: Scope) -> list[dict]:
    """Source records with no person that mention the person's contacts and are not in the scope (not ticked). They are
    not deleted and are shown next to the proof, never dropped from it silently."""
    pats = _patterns(s)
    if not pats:
        return []
    return q(conn, "select i.source, i.source_record_id, i.display_name, i.email from identities i where i.person_id is null "
                   "and not ((i.source, i.source_record_id) in (select * from unnest(%s::text[], %s::text[]))) "
                   "and (i.email ilike any(%s) or i.phone ilike any(%s) or exists (select 1 from raw_records r where r.source = i.source "
                   "and (r.source_record_id = i.source_record_id or starts_with(r.source_record_id, i.source_record_id || '/')) "
                   "and r.payload::text ilike any(%s))) order by 1, 2", (s.key_sources, s.key_ids, pats, pats, pats))


def _count(conn: Any, sql: str, params: Any) -> int:
    return q1(conn, f"select count(*) as n from ({sql}) t", params)["n"]


def footprint(conn: Any, s: Scope) -> dict[str, int]:
    """Rows that still belong to the person, per table, plus mentions of their email/phone/LinkedIn in text."""
    ids, docs, inter = s.person_ids, s.doc_ids, s.interaction_ids
    ksrc, kid = s.key_sources, s.key_ids
    dsrc, did = [k[0] for k in s.doc_keys], [k[1] for k in s.doc_keys]
    out: dict[str, int] = {}
    out["people"] = _count(conn, "select 1 from people where id = any(%s::uuid[])", (ids,))
    out["person_redirects"] = _count(conn, "select 1 from person_redirects where old_person_id = any(%s::uuid[]) or new_person_id = any(%s::uuid[])", (ids, ids))
    out["identities (source records)"] = _count(conn, "select 1 from identities where person_id = any(%s::uuid[]) or "
                                                       "(source, source_record_id) in (select * from unnest(%s::text[], %s::text[]))", (ids, ksrc, kid))
    out["documents"] = _count(conn, "select 1 from documents where id = any(%s::uuid[])", (docs,))
    out["interactions"] = _count(conn, "select 1 from interactions where id = any(%s::uuid[])", (inter,))
    out["chunks"] = _count(conn, "select 1 from chunks where person_ids && %s::uuid[] or document_id = any(%s::uuid[])", (ids, docs))
    if _has_column(conn, "chunks", "embedding"):
        out["chunk vectors"] = _count(conn, "select 1 from chunks where embedding is not null and (person_ids && %s::uuid[] or document_id = any(%s::uuid[]))", (ids, docs))
    out["extractions"] = _count(conn, "select 1 from extractions where person_id = any(%s::uuid[]) or document_id = any(%s::uuid[])", (ids, docs))
    out["scores"] = _count(conn, "select 1 from scores where person_id = any(%s::uuid[])", (ids,))
    out["outcomes"] = _count(conn, "select 1 from outcomes where person_id = any(%s::uuid[])", (ids,))
    if _has_table(conn, "person_profiles"):
        out["profile vectors"] = _count(conn, "select 1 from person_profiles where person_id = any(%s::uuid[])", (ids,))
    if _has_table(conn, "candidate_briefs"):
        out["candidate briefs"] = _count(conn, "select 1 from candidate_briefs where person_id = any(%s::uuid[])", (ids,))
        out["brief run log"] = _count(conn, "select 1 from brief_runs where subject_id = any(%s::uuid[])", (ids,))
    out["review queue pairs"] = _count(
        conn, "select 1 from identity_review where proposed_person_id = any(%s::uuid[]) or (record_a_source, record_a_id) in "
              "(select * from unnest(%s::text[], %s::text[])) or (record_b_source, record_b_id) in (select * from unnest(%s::text[], %s::text[]))",
        (ids, ksrc, kid, ksrc, kid))
    out["landed raw records"] = _count(
        conn, "select 1 from raw_records r where (r.source, r.source_record_id) in (select * from unnest(%s::text[], %s::text[])) "
              "or (r.source, r.source_record_id) in (select * from unnest(%s::text[], %s::text[])) "
              "or exists (select 1 from unnest(%s::text[], %s::text[]) k(s, i) where r.source = k.s and starts_with(r.source_record_id, k.i || '/'))",
        (ksrc, kid, dsrc, did, ksrc, kid))
    out["failed items (dead letter)"] = _count(
        conn, "select 1 from dead_letter where (source, source_record_id) in (select * from unnest(%s::text[], %s::text[])) "
              "or (source, source_record_id) in (select * from unnest(%s::text[], %s::text[]))", (ksrc, kid, dsrc, did))
    out["pipeline bookkeeping"] = _count(
        conn, "select 1 from pipeline_state where key = any(%s) or key = any(%s) or split_part(key, '|', 1) = any(%s)",
        (ids, docs, ids))
    out["audit log lines"] = _count(
        conn, "select 1 from audit_log where action <> %s and (entity_id = any(%s) or before::text ~* %s or after::text ~* %s)",
        (RECEIPT_ACTION, ids + [str(x) for x in s.doc_ids], _alt(ids), _alt(ids)))
    needles = [e for e in s.emails] + [p for p in s.phones if len(p) >= 7] + s.linkedins
    if needles:
        pats = ["%" + n.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for n in needles]
        # rows that belong to someone else (their linked source records, chunks tagged to them) are not this person's
        out["text mentioning their email, phone or LinkedIn"] = (
            _count(conn, "select 1 from documents d where content ilike any(%s) and not exists (select 1 from chunks c where c.document_id = d.id "
                         "and cardinality(c.person_ids) > 0 and not (c.person_ids <@ %s::uuid[]))", (pats, ids))
            + _count(conn, "select 1 from chunks where content ilike any(%s) and (cardinality(person_ids) = 0 or person_ids <@ %s::uuid[])", (pats, ids))
            + _count(conn, "select 1 from raw_records r where payload::text ilike any(%s) and not exists (select 1 from identities i "
                           "where i.source = r.source and (i.source_record_id = r.source_record_id or starts_with(r.source_record_id, i.source_record_id || '/')) "
                           "and ((i.person_id is not null and not (i.person_id = any(%s::uuid[]))) "
                           "or (i.person_id is null and not ((i.source, i.source_record_id) in (select * from unnest(%s::text[], %s::text[]))))))",
                   (pats, ids, ksrc, kid))
            + _count(conn, "select 1 from dead_letter where payload::text ilike any(%s)", (pats,))
            + _count(conn, "select 1 from interactions where participants::text ilike any(%s)", (pats,))
            + _count(conn, "select 1 from audit_log where action <> %s and (before::text ilike any(%s) or after::text ilike any(%s))", (RECEIPT_ACTION, pats, pats)))
    return out


def _alt(values: list[str]) -> str:
    return "(" + "|".join(values) + ")" if values else "$^"


def delete_everywhere(conn: Any, person_id: str, *, actor: str, extra_keys: list[tuple[str, str]] | None = None) -> dict:
    """Delete the person and everything that belongs to them, in one transaction. Returns before/after footprints
    and the receipt's audit id. The caller's connection must run as the admin role."""
    s = build_scope(conn, person_id, extra_keys)
    before = footprint(conn, s)
    unticked = unticked_possible_matches(conn, s)
    ids, docs, inter = s.person_ids, s.doc_ids, s.interaction_ids
    ksrc, kid = s.key_sources, s.key_ids
    dsrc, did = [k[0] for k in s.doc_keys], [k[1] for k in s.doc_keys]
    ex = conn.execute
    if _has_table(conn, "candidate_briefs"):
        ex("update candidate_briefs set trigger_interaction_id = null where trigger_interaction_id = any(%s::uuid[])", (inter,))
        ex("delete from candidate_briefs where person_id = any(%s::uuid[])", (ids,))
        ex("delete from brief_runs where subject_id = any(%s::uuid[])", (ids,))
    ex("delete from extractions where person_id = any(%s::uuid[]) or document_id = any(%s::uuid[])", (ids, docs))
    ex("delete from scores where person_id = any(%s::uuid[])", (ids,))
    ex("delete from outcomes where person_id = any(%s::uuid[])", (ids,))
    if _has_table(conn, "person_profiles"):
        ex("delete from person_profiles where person_id = any(%s::uuid[])", (ids,))
    ex("delete from chunks where person_ids && %s::uuid[] or document_id = any(%s::uuid[])", (ids, docs))
    ex("delete from documents where id = any(%s::uuid[])", (docs,))
    ex("delete from interactions where id = any(%s::uuid[])", (inter,))
    ex("delete from identity_review where proposed_person_id = any(%s::uuid[]) or (record_a_source, record_a_id) in "
       "(select * from unnest(%s::text[], %s::text[])) or (record_b_source, record_b_id) in (select * from unnest(%s::text[], %s::text[]))",
       (ids, ksrc, kid, ksrc, kid))
    ex("delete from raw_records r where (r.source, r.source_record_id) in (select * from unnest(%s::text[], %s::text[])) "
       "or (r.source, r.source_record_id) in (select * from unnest(%s::text[], %s::text[])) "
       "or exists (select 1 from unnest(%s::text[], %s::text[]) k(s, i) where r.source = k.s and starts_with(r.source_record_id, k.i || '/'))",
       (ksrc, kid, dsrc, did, ksrc, kid))
    ex("delete from dead_letter where (source, source_record_id) in (select * from unnest(%s::text[], %s::text[])) "
       "or (source, source_record_id) in (select * from unnest(%s::text[], %s::text[]))", (ksrc, kid, dsrc, did))
    ex("delete from pipeline_state where key = any(%s) or key = any(%s) or split_part(key, '|', 1) = any(%s)", (ids, docs, ids))
    ex("delete from audit_log where action <> %s and (entity_id = any(%s) or before::text ~* %s or after::text ~* %s)",
       (RECEIPT_ACTION, ids + docs, _alt(ids), _alt(ids)))
    ex("delete from person_redirects where old_person_id = any(%s::uuid[]) or new_person_id = any(%s::uuid[])", (ids, ids))
    ex("delete from identities where person_id = any(%s::uuid[]) or (source, source_record_id) in (select * from unnest(%s::text[], %s::text[]))",
       (ids, ksrc, kid))
    ex("delete from people where id = any(%s::uuid[])", (ids,))
    after = footprint(conn, s)
    digest = hashlib.sha256("|".join(sorted(ids)).encode()).hexdigest()
    receipt = audit(conn, actor=actor, action=RECEIPT_ACTION, entity_type="erasure", entity_id=digest,
                    after={"retired_id_codes": s.id_codes, "rows_removed": {k: v for k, v in before.items() if v},
                           "rows_left": after})
    if any(after.values()):
        raise AdminError("Not everything could be removed: " + ", ".join(f"{k}={v}" for k, v in after.items() if v))
    return {"scope": s, "unticked": unticked, "before": before, "after": after, "receipt_id": receipt, "digest": digest}

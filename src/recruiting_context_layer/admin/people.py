"""People: cards, search, the review queue's pair view, and merge / undo (recorded in audit_log and person_redirects).

A merge keeps the earlier person's id (M1 rule), points the other person's source records and chunk tags at it,
and writes a permanent-looking redirect from the old id. Everything needed to take it back is stored in the
audit row's ``before`` (the moved identity ids, each retagged chunk's original tags, the moved extraction ids), so
``undo_merge`` can restore it exactly. Merges the pipeline made on its own carry no such record and show as not undoable.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from ..identity.nicknames import canonicalise_first_name
from ..identity.records import norm_email, norm_linkedin, norm_phone
from .db import q, q1

SOURCE_LABEL = {"lever": "Lever", "gmail": "Gmail", "calendar": "Calendar", "zoom": "Zoom", "meet": "Meet",
                "corecruit": "CoRecruit", "manual": "Manual entry"}


class AdminError(Exception):
    """A request the admin cannot carry out; the message is shown to the person using the screen."""


def fmt_date(d: datetime | None) -> str:
    return d.strftime("%b ") + str(d.day) if d else "none yet"


def ago(delta_seconds: float | None) -> str:
    if delta_seconds is None:
        return "never"
    s = max(0, int(delta_seconds))
    if s < 90:
        return "just now"
    if s < 3600 * 1.5:
        return f"{round(s / 60)} min ago"
    if s < 86400 * 1.5:
        return f"{round(s / 3600)} h ago"
    return f"{round(s / 86400)} days ago"


def code_num(code: str) -> int:
    return int(code[2:])


# ------------------------------------------------------------------------------------------------ person cards

def current_role(conn: Any, person_id: str | None) -> str | None:
    """Title and employer from the person's accepted extraction facts, else the person row, else the Lever headline."""
    if not person_id:
        return None
    from ..matching.facts import DbFactSource

    facts = DbFactSource(conn).facts_for(person_id)
    title = next((f.value for f in facts if f.field == "title"), None)
    employer = next((f.value for f in facts if f.field == "employer"), None)
    if not title:
        row = q1(conn, "select p.current_title, c.name as company from people p "
                       "left join companies c on c.id = p.current_company_id where p.id = %s", (person_id,))
        title = row and row["current_title"]
        employer = employer or (row and row["company"])
    if not (title or employer):
        head = q1(conn, "select r.payload->>'headline' as h from identities i join raw_records r "
                        "on r.source = i.source and r.source_record_id = i.source_record_id and r.record_type = 'opportunity' "
                        "where i.person_id = %s and i.source = 'lever' and r.deleted_at is null limit 1", (person_id,))
        return (head or {}).get("h") or None
    return ", ".join(x for x in (title, employer) if x)


def last_contact(conn: Any, person_id: str | None) -> datetime | None:
    if not person_id:
        return None
    row = q1(conn, "select max(occurred_at) as d from chunks where person_ids @> array[%s::uuid]", (person_id,))
    return row and row["d"]


def person_summary(conn: Any, person_id: str) -> dict | None:
    return q1(conn, "select p.id::text as id, p.id_code, p.kind, p.display_name, p.primary_email, p.phone, p.deleted_at, "
                    "p.created_at, (select new_person_id::text from person_redirects r where r.old_person_id = p.id) as merged_into "
                    "from people p where p.id = %s", (person_id,))


def record_card(conn: Any, source: str, record_id: str) -> dict:
    """One side of a review pair: the source record, and the person it belongs to when it has one."""
    row = q1(conn, "select i.id::text as identity_id, i.display_name, i.email, i.phone, i.linkedin_url, i.occurred_at, "
                   "i.person_id::text as person_id, p.id_code, p.display_name as person_name, p.primary_email, p.phone as person_phone "
                   "from identities i left join people p on p.id = i.person_id where i.source = %s and i.source_record_id = %s",
             (source, record_id))
    if row is None:
        return {"source": source, "label": SOURCE_LABEL.get(source, source), "record_id": record_id, "missing": True,
                "name": "Record no longer exists", "code": None, "email": None, "phone": None, "role": None,
                "last_contact": None, "person_id": None, "linkedin": None, "first": "", "last": ""}
    name = row["display_name"] or row["person_name"] or "Unnamed"
    parts = [t for t in re.split(r"\s+", name.strip()) if t]
    contact = last_contact(conn, row["person_id"]) or row["occurred_at"]
    return {"source": source, "label": SOURCE_LABEL.get(source, source), "record_id": record_id, "missing": False,
            "name": name, "code": row["id_code"], "email": row["email"] or row["primary_email"],
            "phone": row["phone"] or row["person_phone"], "role": current_role(conn, row["person_id"]),
            "last_contact": contact, "person_id": row["person_id"], "linkedin": row["linkedin_url"],
            "first": parts[0] if parts else "", "last": parts[-1] if len(parts) > 1 else ""}


def explain_pair(a: dict, b: dict) -> tuple[list[str], list[str]]:
    """Plain-words reasons the two records may be one person, and where they differ."""
    same: list[str] = []
    diff: list[str] = []
    if norm_phone(a["phone"]) and norm_phone(b["phone"]):
        (same if norm_phone(a["phone"]) == norm_phone(b["phone"]) else diff).append(
            "same phone number" if norm_phone(a["phone"]) == norm_phone(b["phone"]) else "different phone numbers")
    if norm_email(a["email"]) and norm_email(b["email"]):
        (same if norm_email(a["email"]) == norm_email(b["email"]) else diff).append(
            "same email address" if norm_email(a["email"]) == norm_email(b["email"]) else "different email addresses")
    if norm_linkedin(a["linkedin"]) and norm_linkedin(b["linkedin"]) and norm_linkedin(a["linkedin"]) == norm_linkedin(b["linkedin"]):
        same.append("same LinkedIn profile")
    fa, fb = a["first"].lower(), b["first"].lower()
    la, lb = a["last"].lower(), b["last"].lower()
    if fa and fb:
        short, long_ = sorted((a["first"], b["first"]), key=len)
        if fa == fb:
            if la and la == lb:
                same.append("same name")
            else:
                same.append("same first name")
        elif canonicalise_first_name(fa) == canonicalise_first_name(fb):
            same.append(f"{short} is a known short form of {long_}")
        elif len(short) >= 3 and long_.lower().startswith(short.lower()):
            same.append(f"{short} looks like a short form of {long_}")
        else:
            diff.append("different first names")
    if la and lb and la != lb:
        diff.append("different last names")
    ea = (a["role"] or "").split(",")[-1].strip().lower()
    eb = (b["role"] or "").split(",")[-1].strip().lower()
    if ea and eb and "," in (a["role"] or "") and "," in (b["role"] or ""):
        (same if ea == eb else diff).append("same company" if ea == eb else "different companies")
    if a["last_contact"] and b["last_contact"] and abs((a["last_contact"] - b["last_contact"]).days) <= 60:
        same.append("overlapping dates")
    return same, diff


def next_review_item(conn: Any, skipped: set[str]) -> dict | None:
    row = q1(conn, "select id::text as id, record_a_source, record_a_id, record_b_source, record_b_id, score::float as score "
                   "from identity_review where state = 'queued' and not (id::text = any(%s)) order by created_at, id limit 1",
             (list(skipped),))
    if row is None:
        return None
    a = record_card(conn, row["record_a_source"], row["record_a_id"])
    b = record_card(conn, row["record_b_source"], row["record_b_id"])
    same, diff = explain_pair(a, b)
    return {**row, "a": a, "b": b, "same": same, "diff": diff}


def queued_count(conn: Any) -> int:
    return q1(conn, "select count(*) as n from identity_review where state = 'queued'")["n"]


# ------------------------------------------------------------------------------------------------ audit helper

def audit(conn: Any, *, actor: str, action: str, entity_type: str, entity_id: str | None, before: Any = None,
          after: Any = None, reversible: bool = False) -> int:
    row = q1(conn, "insert into audit_log (actor, action, entity_type, entity_id, before, after, reversible) "
                   "values (%s, %s, %s, %s, %s, %s, %s) returning id",
             (actor, action, entity_type, entity_id, json.dumps(before) if before is not None else None,
              json.dumps(after) if after is not None else None, reversible))
    return row["id"]


# ------------------------------------------------------------------------------------------------ merge and undo

def resolve(conn: Any, person_id: str) -> str:
    """Follow redirects to the surviving person."""
    seen = {person_id}
    while True:
        row = q1(conn, "select new_person_id::text as n from person_redirects where old_person_id = %s", (person_id,))
        if not row or row["n"] in seen:
            return person_id
        person_id = row["n"]
        seen.add(person_id)


def merge_people(conn: Any, person_a: str, person_b: str, *, actor: str, review_id: str | None = None) -> dict:
    """Merge two people: the earlier one survives. Returns ids and the audit row that can undo it."""
    a, b = resolve(conn, person_a), resolve(conn, person_b)
    if a == b:
        raise AdminError("Both records already belong to the same person.")
    rows = {r["id"]: r for r in q(conn, "select id::text as id, id_code, deleted_at from people where id = any(%s::uuid[])", ([a, b],))}
    if len(rows) != 2 or any(r["deleted_at"] for r in rows.values()):
        raise AdminError("One of the two people no longer exists.")
    survivor, absorbed = sorted((a, b), key=lambda i: code_num(rows[i]["id_code"]))
    moved = [r["id"] for r in q(conn, "update identities set person_id = %s, updated_at = now() where person_id = %s "
                                      "returning id::text as id", (survivor, absorbed))]
    chunks = {r["id"]: r["ids"] for r in q(conn, "select id::text as id, person_ids::text[] as ids from chunks "
                                                 "where person_ids @> array[%s::uuid]", (absorbed,))}
    conn.execute("update chunks set person_ids = (select array_agg(distinct case when u.p = %s::uuid then %s::uuid else u.p end) "
                 "from unnest(person_ids) as u(p)) where person_ids @> array[%s::uuid]", (absorbed, survivor, absorbed))
    ext = [r["id"] for r in q(conn, "update extractions set person_id = %s where person_id = %s returning id::text as id",
                              (survivor, absorbed))]
    if _has_table(conn, "person_profiles"):
        conn.execute("delete from person_profiles where person_id = %s", (absorbed,))
    conn.execute("insert into person_redirects (old_person_id, new_person_id) values (%s, %s)", (absorbed, survivor))
    if review_id:
        conn.execute("update identity_review set state = 'approved', reviewed_at = now(), reviewed_by = %s where id = %s",
                     (actor, review_id))
    audit_id = audit(conn, actor=actor, action="person.merge", entity_type="person", entity_id=survivor,
                     before={"absorbed_person_id": absorbed, "moved_identity_ids": moved, "chunk_person_ids": chunks,
                             "extraction_ids": ext, "review_id": review_id, "manual": True},
                     after={"survivor_id": survivor}, reversible=True)
    return {"survivor": survivor, "absorbed": absorbed, "audit_id": audit_id, "identities_moved": len(moved),
            "chunks_retagged": len(chunks)}


def _has_table(conn: Any, name: str) -> bool:
    return q1(conn, "select to_regclass(%s) is not null as t", (f"public.{name}",))["t"]


def undoable_merge(conn: Any, audit_id: int) -> dict:
    row = q1(conn, "select id, action, before, after, reversible from audit_log where id = %s", (audit_id,))
    if not row or row["action"] != "person.merge":
        raise AdminError("That is not a merge.")
    if not row["reversible"]:
        raise AdminError("This merge was already undone or cannot be undone.")
    if "moved_identity_ids" not in (row["before"] or {}):
        raise AdminError("The system made this merge on its own and did not record how to take it back.")
    return row


def undo_merge(conn: Any, audit_id: int, *, actor: str) -> dict:
    row = undoable_merge(conn, audit_id)
    before, after = row["before"], row["after"]
    absorbed, survivor = before["absorbed_person_id"], after["survivor_id"]
    red = q1(conn, "select new_person_id::text as n from person_redirects where old_person_id = %s", (absorbed,))
    if not red or red["n"] != survivor:
        raise AdminError("The redirect for this merge has changed; undo the later merge first.")
    if q1(conn, "select 1 as x from person_redirects where old_person_id = %s", (survivor,)):
        raise AdminError("The merged person was merged again afterwards; undo that merge first.")
    if q1(conn, "select 1 as x from people where id = any(%s::uuid[]) and deleted_at is not null", ([absorbed, survivor],)):
        raise AdminError("One of the two people was deleted.")
    conn.execute("delete from person_redirects where old_person_id = %s", (absorbed,))
    conn.execute("update identities set person_id = %s, updated_at = now() where id = any(%s::uuid[]) and person_id = %s",
                 (absorbed, before["moved_identity_ids"], survivor))
    for cid, original in before["chunk_person_ids"].items():
        conn.execute("update chunks set person_ids = %s::uuid[] where id = %s", (original, cid))
    conn.execute("update extractions set person_id = %s where id = any(%s::uuid[]) and person_id = %s",
                 (absorbed, before["extraction_ids"], survivor))
    if before.get("review_id"):
        conn.execute("update identity_review set state = 'queued', reviewed_at = null, reviewed_by = null where id = %s",
                     (before["review_id"],))
    conn.execute("update audit_log set reversible = false where id = %s", (audit_id,))
    undo_id = audit(conn, actor=actor, action="person.merge_undone", entity_type="person", entity_id=survivor,
                    before={"merge_audit_id": audit_id, "absorbed_person_id": absorbed},
                    after={"restored_person_id": absorbed})
    return {"survivor": survivor, "restored": absorbed, "audit_id": undo_id}


def decide_pair(conn: Any, review_id: str, decision: str, *, actor: str) -> str:
    """'same' merges the two records' people; 'different' rejects the pair. Returns a message for the screen."""
    item = q1(conn, "select record_a_source, record_a_id, record_b_source, record_b_id, state from identity_review where id = %s",
              (review_id,))
    if item is None or item["state"] != "queued":
        raise AdminError("That pair was already decided.")
    if decision == "different":
        conn.execute("update identity_review set state = 'rejected', reviewed_at = now(), reviewed_by = %s where id = %s",
                     (actor, review_id))
        audit(conn, actor=actor, action="identity_review.rejected", entity_type="identity_review", entity_id=review_id,
              before={"state": "queued"}, after={"state": "rejected"})
        return "Marked as different people."
    pa = q1(conn, "select person_id::text as p from identities where source = %s and source_record_id = %s",
            (item["record_a_source"], item["record_a_id"]))
    pb = q1(conn, "select person_id::text as p from identities where source = %s and source_record_id = %s",
            (item["record_b_source"], item["record_b_id"]))
    if not pa or not pb:
        raise AdminError("One of the two records no longer exists.")
    if not pa["p"] or not pb["p"]:
        raise AdminError("These records are not linked to people yet. Run the pipeline from Sync health first.")
    if resolve(conn, pa["p"]) == resolve(conn, pb["p"]):
        conn.execute("update identity_review set state = 'approved', reviewed_at = now(), reviewed_by = %s where id = %s",
                     (actor, review_id))
        audit(conn, actor=actor, action="identity_review.approved", entity_type="identity_review", entity_id=review_id,
              before={"state": "queued"}, after={"state": "approved"})
        return "They were already the same person."
    res = merge_people(conn, pa["p"], pb["p"], actor=actor, review_id=review_id)
    return f"Merged. You can undo it from People ({res['identities_moved']} records moved)."


# ------------------------------------------------------------------------------------------------ people screen

def _like(term: str) -> str:
    """A LIKE pattern matching ``term`` literally: backslash, % and _ are escaped (erase.py escapes them the same way)."""
    return "%" + term.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def search_people(conn: Any, term: str, limit: int = 25) -> list[dict]:
    like = _like(term)
    return q(conn, "select p.id::text as id, p.id_code, p.display_name, p.primary_email, p.deleted_at, "
                   "(select pc.id_code from person_redirects r join people pc on pc.id = r.new_person_id where r.old_person_id = p.id) as merged_into, "
                   "(select string_agg(distinct i.source, ', ' order by i.source) from identities i where i.person_id = p.id) as sources "
                   "from people p where p.display_name ilike %s or p.id_code ilike %s or p.primary_email ilike %s "
                   "or exists (select 1 from identities i where i.person_id = p.id and (i.email ilike %s or i.display_name ilike %s or i.phone like %s)) "
                   "order by p.display_name, p.id_code limit %s", (like, like, like, like, like, like, limit))


def person_detail(conn: Any, person_id: str) -> dict | None:
    p = person_summary(conn, person_id)
    if p is None:
        return None
    identities = q(conn, "select source, source_record_id, kind, display_name, email, phone from identities "
                         "where person_id = %s order by source, source_record_id", (person_id,))
    merges = q(conn, "select a.id, a.at, a.reversible, a.before, p.id_code as absorbed_code, p.display_name as absorbed_name "
                     "from audit_log a left join people p on p.id::text = a.before->>'absorbed_person_id' "
                     "where a.action = 'person.merge' and a.entity_id = %s order by a.id desc", (person_id,))
    for m in merges:
        m["undoable"] = bool(m["reversible"]) and "moved_identity_ids" in (m["before"] or {})
    chunk_n = q1(conn, "select count(*) as n from chunks where person_ids @> array[%s::uuid]", (person_id,))["n"]
    return {**p, "identities": identities, "merges": merges, "chunk_count": chunk_n,
            "role": current_role(conn, person_id), "last_contact": last_contact(conn, person_id),
            "merged_into_code": (q1(conn, "select id_code from people where id = %s", (p["merged_into"],)) or {}).get("id_code")
            if p["merged_into"] else None}

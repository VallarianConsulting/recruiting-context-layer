"""Search and match: the open searches, their ranked candidates (the pipeline's stored scores) and free-text questions."""

from __future__ import annotations

from typing import Any

from ..search.db import hybrid_search, rank_people
from .db import q, q1
from .people import current_role, fmt_date, resolve

DOMAINS = (("skills", "Skills"), ("experience", "Experience"), ("wants", "Wants"), ("evidence", "What they said"))
CITE_KIND = {"email": "email", "meeting": "meeting", "transcript": "call", "call_note": "note"}


def open_searches(conn: Any) -> list[dict]:
    return q(conn, "select s.id::text as id, s.role_title, c.name as company, (select count(*) from scores x where x.search_id = s.id) as n "
                   "from searches s join companies c on c.id = s.company_id where s.status = 'open' order by s.opened_at nulls last, s.id")


def search_header(conn: Any, search_id: str) -> dict | None:
    row = q1(conn, "select s.id::text as id, s.role_title, s.notes, s.lead_recruiter, c.name as company, c.industry, c.city "
                   "from searches s join companies c on c.id = s.company_id where s.id = %s", (search_id,))
    if row is None:
        return None
    checked = q1(conn, "select count(*) as n from person_profiles pp join people p on p.id = pp.person_id where p.deleted_at is null")["n"] \
        if q1(conn, "select to_regclass('public.person_profiles') is not null as t")["t"] else 0
    note = (row["notes"] or "").strip().splitlines()[0] if (row["notes"] or "").strip() else ""
    bits = [note] if note else [row["company"], row["industry"], row["city"]]
    if row["lead_recruiter"] and not note:
        bits.append(f"led by {row['lead_recruiter']}")
    if checked:
        bits.append(f"{checked:,} candidates checked, best first")
    row["sub"] = " · ".join(b for b in bits if b)
    return row


def _cites(conn: Any, chunk_ids: list[str]) -> dict[str, str]:
    if not chunk_ids:
        return {}
    out = {}
    for r in q(conn, "select c.id::text as id, coalesce(c.source, d.source) as src, coalesce(c.occurred_at, d.occurred_at) as at, i.kind "
                     "from chunks c join documents d on d.id = c.document_id left join interactions i on i.id = d.interaction_id "
                     "where c.id = any(%s::uuid[])", (chunk_ids,)):
        kind = CITE_KIND.get(r["kind"] or "", "note" if r["src"] == "lever" else (r["src"] or "source"))
        out[r["id"]] = f"[{kind} {fmt_date(r['at'])}]" if r["at"] else f"[{kind}]"
    return out


def _flag_label(flag: str) -> str:
    return flag[:1].upper() + flag[1:]


def ranked_candidates(conn: Any, search_id: str, limit: int = 25) -> list[dict]:
    rows = q(conn, "select s.person_id::text as person_id, s.score::float as score, s.rationale, p.id_code, p.display_name, p.deleted_at "
                   "from scores s join people p on p.id = s.person_id where s.search_id = %s "
                   "order by (s.rationale->>'rank')::int nulls last, s.score desc limit %s", (search_id, limit * 2))
    seen, out = set(), []
    for r in rows:
        pid = resolve(conn, r["person_id"])
        if pid in seen or r["deleted_at"]:
            continue
        seen.add(pid)
        if pid != r["person_id"]:   # scored before a merge: show the survivor
            surv = q1(conn, "select id_code, display_name, deleted_at from people where id = %s", (pid,))
            if not surv or surv["deleted_at"]:
                continue
            r["id_code"], r["display_name"] = surv["id_code"], surv["display_name"]
        out.append({**r, "person_id": pid})
        if len(out) >= limit:
            break
    cites = _cites(conn, [f["chunk_id"] for r in out for f in (r["rationale"] or {}).get("facts", [])[:3] if f.get("chunk_id")])
    cards = []
    for r in out:
        rat = r["rationale"] or {}
        per = rat.get("domain_scores") or {}
        shown = (rat.get("facts") or [])[:3]
        used = list(dict.fromkeys(f["chunk_id"] for f in shown if f.get("chunk_id") in cites))
        cards.append({
            "person_id": r["person_id"], "name": r["display_name"], "code": r["id_code"], "score": f"{r['score'] / 100:.2f}",
            "role": current_role(conn, r["person_id"]) or "Role not known yet",
            "bars": [{"label": label, "width": 0 if per.get(k) is None else max(0, min(100, round(per[k] * 100)))} for k, label in DOMAINS],
            "line": " · ".join(f["fact"] for f in shown) or rat.get("summary") or "",
            "cites": [{"text": cites[c], "chunk": c} for c in used],
            "flags": [_flag_label(f) for f in rat.get("flags", [])]})
    return cards


def ask(conn: Any, embedder: Any, text: str, limit: int = 10) -> list[dict]:
    """Free text through the existing hybrid search (vector + full text, fused); people ranked by their chunks."""
    hits = hybrid_search(conn, embedder, text, limit=limit * 3)
    out = []
    for ph in rank_people(hits)[:limit]:
        person = q1(conn, "select id_code, display_name from people where id = %s and deleted_at is null", (ph.person_id,))
        if not person:
            continue
        best = next(h for h in hits if ph.person_id in h.person_ids)
        out.append({"person_id": ph.person_id, "name": person["display_name"], "code": person["id_code"],
                    "role": current_role(conn, ph.person_id) or "Role not known yet", "score": f"{ph.score:.3f}",
                    "line": best.text.strip().replace("\n", " ")[:240],
                    "cites": [{"text": c, "chunk": best.chunk_id} for c in _cites(conn, [best.chunk_id]).values()],
                    "n": len(ph.citations)})
    return out

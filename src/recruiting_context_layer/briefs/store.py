"""Write briefs and playbooks (tables from migration 0012_briefs.sql) and the run log."""

from __future__ import annotations

import json
from typing import Any

from .config import SpendTracker
from .model import Document


def log_run(conn: Any, doc: Document | None, kind: str, subject_id: str, model: str, reason: str, status: str,
            detail: str = "") -> None:
    conn.execute(
        "insert into brief_runs (kind, subject_id, model, prompt_tokens, completion_tokens, cost_usd, dropped_lines, "
        "reason, status, detail) values (%s,%s::uuid,%s,%s,%s,%s,%s,%s,%s,%s)",
        (kind, subject_id, model, doc.prompt_tokens if doc else 0, doc.completion_tokens if doc else 0,
         doc.cost_usd if doc else 0, len(doc.dropped) if doc else 0, reason, status, detail[:500]))


def save_brief(conn: Any, doc: Document, reason: str = "manual", trigger_interaction_id: str | None = None) -> str:
    """Upsert the one brief per person. Returns its id."""
    row = conn.execute(
        "insert into candidate_briefs (person_id, content, rendered, source_chunk_ids, model, prompt_tokens, "
        "completion_tokens, cost_usd, reason, trigger_interaction_id, generated_at) "
        "values (%s::uuid,%s::jsonb,%s,%s,%s,%s,%s,%s,%s,%s::uuid, now()) "
        "on conflict (person_id) do update set content=excluded.content, rendered=excluded.rendered, "
        "source_chunk_ids=excluded.source_chunk_ids, model=excluded.model, prompt_tokens=excluded.prompt_tokens, "
        "completion_tokens=excluded.completion_tokens, cost_usd=excluded.cost_usd, reason=excluded.reason, "
        "trigger_interaction_id=excluded.trigger_interaction_id, generated_at=now() returning id::text",
        (doc.subject_id, json.dumps(doc.to_dict()), doc.render_markdown(), doc.cited_ids(), doc.model,
         doc.prompt_tokens, doc.completion_tokens, doc.cost_usd, reason, trigger_interaction_id)).fetchone()
    log_run(conn, doc, "candidate_brief", doc.subject_id, doc.model, reason, "ok")
    return row[0]


def save_playbook(conn: Any, doc: Document, reason: str = "manual") -> str:
    row = conn.execute(
        "insert into client_playbooks (search_id, content, rendered, source_chunk_ids, model, prompt_tokens, "
        "completion_tokens, cost_usd, reason, generated_at) values (%s::uuid,%s::jsonb,%s,%s,%s,%s,%s,%s,%s, now()) "
        "on conflict (search_id) do update set content=excluded.content, rendered=excluded.rendered, "
        "source_chunk_ids=excluded.source_chunk_ids, model=excluded.model, prompt_tokens=excluded.prompt_tokens, "
        "completion_tokens=excluded.completion_tokens, cost_usd=excluded.cost_usd, reason=excluded.reason, "
        "generated_at=now() returning id::text",
        (doc.subject_id, json.dumps(doc.to_dict()), doc.render_markdown(), doc.cited_ids(), doc.model,
         doc.prompt_tokens, doc.completion_tokens, doc.cost_usd, reason)).fetchone()
    log_run(conn, doc, "client_playbook", doc.subject_id, doc.model, reason, "ok")
    return row[0]


def spend_so_far(conn: Any) -> float:
    return float(conn.execute("select coalesce(sum(cost_usd), 0) from brief_runs").fetchone()[0])


def tracker_from_db(conn: Any, cap_usd: float) -> SpendTracker:
    """A tracker that starts from what the run log already shows, so the cap holds across processes."""
    return SpendTracker(cap_usd=cap_usd, spent_usd=spend_so_far(conn))

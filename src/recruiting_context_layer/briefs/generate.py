"""Candidate brief: facts sections from code, prose sections from the model, every line cited."""

from __future__ import annotations

from ..extraction.client import LLMClient
from .compose import build_fact_sections
from .config import BriefConfig, SpendTracker
from .model import Bundle, Document, Line, Section
from .prose import PROSE_SECTIONS, write_prose

SECTION_ORDER = ("summary", "current_role", "compensation", "notice", "location", "interest", "objections",
                 "key_skills", "recent_interactions", "open_questions")


def build_candidate_brief(bundle: Bundle, client: LLMClient, cfg: BriefConfig | None = None,
                          spend: SpendTracker | None = None) -> Document:
    cfg = cfg or BriefConfig()
    spend = spend or SpendTracker(cap_usd=cfg.spend_cap_usd)
    known = bundle.chunk_ids()
    fact_sections, not_stated = build_fact_sections(bundle)
    dropped: list[dict] = []
    for s in fact_sections:      # a fact citing a chunk that is not loaded cannot be verified: drop it
        keep = []
        for ln in s.lines:
            if all(c in known for c in ln.citations):
                keep.append(ln)
            else:
                dropped.append({"section": s.key, "text": ln.text, "reason": "cites a chunk that is not available"})
        s.lines = keep
    spend.check()
    prose, drop, usage = write_prose(bundle, not_stated, client, cfg)
    spend.add(usage, f"brief {bundle.id_code}")
    dropped += drop
    sections = {s.key: s for s in fact_sections}
    for key, title in PROSE_SECTIONS:
        sections[key] = Section(key, title, [Line(t, c) for t, c in prose[key]])
    return Document(
        kind="candidate_brief", subject_id=bundle.person_id,
        title=f"Candidate brief: {bundle.display_name} ({bundle.id_code})",
        sections=[sections[k] for k in SECTION_ORDER], not_stated=not_stated, dropped=dropped, model=cfg.model,
        prompt_tokens=usage.prompt_tokens, completion_tokens=usage.completion_tokens, cost_usd=usage.cost_usd)

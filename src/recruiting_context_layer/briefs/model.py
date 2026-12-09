"""Plain data for a brief or a playbook: facts and chunks in, cited lines out."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class FactRow:
    """One extracted fact about the person (an `extractions` row, or an extraction result)."""

    field: str                       # current_title, compensation, notice_period, ...
    value: dict                      # the typed value, without citations
    citations: tuple[str, ...]       # chunk ids the fact is taken from
    confidence: float | None = None
    review_state: str = "auto"       # auto | queued | approved | rejected
    evidence: str = ""
    at: str = ""                     # ISO timestamp, to prefer the newest of two equal facts


@dataclass(frozen=True)
class SourceChunk:
    chunk_id: str
    text: str
    when: str = ""                   # ISO date of the message or call
    source: str = ""
    by_person: bool = False          # the subject wrote or spoke it


@dataclass
class Bundle:
    """Everything a brief may use. Nothing outside it is allowed into the brief."""

    person_id: str
    id_code: str
    display_name: str
    facts: list[FactRow] = field(default_factory=list)
    chunks: list[SourceChunk] = field(default_factory=list)

    def chunk_ids(self) -> set[str]:
        return {c.chunk_id for c in self.chunks}


@dataclass(frozen=True)
class Line:
    text: str
    citations: tuple[str, ...]


@dataclass
class Section:
    key: str
    title: str
    lines: list[Line] = field(default_factory=list)


@dataclass
class Document:
    """A brief or a playbook: ordered sections of cited lines, plus what was dropped and what it cost."""

    kind: str                        # candidate_brief | client_playbook
    subject_id: str
    title: str
    sections: list[Section] = field(default_factory=list)
    not_stated: list[str] = field(default_factory=list)   # fields nobody has stated (an absence, not a claim)
    dropped: list[dict] = field(default_factory=list)     # lines refused, with the reason
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    extra: dict = field(default_factory=dict)

    def section(self, key: str) -> Section:
        return next(s for s in self.sections if s.key == key)

    def cited_ids(self) -> list[str]:
        seen: dict[str, None] = {}
        for s in self.sections:
            for ln in s.lines:
                for c in ln.citations:
                    seen.setdefault(c)
        return list(seen)

    def to_dict(self) -> dict:
        return {
            "kind": self.kind, "subject_id": self.subject_id, "title": self.title,
            "sections": [{"key": s.key, "title": s.title,
                          "lines": [{"text": ln.text, "citations": list(ln.citations)} for ln in s.lines]}
                         for s in self.sections],
            "not_stated": self.not_stated, "dropped": self.dropped, "model": self.model,
            "usage": {"prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens,
                      "cost_usd": round(self.cost_usd, 6)},
            **self.extra,
        }

    def render_markdown(self) -> str:
        out = [f"# {self.title}", ""]
        for s in self.sections:
            out.append(f"## {s.title}")
            if not s.lines:
                out.append("- (nothing stated)")
            for ln in s.lines:
                out.append(f"- {ln.text} [{', '.join(ln.citations)}]")
            out.append("")
        if self.not_stated:
            out.append("Not stated in any source: " + ", ".join(self.not_stated) + ".")
        return "\n".join(out).rstrip() + "\n"

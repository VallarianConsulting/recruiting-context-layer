"""The two towers' inputs: a candidate profile text and a search text, each built independently."""
from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from .domains import candidate_domain_texts
from .facts import Fact, dedupe_facts
from .strip import strip_identity

MAX_EVIDENCE_CHUNKS = 6
MAX_EVIDENCE_CHARS = 600
_FACT_ORDER = ("title", "seniority", "employer", "industry", "location", "relocation",
               "skills", "compensation", "timing", "interest")


@dataclass(frozen=True)
class EvidenceChunk:
    chunk_id: str
    text: str            # already stripped


@dataclass
class CandidateProfile:
    person_id: str
    text: str                                   # what gets embedded (stripped)
    facts: list[Fact] = field(default_factory=list)
    evidence: list[EvidenceChunk] = field(default_factory=list)
    domains: dict[str, str] = field(default_factory=dict)   # skills / experience / wants / evidence texts (stripped)


@dataclass(frozen=True)
class SearchBrief:
    search_id: str
    role_title: str
    company: str = ""
    industry: str = ""
    seniority: str = ""                         # tier label, e.g. "vice president"
    brief: str = ""                             # free-text brief / hiring-manager call notes
    must_haves: tuple[str, ...] = ()
    location: str = ""                          # where the role sits (wants domain)
    pay: str = ""                               # compensation range in words, e.g. "$250-300k base"
    timing: str = ""                            # start date or notice the search can live with
    domain_weights: tuple[tuple[str, float], ...] = ()   # per-search multipliers, e.g. (("location", 2.0),)


def build_profile(person_id: str, names: Iterable[str], history: Sequence[str], facts: Iterable[Fact],
                  chunks: Sequence[tuple[str, str]]) -> CandidateProfile:
    """Profile text = facts + history + evidence chunks, all stripped of names, pronouns and photos.

    ``history``: career history lines (e.g. "Head of Data at Acme"). ``chunks``: (chunk_id, raw text).
    ``names``: every name variant of the person and the firm staff (they are removed before embedding).
    """
    names = list(names)
    ordered = dedupe_facts(sorted(facts, key=lambda f: _FACT_ORDER.index(f.field) if f.field in _FACT_ORDER else 99))
    evidence = []
    for chunk_id, raw in chunks[:MAX_EVIDENCE_CHUNKS * 4]:
        clean = strip_identity(raw, names)
        if clean:
            evidence.append(EvidenceChunk(chunk_id, clean))
    parts = [f.sentence() + "." for f in ordered]
    parts += [strip_identity(h, names) + "." for h in history if strip_identity(h, names)]
    used = 0
    for ev in evidence:
        if used >= MAX_EVIDENCE_CHUNKS:
            break
        parts.append(ev.text[:MAX_EVIDENCE_CHARS])
        used += 1
    return CandidateProfile(person_id=person_id, text=strip_identity("\n".join(parts), names),
                            facts=list(ordered), evidence=evidence,
                            domains=candidate_domain_texts(names, ordered, history, chunks))


def search_text(brief: SearchBrief) -> str:
    """Search tower input: the brief plus the must-haves."""
    lines = [f"Search: {brief.role_title}" + (f" at {brief.company}" if brief.company else "") + "."]
    if brief.seniority:
        lines.append(f"Seniority: {brief.seniority}.")
    if brief.industry:
        lines.append(f"Industry experience: {brief.industry}.")
    if brief.brief:
        lines.append(brief.brief)
    if brief.must_haves:
        lines.append("Must-haves: " + "; ".join(brief.must_haves) + ".")
    return "\n".join(lines)

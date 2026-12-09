"""Whole-thread structured extraction with citations and review routing.

The extractor reads every chunk of a thread or call at once. It refuses malformed model output (no partial
results are kept), refuses facts without a valid citation, drops citations to chunks the subject did not
write, and sends low-confidence or unverifiable facts to the review queue.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

from pydantic import ValidationError

from .client import LLMClient, Usage
from .config import ExtractionConfig
from .schema import FIELD_NAMES, Extraction, json_schema
from .thread import Thread

SYSTEM_PROMPT = """You extract facts about ONE candidate (the SUBJECT) from a whole email thread or interview call.

Rules:
1. Read every chunk before answering. Each chunk is tagged with its author and a role: SUBJECT or OTHER PERSON.
2. Extract only what the SUBJECT states about themselves in chunks whose role is SUBJECT. Never use a fact stated by an OTHER PERSON, and never use a recruiter's question as a fact.
3. Every fact cites the chunk id(s) it is taken from and quotes the exact words in `evidence`.
4. If a fact is not stated, return null for that field. Never guess or infer from general knowledge.
5. Fields:
   - current_title, current_company: where the subject works NOW (not a past role, not a hiring client).
   - compensation: the subject's target base pay. "$294-330k" means amount_min 294000, amount_max 330000, currency USD, period year.
   - notice_period: amount and unit as stated.
   - location: where the subject is based, as written.
   - relocation: "open" if open to relocating, "not_open" if not.
   - interest_level: high, medium or low, from how the subject describes their interest in the role.
   - objections: the subject's stated concerns, each as the subject's own short words.
   - skills: the skills or areas of work the subject says they do, each as the subject's own short words. Keep a multi-word area whole even when it contains "and" (a phrase like "sales and marketing" is one area); list two areas only when the subject names two.
6. If chunks disagree, prefer the most recent date. A chunk dated before another one is older information.
7. confidence is your honest probability (0 to 1) that the fact is correct and about the SUBJECT. Use below 0.7 when the wording is ambiguous.
Answer with JSON matching the schema and nothing else."""


class ExtractionError(Exception):
    """The model answer was malformed, or every attempt failed. Nothing is stored."""

    def __init__(self, message: str, usage: Usage | None = None, attempts: int = 0) -> None:
        super().__init__(message)
        self.usage = usage or Usage()
        self.attempts = attempts


@dataclass(frozen=True)
class ExtractedFact:
    field: str
    value: dict  # the typed value, without citations/confidence/evidence
    citations: tuple[str, ...]
    confidence: float
    evidence: str
    review_state: str  # 'auto' or 'queued'
    review_reasons: tuple[str, ...] = ()


@dataclass
class ExtractionResult:
    facts: list[ExtractedFact]
    usage: Usage
    attempts: int
    dropped_citations: list[dict] = field(default_factory=list)  # model cited a chunk the subject did not write
    dropped_facts: list[str] = field(default_factory=list)  # fields with no usable citation left

    def by_field(self) -> dict[str, ExtractedFact]:
        return {f.field: f for f in self.facts}


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def _numbers(text: str) -> set[int]:
    return {int(n) for n in re.findall(r"\d+", text.replace(",", ""))}


def _value_supported(name: str, fact, cited: str) -> bool:
    """The typed value must be visible in the cited text. Enums (relocation, interest) are interpretations
    of wording and are checked only through the evidence quote."""
    if name in ("current_title", "current_company", "location"):
        return _norm(fact.value) in cited
    if name in ("objections", "skills"):
        return all(_norm(v) in cited for v in fact.values)
    nums = _numbers(cited)
    if name == "compensation":
        wanted = [fact.amount_min] + ([fact.amount_max] if fact.amount_max is not None else [])
        return all(w in nums or (w % 1000 == 0 and w // 1000 in nums) for w in wanted)
    if name == "notice_period":
        return fact.amount in nums
    return True


class Extractor:
    def __init__(self, client: LLMClient, config: ExtractionConfig | None = None) -> None:
        self._client = client
        self._config = config or ExtractionConfig()

    def extract(self, thread: Thread) -> ExtractionResult:
        if not thread.chunks:
            raise ExtractionError("thread has no chunks")
        user = thread.render()
        schema = json_schema()
        usage = Usage()
        last = "no attempt made"
        attempts = self._config.max_retries + 1
        for attempt in range(1, attempts + 1):
            resp = self._client.complete(SYSTEM_PROMPT, user, schema)
            usage = usage + resp.usage
            try:
                parsed = Extraction.model_validate_json(resp.text)
                self._check_citations(parsed, thread)
            except (ValidationError, ValueError) as exc:
                last = str(exc).splitlines()[0][:200]
                continue
            return self._build(parsed, thread, usage, attempt)
        raise ExtractionError(f"malformed model output after {attempts} attempt(s): {last}", usage, attempts)

    @staticmethod
    def _check_citations(parsed: Extraction, thread: Thread) -> None:
        known = thread.chunk_ids()
        for name in FIELD_NAMES:
            fact = getattr(parsed, name)
            if fact is None:
                continue
            for cid in fact.citations:
                if cid not in known:
                    raise ValueError(f"{name} cites unknown chunk {cid!r}")

    def _build(self, parsed: Extraction, thread: Thread, usage: Usage, attempts: int) -> ExtractionResult:
        by_id = thread.by_id()
        facts: list[ExtractedFact] = []
        dropped_c: list[dict] = []
        dropped_f: list[str] = []
        for name in FIELD_NAMES:
            fact = getattr(parsed, name)
            if fact is None:
                continue
            kept = []
            for cid in dict.fromkeys(fact.citations):
                if by_id[cid].by_subject:
                    kept.append(cid)
                else:
                    dropped_c.append({"field": name, "chunk_id": cid})
            if not kept:
                dropped_f.append(name)
                continue
            reasons: list[str] = []
            if fact.confidence < self._config.review_threshold:
                reasons.append(f"confidence {fact.confidence:.2f} below {self._config.review_threshold:.2f}")
            cited_text = _norm(" ".join(by_id[c].text for c in kept))
            evidence = _norm(html.unescape(fact.evidence)).strip(" .,;:!?-\"'")
            if not evidence:
                reasons.append("evidence is empty")
            elif evidence not in cited_text:
                reasons.append("evidence not found in the cited chunk")
            if not _value_supported(name, fact, cited_text):
                reasons.append("extracted value not found in the cited text")
            if any(by_id[c].suspicious for c in kept):
                reasons.append("cited chunk contains prompt delimiter text (suspicious)")
            value = fact.model_dump(exclude={"citations", "confidence", "evidence"})
            facts.append(ExtractedFact(
                field=name, value=value, citations=tuple(kept), confidence=fact.confidence,
                evidence=fact.evidence, review_state="queued" if reasons else "auto",
                review_reasons=tuple(reasons),
            ))
        return ExtractionResult(facts, usage, attempts, dropped_c, dropped_f)


"""Job-relevant facts from chunk text, each citing the chunk it came from.

This is a deterministic, rule-based extractor over the phrasings the sources use. It is the stand-in
for the structured extraction step (M4); the matcher consumes ``Fact`` rows either way, so swapping in
extracted rows changes nothing downstream. Only job-relevant fields are produced: title, employer,
employer industry, seniority tier, location, relocation stance, compensation range, timing, interest,
skills.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:   # rules imports this module; the seam type is only needed for annotations
    from .rules import FactSource

TIERS = ("c_suite", "vp", "director", "senior")
TIER_LABEL = {"c_suite": "C-suite executive", "vp": "vice president", "director": "director", "senior": "senior leader"}

_CONTEXT = re.compile(r"\(For context:\s*(?P<title>[^()]+?)\s+at\s+(?P<company>[^()]+?)\.\)")
_RELOC_OPEN = re.compile(r"open to relocating", re.IGNORECASE)
_RELOC_NO = re.compile(r"not relocating", re.IGNORECASE)
_COMP = re.compile(r"\$\d[\d,]*(?:-\d[\d,]*)?k?(?:\s+base)?", re.IGNORECASE)
_SKILL = re.compile(r"recent work has been (?P<skills>[^.]+)\.", re.IGNORECASE)
_LOCATION = re.compile(r"[Bb]ased in (?P<city>[A-Z][A-Za-z.' -]+?)(?:[.,;]|$)")
_TIMING = re.compile(
    r"(?P<t>start in \d+ (?:weeks?|months?)"
    r"|notice period(?: is| of)? \d+ (?:weeks?|months?)"
    r"|\d+ weeks?'? notice)",
    re.IGNORECASE,
)
_INTEREST = re.compile(
    r"(?P<i>actively looking|not looking to move|very interested|moderately interested"
    r"|interested in the right move)",
    re.IGNORECASE,
)


def seniority_tier(title: str) -> str | None:
    """Map a job title to a seniority tier: c_suite, vp, director or senior."""
    t = title.strip().lower()
    if not t:
        return None
    if t.startswith("chief") or re.search(r"\bc[a-z]o\b", t):
        return "c_suite"
    if t.startswith("vp") or "vice president" in t:
        return "vp"
    if t.startswith("senior director"):
        return "senior"
    if t.startswith("director") or " director" in t:
        return "director"
    if any(w in t for w in ("senior", "principal", "staff", "head of", "lead", "manager")):
        return "senior"
    return None


@dataclass(frozen=True)
class Fact:
    field: str          # title | employer | industry | seniority | location | relocation | compensation | timing | interest | skills
    value: str
    chunk_id: str       # the chunk that states it (citation)

    def sentence(self) -> str:
        return {
            "title": f"Current title: {self.value}",
            "employer": f"Current employer: {self.value}",
            "industry": f"Industry experience: {self.value}",
            "seniority": f"Seniority: {self.value}",
            "location": f"Based in: {self.value}",
            "relocation": f"Relocation: {self.value}",
            "compensation": f"Compensation expectation: {self.value}",
            "timing": f"Timing: {self.value}",
            "interest": f"Interest: {self.value}",
            "skills": f"Recent work: {self.value}",
        }.get(self.field, f"{self.field}: {self.value}")


def extract_facts(chunk_id: str, text: str, industry_by_company: Mapping[str, str] | None = None,
                  employer_hint: str | None = None) -> list[Fact]:
    facts: list[Fact] = []
    m = _CONTEXT.search(text)
    if m:
        title, company = m["title"].strip(), m["company"].strip()
        facts.append(Fact("title", title, chunk_id))
        facts.append(Fact("employer", company, chunk_id))
        tier = seniority_tier(title)
        if tier:
            facts.append(Fact("seniority", TIER_LABEL[tier], chunk_id))
    if employer_hint:
        facts.append(Fact("employer", employer_hint, chunk_id))
    for company in {f.value for f in facts if f.field == "employer"}:
        industry = (industry_by_company or {}).get(company)
        if industry:
            facts.append(Fact("industry", industry, chunk_id))
    if _RELOC_OPEN.search(text):
        facts.append(Fact("relocation", "open to relocating", chunk_id))
    elif _RELOC_NO.search(text):
        facts.append(Fact("relocation", "not relocating", chunk_id))
    c = _COMP.search(text)
    if c:
        facts.append(Fact("compensation", c.group(0), chunk_id))
    s = _SKILL.search(text)
    if s:
        facts.append(Fact("skills", s["skills"].strip(), chunk_id))
    loc = _LOCATION.search(text)
    if loc:
        facts.append(Fact("location", loc["city"].strip(), chunk_id))
    for m in _TIMING.finditer(text):
        facts.append(Fact("timing", m["t"], chunk_id))
    it = _INTEREST.search(text)
    if it:
        facts.append(Fact("interest", it["i"].lower(), chunk_id))
    return facts


def dedupe_facts(facts: Iterable[Fact]) -> list[Fact]:
    """Keep the first citation per (field, value)."""
    seen: set[tuple[str, str]] = set()
    out = []
    for f in facts:
        key = (f.field, f.value.lower())
        if key not in seen:
            seen.add(key)
            out.append(f)
    return out


# ---------------------------------------------------------------------------------------------------------
# Database-backed fact source: the structured extraction step's rows, read through the same seam.
# ---------------------------------------------------------------------------------------------------------

# One value per person for these: the most recent statement wins (the extraction prompt applies the same rule
# inside a thread; across threads it is applied here, by the date of the cited chunk).
SINGLE_VALUED = ("current_title", "current_company", "location", "relocation", "compensation")

_PERIOD_TO_YEAR = {"year": 1, "month": 12, "day": 260, "hour": 2080}
EXTRACTION_REVIEW_STATES_DEFAULT = ("auto", "approved")


def _compensation_text(value: dict) -> str | None:
    """"$294-330k base": the figure the hard rules parse (parse_comp_floor reads the first number). A pay period
    other than a year is annualised first (month x12, day x260, hour x2080)."""
    try:
        factor = _PERIOD_TO_YEAR.get(value.get("period", "year"), 1)
        lo = int(value["amount_min"]) * factor
        hi = int(value["amount_max"]) * factor if value.get("amount_max") is not None else None
        currency = str(value.get("currency", "USD"))
    except (KeyError, TypeError, ValueError):
        return None
    symbol = "$" if currency.upper() == "USD" else f"{currency.upper()} "
    if lo % 1000 == 0 and (hi is None or hi % 1000 == 0):
        figures = f"{lo // 1000}-{hi // 1000}k" if hi is not None else f"{lo // 1000}k"
        return f"{symbol}{figures} base"
    return f"{symbol}{lo:,} base" if hi is None else f"{symbol}{lo:,}-{hi:,} base"


def facts_from_extraction(field: str, value: dict, chunk_id: str,
                          industry_by_company: Mapping[str, str] | None = None) -> list[Fact]:
    """One extraction row -> the matcher's ``Fact`` rows (title also yields seniority; company also yields industry).

    Fields the matcher has no use for (notice period, interest level, objections) produce nothing.
    """
    if field == "current_title" and value.get("value"):
        out = [Fact("title", str(value["value"]), chunk_id)]
        tier = seniority_tier(str(value["value"]))
        if tier:
            out.append(Fact("seniority", TIER_LABEL[tier], chunk_id))
        return out
    if field == "current_company" and value.get("value"):
        company = str(value["value"])
        out = [Fact("employer", company, chunk_id)]
        industry = (industry_by_company or {}).get(company)
        if industry:
            out.append(Fact("industry", industry, chunk_id))
        return out
    if field == "location" and value.get("value"):
        return [Fact("location", str(value["value"]), chunk_id)]
    if field == "relocation":
        word = {"open": "open to relocating", "not_open": "not relocating"}.get(value.get("value"))
        return [Fact("relocation", word, chunk_id)] if word else []
    if field == "compensation":
        text = _compensation_text(value)
        return [Fact("compensation", text, chunk_id)] if text else []
    if field == "skills" and value.get("values"):
        return [Fact("skills", ", ".join(str(v) for v in value["values"]), chunk_id)]
    return []


class DbFactSource:
    """``FactSource`` over the ``extractions`` table (written by ``extraction.store.save_result``).

    Rows in review (``queued``) and rejected rows are left out by default: a fact a person has not accepted
    must not set a hard-rule flag. ``include_queued=True`` reads them too. Single-valued fields keep only the
    newest statement (by the cited chunk's date). Each ``Fact`` carries the chunk id of its first citation.
    """

    def __init__(self, conn: Any, *, include_queued: bool = False,
                 industry_by_company: Mapping[str, str] | None = None) -> None:
        self._conn = conn
        self._states = ("auto", "approved", "queued") if include_queued else EXTRACTION_REVIEW_STATES_DEFAULT
        self._industry = dict(industry_by_company) if industry_by_company is not None else None

    def _industries(self) -> Mapping[str, str]:
        if self._industry is None:
            from psycopg.rows import tuple_row

            with self._conn.cursor(row_factory=tuple_row) as cur:
                cur.execute("select name, industry from companies where industry is not null")
                self._industry = {n: i for n, i in cur.fetchall()}
        return self._industry

    def facts_for(self, person_id: str) -> Sequence[Fact]:
        return self.facts_for_many([person_id]).get(str(person_id), [])

    def facts_for_many(self, person_ids: Iterable[str]) -> dict[str, list[Fact]]:
        from psycopg.rows import tuple_row

        ids = [str(p) for p in person_ids]
        if not ids:
            return {}
        with self._conn.cursor(row_factory=tuple_row) as cur:
            cur.execute(
                "select e.person_id::text, e.field, e.value, coalesce(e.chunk_id::text, e.value->'citations'->>0), "
                "coalesce(c.occurred_at, d.occurred_at, e.created_at) as at "
                "from extractions e left join chunks c on c.id = e.chunk_id left join documents d on d.id = e.document_id "
                "where e.person_id = any(%s::uuid[]) and e.review_state = any(%s) "
                "order by at desc, e.id", (ids, list(self._states)))
            rows = cur.fetchall()
        industries = self._industries()
        seen_single: set[tuple[str, str]] = set()
        out: dict[str, list[Fact]] = {}
        for pid, field, value, chunk_id, _at in rows:   # newest first
            if not chunk_id or not isinstance(value, dict):
                continue
            if field in SINGLE_VALUED:
                if (pid, field) in seen_single:
                    continue
                seen_single.add((pid, field))
            out.setdefault(pid, []).extend(facts_from_extraction(field, value, chunk_id, industries))
        return out


def default_fact_source(conn: Any | None = None, *, fallback: FactSource | None = None, **kwargs: Any) -> FactSource:
    """The fact source matching uses by default: the database's extraction rows when a connection is configured,
    otherwise ``fallback`` (the rule-based stand-in the benchmark builds from text, or an empty static source)."""
    if conn is not None:
        return DbFactSource(conn, **kwargs)
    if fallback is not None:
        return fallback
    return _EmptyFactSource()


class _EmptyFactSource:
    def facts_for(self, person_id: str) -> Sequence[Fact]:
        return ()


"""Hard rules after the re-rank: plain code, no model.

Rules compare a candidate's extracted facts with what the search requires: compensation expectation
against the search's salary range, location against the search location or relocation willingness, and
the listed must-haves. A miss never removes the candidate. It attaches a flag (for example
"won't relocate", "above range") to the result, and flagged candidates sort below unflagged ones at
similar scores.

The seam: facts are read through ``FactSource``. Today ``StaticFactSource`` serves them from memory
(tests, the benchmark). When structured extraction writes ``extractions`` rows to the database, a
source that reads those rows implements the same one method and nothing else changes.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from .facts import Fact

FLAG_NO_RELOCATE = "won't relocate"
FLAG_ABOVE_RANGE = "above range"
FLAG_MISSING_PREFIX = "missing must-have: "


@runtime_checkable
class FactSource(Protocol):
    def facts_for(self, person_id: str) -> Sequence[Fact]: ...


class StaticFactSource:
    def __init__(self, facts: Mapping[str, Sequence[Fact]]):
        self._facts = facts

    def facts_for(self, person_id: str) -> Sequence[Fact]:
        return self._facts.get(person_id, ())


@dataclass(frozen=True)
class SearchRequirements:
    salary_min: int | None = None            # whole currency units per year, e.g. 110000
    salary_max: int | None = None            # whole currency units per year, e.g. 250000
    location: str | None = None              # e.g. "Boston"; matched case-insensitively as a substring
    must_have_terms: tuple[str, ...] = ()    # each must appear in some fact value (case-insensitive)


def parse_comp_floor(text: str) -> int | None:
    """Lowest figure of a stated range: "$187-247k base" -> 187000; "$210,000 base" -> 210000."""
    nums = re.findall(r"\d[\d,]*", text)
    if not nums:
        return None
    first = int(nums[0].replace(",", ""))
    return first * 1000 if first < 1000 else first


def flags_for(facts: Iterable[Fact], req: SearchRequirements) -> list[str]:
    facts = list(facts)
    flags: list[str] = []
    by = {}
    for f in facts:
        by.setdefault(f.field, []).append(f.value)
    reloc = [v.lower() for v in by.get("relocation", [])]
    if req.location:
        locs = [v.lower() for v in by.get("location", [])]
        here = any(req.location.lower() in v for v in locs)
        if not here and any("not relocating" in v for v in reloc) and "open to relocating" not in reloc:
            flags.append(FLAG_NO_RELOCATE)
    if req.salary_max is not None:
        floors = [c for c in (parse_comp_floor(v) for v in by.get("compensation", [])) if c is not None]
        if floors and min(floors) > req.salary_max:
            flags.append(FLAG_ABOVE_RANGE)
    haystack = " ".join(f.value.lower() for f in facts)
    for term in req.must_have_terms:
        if term.lower() not in haystack:
            flags.append(FLAG_MISSING_PREFIX + term)
    return flags


def apply_rules(matches, source: FactSource, req: SearchRequirements, penalty_fraction: float = 0.25) -> list:
    """Attach flags to each match and re-sort: flagged below unflagged at similar scores.

    The sort key is ``score - penalty_fraction * spread * len(flags)`` where score is the re-rank score
    (or cosine when there is none) and spread is max minus min score over ``matches``. So a flagged
    candidate drops by a quarter of the whole score range per flag: it still outranks an unflagged
    candidate who scores far lower. Mutates and returns the matches.
    """
    if not matches:
        return list(matches)
    def base(m):
        return m.rerank_score if m.rerank_score is not None else m.cosine
    scores = [base(m) for m in matches]
    spread = (max(scores) - min(scores)) or 1.0
    for m in matches:
        m.flags = flags_for(source.facts_for(m.person_id), req)
    return sorted(matches, key=lambda m: (-(base(m) - penalty_fraction * spread * len(m.flags)), m.person_id))

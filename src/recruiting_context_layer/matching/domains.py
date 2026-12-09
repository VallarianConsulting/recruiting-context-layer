"""The four matching domains: skills, experience, wants, evidence.

One blended vector blurs a detailed profile, so each candidate gets one text (and vector) per domain and
each search gets the same four, matched to its counterpart:

1. ``skills``      what they work with: skills facts and the sentences that describe recent work
2. ``experience``  career history: title, seniority, employer, industry and the history lines
3. ``wants``       compensation, location and relocation, timing and notice, interest
4. ``evidence``    what they actually said: the email and transcript quotes behind the facts

Every domain text goes through ``strip_identity`` (names, pronouns, photos) like the single profile text.
A domain with no text is absent: it is not embedded, and the blend leaves it out (see ``blend``).
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence

from .facts import Fact
from .strip import strip_identity

DOMAINS = ("skills", "experience", "wants", "evidence")

# Default blend weights. Set once from what each domain measures, not tuned on the benchmark.
DEFAULT_WEIGHTS: dict[str, float] = {"skills": 0.30, "experience": 0.35, "wants": 0.15, "evidence": 0.20}

# What a person reads on a result: the wants domain is mostly pay and location.
LABELS = {"skills": "skills", "experience": "experience", "wants": "pay and location fit", "evidence": "evidence"}

# Words that route a weight override to a domain: "location x2" doubles the wants domain.
ALIASES = {"location": "wants", "relocation": "wants", "pay": "wants", "comp": "wants", "compensation": "wants",
           "timing": "wants", "notice": "wants", "interest": "wants", "history": "experience",
           "quotes": "evidence", "transcript": "evidence"}

STRONG_AT = 0.70      # cosine at or above: "strong"
WEAK_BELOW = 0.50     # cosine below: "weak"; in between: "fair"

MAX_DOMAIN_SENTENCES = 8
MAX_DOMAIN_CHARS = 600
MAX_EVIDENCE_QUOTES = 6

FACT_DOMAIN = {"skills": "skills", "title": "experience", "seniority": "experience", "employer": "experience",
               "industry": "experience", "relocation": "wants", "compensation": "wants", "location": "wants",
               "timing": "wants", "interest": "wants"}

_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
WANTS_RE = re.compile(
    r"relocat|\bmove\b|\bremote\b|\bhybrid\b|\bon-?site\b|\bcommut|notice|\bavailable\b|\bstart(?:ing)? (?:in|on|date)\b|"
    r"\bweeks?\b|\bmonths?\b|\bcomp\b|compensation|salary|\bbase\b|bonus|equity|\$\d|\bpay\b|"
    r"interested|\bopen to\b|\bexcited\b|not looking|not (?:actively )?searching|looking for|\bwant", re.IGNORECASE)
SKILLS_RE = re.compile(
    r"recent work|\bworked? (?:on|with)\b|working (?:on|with)\b|\bexperience (?:in|with)\b|\bexpertise\b|\bskills?\b|"
    r"\bbuilt\b|\bled\b|\bshipped\b|\bmanag(?:ed|ing)\b|\bdelivered\b|\bimplemented\b|\bowned\b|\bresponsible for\b",
    re.IGNORECASE)


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SPLIT.split(text) if s and s.strip()]


def pick_sentences(texts: Iterable[str], pattern: re.Pattern[str], limit: int = MAX_DOMAIN_SENTENCES) -> list[str]:
    out, seen = [], set()
    for t in texts:
        for s in sentences(t):
            key = s.lower()
            if key not in seen and pattern.search(s):
                seen.add(key)
                out.append(s)
                if len(out) >= limit:
                    return out
    return out


def _cap(parts: Sequence[str], names: Iterable[str]) -> str:
    return strip_identity("\n".join(p for p in parts if p), names)[:MAX_DOMAIN_CHARS * 2].strip()


def candidate_domain_texts(names: Iterable[str], facts: Sequence[Fact], history: Sequence[str],
                           chunks: Sequence[tuple[str, str]]) -> dict[str, str]:
    """Per-domain texts for one candidate, stripped. Domains with nothing to say are left out."""
    names = list(names)
    by_domain: dict[str, list[Fact]] = {d: [] for d in DOMAINS}
    for f in facts:
        d = FACT_DOMAIN.get(f.field)
        if d:
            by_domain[d].append(f)
    clean = [(cid, strip_identity(raw, names)) for cid, raw in chunks[:MAX_EVIDENCE_QUOTES * 4]]
    clean = [(cid, t) for cid, t in clean if t]
    texts = [t for _, t in clean]
    cited = {f.chunk_id for f in facts}

    skills = [f.sentence() + "." for f in by_domain["skills"]] + pick_sentences(texts, SKILLS_RE, 4)
    experience = [f.sentence() + "." for f in by_domain["experience"]] + [h + "." for h in history if h]
    wants = [f.sentence() + "." for f in by_domain["wants"]] + pick_sentences(texts, WANTS_RE)
    quotes = [t for cid, t in sorted(clean, key=lambda x: x[0] not in cited)][:MAX_EVIDENCE_QUOTES]
    evidence = [q[:MAX_DOMAIN_CHARS] for q in quotes]

    out = {"skills": _cap(_dedupe(skills), names), "experience": _cap(_dedupe(experience), names),
           "wants": _cap(_dedupe(wants), names), "evidence": strip_identity("\n".join(evidence), names)}
    return {d: t for d, t in out.items() if t}


def _dedupe(parts: Iterable[str]) -> list[str]:
    seen, out = set(), []
    for p in parts:
        if p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return out


def search_domain_texts(brief, requirements=None, full_text: str = "") -> dict[str, str]:
    """The same four domains for a search. Domains the search says nothing about are left out.

    ``brief`` is a ``SearchBrief``; ``requirements`` an optional ``SearchRequirements`` (its location and
    salary ceiling feed the wants domain); ``full_text`` is the single search text, used for the evidence
    domain (the quotes a good match would have said).
    """
    role = brief.role_title + (f" at {brief.company}" if brief.company else "")
    wants_must = [m for m in brief.must_haves if WANTS_RE.search(m)]
    other_must = [m for m in brief.must_haves if m not in wants_must]

    skills = [f"Skills for {role}."]
    if other_must:
        skills.append("Must-haves: " + "; ".join(other_must) + ".")
    if brief.brief:
        skills.append(brief.brief)

    experience = [f"Experience for {role}."]
    if brief.seniority:
        experience.append(f"Seniority: {brief.seniority}.")
    if brief.industry:
        experience.append(f"Industry experience: {brief.industry}.")

    wants = []
    loc = brief.location or (requirements.location if requirements and requirements.location else "")
    if loc:
        wants.append(f"Location: {loc}. Open to relocating to {loc}.")
    pay = brief.pay or (f"up to ${requirements.salary_max:,} base" if requirements and requirements.salary_max else "")
    if pay:
        wants.append(f"Compensation expectation: {pay}.")
    if brief.timing:
        wants.append(f"Timing: {brief.timing}.")
    if wants_must:
        wants.append("Wants: " + "; ".join(wants_must) + ".")

    out = {"skills": "\n".join(skills), "experience": "\n".join(experience), "wants": "\n".join(wants),
           "evidence": full_text}
    return {d: t for d, t in out.items() if t.strip()}


def effective_weights(overrides: Mapping[str, float] | None = None) -> dict[str, float]:
    """Default weights scaled by per-search multipliers, normalised to sum to 1.

    ``{"location": 2}`` (alias of ``wants``) doubles the wants share before normalising. Unknown names and
    negative multipliers are refused.
    """
    w = dict(DEFAULT_WEIGHTS)
    for key, mult in (overrides or {}).items():
        d = ALIASES.get(key, key)
        if d not in DOMAINS:
            raise ValueError(f"unknown domain {key!r}; use one of {', '.join(DOMAINS)} (or an alias: {', '.join(ALIASES)})")
        if mult < 0:
            raise ValueError(f"weight multiplier for {key!r} must be >= 0")
        w[d] *= float(mult)
    total = sum(w.values())
    if total <= 0:
        raise ValueError("at least one domain weight must stay above zero")
    return {d: v / total for d, v in w.items()}


def blend(scores: Mapping[str, float | None], weights: Mapping[str, float]) -> float:
    """Weighted mean of the domain cosines that exist; missing domains drop out and the rest re-weight."""
    num = den = 0.0
    for d, s in scores.items():
        if s is None:
            continue
        w = weights.get(d, 0.0)
        num += w * s
        den += w
    return num / den if den else 0.0


def band(score: float) -> str:
    return "strong" if score >= STRONG_AT else "weak" if score < WEAK_BELOW else "fair"


def describe(scores: Mapping[str, float | None]) -> str:
    """"strong on skills 0.82, weak on pay and location fit 0.31, no data on evidence"."""
    parts = []
    for d in DOMAINS:
        if d not in scores:
            continue
        s = scores[d]
        parts.append(f"no data on {LABELS[d]}" if s is None else f"{band(s)} on {LABELS[d]} {s:.2f}")
    return ", ".join(parts)

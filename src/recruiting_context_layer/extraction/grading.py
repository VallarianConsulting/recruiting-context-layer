"""Grading of extracted facts against the generator's held-out labels. Pure functions; no network, no database.

Label value shapes (see the generator README): strings, `"$294-330k"`, `"6 weeks"`, `"open to relocating"` /
`"not relocating"`, enum `high|medium|low`, and lists of strings.
"""

from __future__ import annotations

import re
from typing import Any

from .extractor import ExtractedFact

# label field name -> extraction field name
LABEL_TO_FIELD = {
    "current_title": "current_title", "current_company": "current_company", "compensation": "compensation",
    "notice_period": "notice_period", "location": "location", "relocation": "relocation",
    "interest_level": "interest_level", "objections": "objections", "skills": "skills",
}


def norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().strip(".,;").lower()


def norm_item(s: str) -> str:
    """List items compare without a leading article: "the commute" and "commute" are the same objection."""
    return re.sub(r"^(the|a|an) ", "", norm(s))


def parse_comp(label: str) -> tuple[int, int]:
    m = re.fullmatch(r"\$(\d+)-(\d+)k", label.strip())
    if not m:
        raise ValueError(f"unrecognised compensation label {label!r}")
    return int(m.group(1)) * 1000, int(m.group(2)) * 1000


def parse_notice_weeks(label: str) -> int:
    m = re.fullmatch(r"(\d+) weeks?", label.strip())
    if not m:
        raise ValueError(f"unrecognised notice label {label!r}")
    return int(m.group(1))


def notice_weeks(value: dict) -> int | None:
    """The extracted notice period in whole weeks, or None when it is not a whole number of weeks."""
    amount, unit = value["amount"], value["unit"]
    if unit == "weeks":
        return amount
    if unit == "days" and amount % 7 == 0:
        return amount // 7
    return None


def is_correct(field: str, expected: Any, fact: ExtractedFact | None) -> bool:
    """True when the extracted fact equals the label. A missing fact is wrong."""
    if fact is None:
        return False
    v = fact.value
    if field in ("current_title", "current_company", "location"):
        return norm(v["value"]) == norm(expected)
    if field == "compensation":
        lo, hi = parse_comp(expected)
        return (v["amount_min"] == lo and v.get("amount_max") == hi
                and v["currency"].upper() == "USD" and v["period"] == "year")
    if field == "notice_period":
        return notice_weeks(v) == parse_notice_weeks(expected)
    if field == "relocation":
        return v["value"] == ("open" if expected == "open to relocating" else "not_open")
    if field == "interest_level":
        return v["value"] == expected
    if field in ("objections", "skills"):
        return {norm_item(x) for x in v["values"]} == {norm_item(x) for x in expected}
    raise ValueError(f"unknown field {field!r}")


def grade_document(labels: dict[str, Any], facts: dict[str, ExtractedFact]) -> dict[str, bool]:
    return {f: is_correct(LABEL_TO_FIELD[f], exp, facts.get(LABEL_TO_FIELD[f])) for f, exp in labels.items()}

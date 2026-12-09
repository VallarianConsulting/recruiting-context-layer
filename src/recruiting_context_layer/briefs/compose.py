"""The facts sections of a brief, written by code from extraction rows. No model is involved, so these lines
say exactly what the extraction stored, each citing the chunk ids the extraction cited."""

from __future__ import annotations

from .model import Bundle, FactRow, Line, Section

SECTION_TITLES = {
    "current_role": "Current role",
    "compensation": "Compensation",
    "notice": "Notice period",
    "location": "Location and relocation",
    "interest": "Interest in the role",
    "objections": "Objections",
    "key_skills": "Key skills",
}
FACT_SECTIONS = tuple(SECTION_TITLES)
ALL_FIELDS = ("current_title", "current_company", "compensation", "notice_period", "location", "relocation",
              "interest_level", "objections", "skills")


def pick(facts: list[FactRow], field: str) -> FactRow | None:
    """The fact to show for a field: never a rejected one; approved before auto before queued; then the more
    confident, then the newer. A fact with no citation cannot be shown."""
    rank = {"approved": 0, "auto": 1, "queued": 2}
    cands = [f for f in facts if f.field == field and f.review_state in rank and f.citations]
    if not cands:
        return None
    cands.sort(key=lambda f: (rank[f.review_state], -(f.confidence or 0.0), _neg(f.at)))
    return cands[0]


def _neg(at: str) -> tuple:
    return tuple(-ord(c) for c in at)     # newer ISO strings sort first


def _tag(f: FactRow) -> str:
    return " (unreviewed)" if f.review_state == "queued" else ""


def _money(v: dict) -> str:
    lo, hi = v.get("amount_min"), v.get("amount_max")
    cur, per = v.get("currency", ""), v.get("period", "year")
    span = f"{lo:,}" if hi in (None, lo) else f"{lo:,} to {hi:,}"
    return f"{cur} {span} per {per}"


def build_fact_sections(bundle: Bundle) -> tuple[list[Section], list[str]]:
    """Returns (sections, not_stated fields)."""
    p = lambda name: pick(bundle.facts, name)   # noqa: E731
    sections = {k: Section(k, t) for k, t in SECTION_TITLES.items()}
    not_stated = [f for f in ALL_FIELDS if p(f) is None]

    title, company = p("current_title"), p("current_company")
    if title or company:
        text = "Current role: " + " at ".join(x for x in (title.value["value"] if title else None,
                                                          company.value["value"] if company else None) if x)
        cites = tuple(dict.fromkeys(c for f in (title, company) if f for c in f.citations))
        sections["current_role"].lines.append(Line(text + _tag(title or company), cites))

    comp = p("compensation")
    if comp:
        sections["compensation"].lines.append(Line(f"Expects {_money(comp.value)}" + _tag(comp), comp.citations))

    notice = p("notice_period")
    if notice:
        sections["notice"].lines.append(
            Line(f"Notice period: {notice.value['amount']} {notice.value['unit']}" + _tag(notice), notice.citations))

    loc, reloc = p("location"), p("relocation")
    if loc:
        sections["location"].lines.append(Line(f"Based in {loc.value['value']}" + _tag(loc), loc.citations))
    if reloc:
        word = "Open to relocating" if reloc.value["value"] == "open" else "Not open to relocating"
        sections["location"].lines.append(Line(word + _tag(reloc), reloc.citations))

    interest = p("interest_level")
    if interest:
        sections["interest"].lines.append(
            Line(f"Interest level: {interest.value['value']}" + _tag(interest), interest.citations))

    obj = p("objections")
    if obj:
        for v in obj.value.get("values", []):
            sections["objections"].lines.append(Line(f"Objection raised: {v}" + _tag(obj), obj.citations))

    skills = p("skills")
    if skills:
        sections["key_skills"].lines.append(
            Line("Key skills: " + ", ".join(skills.value.get("values", [])) + _tag(skills), skills.citations))

    return [sections[k] for k in FACT_SECTIONS], not_stated

"""Document bodies for the sample world: emails and interview transcripts.

Bodies are assembled from templates. When a document belongs to the held-out
graded set (M4), its body states the labelled facts, so extraction accuracy
can be graded against the ground-truth file. String-field values appear in
the document verbatim; enum fields (interest_level) carry their canonical
value.

Field names match the M4 extraction schema:
current_title, current_company, compensation, notice_period, location,
relocation, interest_level, objections, skills.
"""

from __future__ import annotations

import random

# The fields M4 extracts, in reporting order.
FACT_FIELDS = (
    "current_title",
    "current_company",
    "compensation",
    "notice_period",
    "location",
    "relocation",
    "interest_level",
    "objections",
    "skills",
)

RECRUITER_QUESTIONS = {
    "interest_level": "What are you looking for in your next move?",
    "compensation": "Where does compensation need to land for this to work?",
    "notice_period": "How soon could you start if an offer came?",
    "relocation": "Would relocation be on the table?",
    "objections": "What's giving you pause about a move right now?",
}


def state_facts(
    rng: random.Random,
    facts: dict,
    fields: list[str],
) -> list[str]:
    """Return one natural-language sentence per requested field.

    The sentence for a field contains the exact label value for that field, so
    the graded document and the ground-truth file agree character for character.
    """
    out = []
    for field in fields:
        value = facts[field]
        if field == "current_title":
            out.append(f"I'm currently a {value}.")
        elif field == "current_company":
            out.append(f"I'm at {value} now.")
        elif field == "compensation":
            lo, hi = value
            out.append(
                rng.choice(
                    [
                        f"On comp, I'm targeting ${lo}-{hi}k base.",
                        f"For base I'm looking at ${lo}-{hi}k.",
                        f"Comp needs to land somewhere around ${lo}-{hi}k base.",
                    ]
                )
            )
        elif field == "notice_period":
            out.append(
                rng.choice(
                    [
                        f"My notice period is {value} weeks.",
                        f"I'm on a notice period of {value} weeks.",
                        f"I can give {value} weeks' notice.",
                    ]
                )
            )
        elif field == "location":
            out.append(f"I'm based in {value}.")
        elif field == "relocation":
            if value == "open to relocating":
                out.append("Relocation is on the table for me — I'd be open to relocating.")
            else:
                out.append("Relocation isn't on the table — I'm not relocating right now.")
        elif field == "interest_level":
            out.append(
                {
                    "high": "This role sounds like a strong fit — I'm very interested.",
                    "medium": "I'd consider it — moderately interested, depends on the details.",
                    "low": "Honestly I'm not looking to move right now, but happy to stay in touch.",
                }[value]
            )
        elif field == "objections":
            joined = " and ".join(value)
            out.append(f"My main concern is {joined}.")
        elif field == "skills":
            out.append(f"Most of my recent work has been {value[0]} and {value[1]}.")
    return out


def candidate_summary(rng: random.Random, facts: dict) -> str:
    """The candidate's ATS summary: every job-relevant fact, in the phrasings
    the fact extractor (matching/facts.py) reads. Every candidate carries one,
    so all four matching domains have text to work with."""
    lo, hi = facts["compensation"]
    np_ = facts["notice_period"]
    return " ".join([
        f"Most of my recent work has been {' and '.join(facts['skills'])}.",
        f"On comp, I'm targeting ${lo}-{hi}k base.",
        f"Based in {facts['location']}.",
        rng.choice([f"I can start in {np_} weeks.", f"My notice period is {np_} weeks."]),
        ("I'd be open to relocating." if facts["relocation"] == "open to relocating"
         else "I'm not relocating right now."),
        {"high": "I'm actively looking for the right move.",
         "medium": "I'm interested in the right move — happy to talk.",
         "low": "I'm not looking to move, but open to the right role."}[facts["interest_level"]],
    ])


def candidate_background(rng: random.Random, facts: dict) -> str:
    """A candidate's self-description for mail and transcripts: skills, then a
    rotation of wants facts — varied across appearances, always extractor-readable."""
    lo, hi = facts["compensation"]
    np_ = facts["notice_period"]
    wants = [
        f"On comp, I'm targeting ${lo}-{hi}k base.",
        f"Based in {facts['location']}.",
        rng.choice([f"I can start in {np_} weeks.", f"My notice period is {np_} weeks."]),
        {"high": "I'm actively looking for the right move.",
         "medium": "I'm interested in the right move — happy to talk.",
         "low": "I'm not looking to move, but open to the right role."}[facts["interest_level"]],
        ("I'd be open to relocating." if facts["relocation"] == "open to relocating"
         else "I'm not relocating right now."),
    ]
    return " ".join([f"Most of my recent work has been {' and '.join(facts['skills'])}."]
                    + rng.sample(wants, k=2))


def email_body(
    rng: random.Random,
    greeting: str,
    signoff: str,
    facts: dict | None = None,
    fields: list[str] | None = None,
) -> str:
    """A short business email body, optionally stating the given facts."""
    parts = [greeting]
    openers = [
        "Thanks for the note — following up on my side.",
        "Quick update for you.",
        "Circling back with the details you asked for.",
        "Sharing where I've landed on a few things.",
    ]
    parts.append(rng.choice(openers))
    if facts is not None and fields:
        parts.extend(state_facts(rng, facts, fields))
    closers = [
        "Happy to talk through any of it on a call.",
        "Let me know if you want the long version.",
        "Talk soon.",
    ]
    parts.append(rng.choice(closers))
    parts.append(signoff)
    return "\n\n".join(parts)


def transcript_turns(
    rng: random.Random,
    recruiter_name: str,
    candidate_name: str,
    facts: dict,
    fields: list[str],
) -> list[tuple[str, str]]:
    """An interview dialogue: recruiter asks, candidate answers.

    The candidate's answers state exactly the labelled facts for `fields`.
    Returns (speaker, text) pairs in order.
    """
    turns: list[tuple[str, str]] = []
    turns.append((recruiter_name, "Thanks for making time. Let's get started — tell me about you."))
    turns.append(
        (
            candidate_name,
            "Sure. "
            + " ".join(
                state_facts(
                    rng,
                    facts,
                    [f for f in fields if f in ("current_title", "current_company", "location", "skills")],
                )
            ),
        )
    )
    asked = {"current_title", "current_company", "location", "skills"}
    for field, question in RECRUITER_QUESTIONS.items():
        if field not in fields or field in asked:
            continue
        turns.append((recruiter_name, question))
        answer = state_facts(rng, facts, [field])
        filler = [
            "Good question.",
            "Sure.",
            "Yeah, let me be straight with you.",
        ]
        turns.append((candidate_name, f"{rng.choice(filler)} {' '.join(answer)}"))
    turns.append((recruiter_name, "That's everything I needed — really appreciate your time."))
    return turns
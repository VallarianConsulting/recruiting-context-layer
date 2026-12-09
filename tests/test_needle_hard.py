"""Hard needle variant: the questions must NOT share key words with the fact.

The easy variant asks a question that repeats the fact's content words, so
full-text search can carry it and the score sits at the ceiling. The hard
variant rewords every question so no content word survives: full-text search
cannot carry the query at all, and the vector leg has to bridge the rewording
semantically. These tests lock that contract on the pure builder — the recall
numbers come from ``scripts/eval_needle.py --hard`` and are reported, not
asserted here.

No database needed: everything here is pure builder behaviour.
"""
from __future__ import annotations

import itertools
import re

from recruiting_context_layer.needle import (
    _AGENCIES,
    _ANIMALS,
    _DAYS,
    _EVENTS,
    _FACTS,
    _ITEMS,
    _LANGS,
    _LICENSES,
    _ORGS,
    _PETNAMES,
    _PLACES,
    _SKILLS,
    _TEAMS,
    _TOWNS,
    _YEARS,
    build_needle_world,
)

SEED = 20261208

# Function words: not "key words". Everything else counts as content.
STOPWORDS = frozenset("""
a an the and or but if then than that this these those is are was were be been
being am do does did doing have has had having do I he she it we you them his
her its their my your our of in on at to for with by from as into about over
under after before during while where when what which who whom how why not no
yes there here any some all both each few more most other such only own same
so too very can could would should will shall may might must also just per
via up down out off again once
""".split())


def content_words(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if t not in STOPWORDS}


_VOCAB = {
    "skill": _SKILLS, "place": _PLACES, "lang": _LANGS, "town": _TOWNS,
    "team": _TEAMS, "license": _LICENSES, "agency": _AGENCIES, "org": _ORGS,
    "day": _DAYS, "item": _ITEMS, "event": _EVENTS, "animal": _ANIMALS,
    "petname": _PETNAMES, "year": [str(y) for y in _YEARS], "n": [str(x) for x in range(3, 10)],
}


def _render_fact(template: str, name: str = "Ada Voss") -> list[str]:
    """Every rendering of a fact template over its slot vocabulary."""
    slots = sorted(set(re.findall(r"\{(\w+)\}", template)))
    slots = [s for s in slots if s != "name"]
    if not slots:
        return [template.format(name=name)]
    values = [_VOCAB[s] for s in slots]
    return [
        template.format(name=name, **dict(zip(slots, combo)))
        for combo in itertools.product(*values)
    ]


def test_hard_questions_share_no_content_words_with_any_rendering_of_their_fact():
    """Exhaustive over the slot vocabulary: every hard question must be
    disjoint, content-word-wise, from EVERY rendering of its fact — not just
    the one a given seed happens to pick."""
    from recruiting_context_layer.needle import _HARD_QUESTIONS

    assert len(_HARD_QUESTIONS) == len(_FACTS), "hard questions must align 1:1 with the facts"
    for (fact_tpl, _easy_q), question in zip(_FACTS, _HARD_QUESTIONS):
        q_words = content_words(question)
        assert q_words, f"hard question is empty after stopword removal: {question!r}"
        for fact in _render_fact(fact_tpl):
            shared = q_words & content_words(fact)
            assert not shared, (
                f"hard question shares {sorted(shared)} with its fact:\n"
                f"  Q: {question}\n  F: {fact}"
            )


def test_hard_variant_changes_the_question_and_nothing_else():
    easy = build_needle_world(
        SEED, candidates=4, docs_per_candidate=20, needles=3,
        depths=(0.1, 0.5, 0.9),
    )
    hard = build_needle_world(
        SEED, candidates=4, docs_per_candidate=20, needles=3,
        depths=(0.1, 0.5, 0.9), hard=True,
    )
    assert [n.fact for n in easy.needles] == [n.fact for n in hard.needles]
    assert [n.question for n in easy.needles] != [n.question for n in hard.needles]
    for e, h in zip(easy.needles, hard.needles):
        assert e.question != h.question
        assert content_words(h.question) & content_words(h.fact) == set()


def test_hard_world_builds_with_five_times_the_history():
    """The measurement shape the hard variant is for: 100 documents per
    candidate, needles still planted at their depths, one needle per
    document."""
    world = build_needle_world(
        SEED, candidates=4, docs_per_candidate=100, needles=3,
        depths=(0.0, 0.5, 1.0), hard=True,
    )
    assert len(world.documents) == 400
    by_code: dict[str, list] = {}
    for d in world.documents:
        by_code.setdefault(d.person_code, []).append(d)
    assert all(len(v) == 100 for v in by_code.values())
    for n in world.needles:
        docs = by_code[n.person_code]
        assert n.doc_seq == round((1.0 - n.depth) * 99)
        planted = [d for d in docs if d.doc_seq == n.doc_seq][0]
        assert n.fact in planted.content
        for n2 in world.needles:
            if n2 is not n:
                assert n2.fact not in planted.content, "needles must not share a document"

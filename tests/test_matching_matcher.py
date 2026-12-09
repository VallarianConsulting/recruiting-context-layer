"""Two-tower matcher with the stub models: ranking, re-rank of the top N, explanations that cite chunks, hard rules."""
from recruiting_context_layer.matching import (Fact, SearchBrief, SearchRequirements, StaticFactSource, StubReranker,
                                               TwoTowerMatcher, build_profile, extract_facts, flags_for, seniority_tier)
from recruiting_context_layer.matching.matcher import RERANK_TOP_N
from recruiting_context_layer.matching.rules import apply_rules, parse_comp_floor
from recruiting_context_layer.search import StubEmbedder

NAMES = ["Zara Caldwell"]
FINTECH = {"Meridian financial": "fintech"}


def profile(pid, chunks, employer=None):
    facts = []
    for cid, text in chunks:
        facts += extract_facts(cid, text, FINTECH, employer_hint=employer if cid.startswith("lever") else None)
    return build_profile(pid, NAMES, [], facts, chunks)


def make():
    m = TwoTowerMatcher(StubEmbedder(), StubReranker())
    m.index([
        profile("p1", [("g1", "Subject: Update\n\nHi Lara,\nShe leads finance.\n\nBest,\nZara Caldwell\n\n(For context: VP of Finance at Meridian financial.)"),
                       ("z1", "Relocation is on the table for me - I'd be open to relocating.")]),
        profile("p2", [("g2", "Hi Lara,\nQuick update.\n\n(For context: Director of Product at Harborventures.)")]),
        profile("p3", [("g3", "Nothing relevant about the role here.")]),
    ])
    return m


BRIEF = SearchBrief("s1", "VP of Finance", "Acme", "fintech", "vice president", "VP of Finance for Acme.",
                    ("seniority: vice president",))


def test_best_match_first_and_scores_are_cosines():
    top = make().match(BRIEF, limit=3)
    assert top[0].person_id == "p1"
    assert all(-1.0 <= m.cosine <= 1.0 for m in top)


def test_every_match_explains_itself_citing_chunks():
    for m in make().match(BRIEF, limit=3):
        if m.person_id == "p3":
            continue
        assert m.explanation
        assert all(r.chunk_id and r.kind in ("fact", "chunk") for r in m.explanation)
    best = make().match(BRIEF, limit=1)[0]
    assert {"g1"} <= {r.chunk_id for r in best.explanation}
    assert any(r.kind == "fact" and "vice president" in r.text for r in best.explanation)


def test_profile_text_is_stripped_before_embedding():
    p = profile("p1", [("g1", "Hi Lara,\nShe leads finance, he said. Zara Caldwell's note.\n\nBest,\nZara Caldwell")])
    for bad in ("Zara", "Caldwell", "Lara", " She ", " he "):
        assert bad not in p.text
        assert all(bad not in e.text for e in p.evidence)


def test_rerank_applies_to_top_n_only():
    class Spy:
        name = "spy"
        seen = 0

        def score(self, q, passages):
            Spy.seen = len(passages)
            return [0.0] * len(passages)

    m = TwoTowerMatcher(StubEmbedder(), Spy())
    m.index([profile(f"p{i}", [(f"c{i}", f"(For context: VP of Finance at Meridian financial.) {i}")]) for i in range(RERANK_TOP_N + 20)])
    assert len(m.rank(BRIEF)) == RERANK_TOP_N + 20
    assert Spy.seen == RERANK_TOP_N


def test_removed_person_never_returned():
    m = make()
    m.remove_person("p1")
    assert "p1" not in {x.person_id for x in m.rank(BRIEF)}


def test_seniority_tier_and_facts():
    assert [seniority_tier(t) for t in ("VP of Sales", "Chief Revenue Officer", "Director of Product", "Staff Engineer", "Senior Director of Engineering", "Plumber")] == \
        ["vp", "c_suite", "director", "senior", "senior", None]
    fs = {(f.field, f.value) for f in extract_facts("c", "x (For context: VP of Finance at Meridian financial.) I'm not relocating right now. Comp needs to land somewhere around $187-247k base.", FINTECH)}
    assert {("title", "VP of Finance"), ("employer", "Meridian financial"), ("industry", "fintech"), ("relocation", "not relocating"),
            ("compensation", "$187-247k base"), ("seniority", "vice president")} <= fs


# ---- hard rules
def F(field, value):
    return Fact(field, value, "c")


def test_comp_floor_parse():
    assert parse_comp_floor("$187-247k base") == 187000
    assert parse_comp_floor("$210,000 base") == 210000


def test_flags():
    req = SearchRequirements(salary_max=200000, location="Boston", must_have_terms=("M&A",))
    assert flags_for([F("relocation", "not relocating"), F("location", "Denver, CO"), F("compensation", "$250-300k base")], req) == \
        ["won't relocate", "above range", "missing must-have: M&A"]
    assert flags_for([F("relocation", "open to relocating"), F("compensation", "$150-190k base"), F("skills", "M&A integration")], req) == []
    assert "won't relocate" not in flags_for([F("relocation", "not relocating"), F("location", "Boston, MA")], req)


def test_flagged_sort_below_unflagged_at_similar_scores_but_are_kept():
    m = make()
    ranked = m.rank(BRIEF)
    top, second = ranked[0].person_id, ranked[1].person_id
    src = StaticFactSource({top: [F("relocation", "not relocating")], second: []})
    out = m.rank(BRIEF, requirements=SearchRequirements(location="Nowhere"), fact_source=src)
    pos = {x.person_id: i for i, x in enumerate(out)}
    assert len(out) == len(ranked)                       # never deleted
    flagged = next(x for x in out if x.person_id == top)
    assert flagged.flags == ["won't relocate"]
    assert pos[second] < pos[top] or ranked[0].cosine - ranked[1].cosine > 0.25 * (ranked[0].cosine - ranked[-1].cosine)


def test_apply_rules_penalty_scales_with_spread():
    from recruiting_context_layer.matching.matcher import Match
    ms = [Match("a", 0.90), Match("b", 0.89), Match("c", 0.10)]
    src = StaticFactSource({"a": [F("compensation", "$300k base")]})
    out = apply_rules(ms, src, SearchRequirements(salary_max=200000))
    assert [m.person_id for m in out] == ["b", "a", "c"]   # a is flagged: drops below b, still above far-lower c

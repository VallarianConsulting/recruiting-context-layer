"""Per-domain matching with the stub models: domain text builders, blend math, weight overrides, explanation fields."""
import pytest

from recruiting_context_layer.matching import (DEFAULT_WEIGHTS, DOMAINS, SearchBrief, SearchRequirements, StubReranker,
                                               TwoTowerMatcher, blend, build_profile, candidate_domain_texts, describe,
                                               effective_weights, extract_facts, search_domain_texts)
from recruiting_context_layer.matching.domain_bench import inject, verdict
from recruiting_context_layer.search import StubEmbedder

NAMES = ["Zara Caldwell"]
FINTECH = {"Meridian financial": "fintech"}

G1 = ("g1", "Subject: Update\n\nHi Lara,\nShe leads finance. Zara Caldwell's recent work has been M&A integration and treasury.\n\n"
            "Best,\nZara Caldwell\n\n(For context: VP of Finance at Meridian financial.)")
Z1 = ("z1", "Relocation is on the table for me - I'd be open to relocating. Comp needs to land somewhere around $187-247k base. "
            "I can start with two weeks notice. I like the weather here.")
G2 = ("g2", "Hi Lara,\nQuick update.\n\n(For context: Director of Product at Harborventures.) I'm not relocating right now.")


def profile(pid, chunks, history=()):
    facts = []
    for cid, text in chunks:
        facts += extract_facts(cid, text, FINTECH)
    return build_profile(pid, NAMES, list(history), facts, chunks)


def make(mode="domains", weights=None):
    m = TwoTowerMatcher(StubEmbedder(), StubReranker(), mode=mode, weights=weights)
    m.index([profile("p1", [G1, Z1], ["VP of Finance at Meridian financial"]), profile("p2", [G2]),
             profile("p3", [("g3", "Nothing relevant about the role here.")])])
    return m


BRIEF = SearchBrief("s1", "VP of Finance", "Acme", "fintech", "vice president", "VP of Finance for Acme, M&A integration.",
                    ("seniority: vice president", "open to relocating"))


# ---- domain text builders
def test_candidate_has_four_domain_texts_with_the_right_content():
    d = profile("p1", [G1, Z1], ["VP of Finance at Meridian financial"]).domains
    assert set(d) == set(DOMAINS)
    assert "M&A integration" in d["skills"]
    assert "Current title: VP of Finance" in d["experience"] and "Meridian financial" in d["experience"]
    assert "$187-247k base" in d["wants"] and "open to relocating" in d["wants"] and "two weeks notice" in d["wants"]
    assert "weather" not in d["wants"]
    assert "Relocation is on the table" in d["evidence"]


def test_empty_domains_are_left_out():
    d = profile("p3", [("g3", "Nothing relevant about the role here.")]).domains
    assert set(d) == {"evidence"}


@pytest.mark.parametrize("bad", ["Zara", "Caldwell", "Lara", " She ", " he ", "@"])
def test_every_domain_text_is_stripped_of_names_and_pronouns(bad):
    raw = ("g1", "Hi Lara,\nShe leads finance, he said. Zara Caldwell's recent work has been treasury. I'm not relocating. "
                 "Mail zara@example.com. Zara Caldwell's comp is $200k base.\n\nBest,\nZara Caldwell\n\n(For context: VP of Finance at Meridian financial.)")
    d = profile("p1", [raw], ["Zara Caldwell was VP of Finance at Meridian financial"]).domains
    assert d
    for domain, text in d.items():
        assert bad not in " " + text + " ", f"{bad!r} left in {domain}"


def test_single_profile_text_is_unchanged_by_domains():
    p = profile("p1", [G1, Z1])
    assert p.text and "Current title: VP of Finance" in p.text   # the single-vector baseline text is still built


def test_search_domain_texts():
    t = search_domain_texts(BRIEF, full_text="Search: VP of Finance")
    assert set(t) == set(DOMAINS)
    assert "Industry experience: fintech" in t["experience"] and "vice president" in t["experience"]
    assert "open to relocating" in t["wants"] and "open to relocating" not in t["skills"]
    req = SearchRequirements(salary_max=250000, location="Boston")
    w = search_domain_texts(SearchBrief("s", "CFO", location="", pay="", timing="Q1"), req)["wants"]
    assert "Boston" in w and "$250,000" in w and "Q1" in w
    assert "wants" not in search_domain_texts(SearchBrief("s", "CFO"))     # nothing said about wants: domain absent


# ---- blend math
def test_default_weights_sum_to_one_and_are_documented():
    assert sum(DEFAULT_WEIGHTS.values()) == pytest.approx(1.0)
    assert set(DEFAULT_WEIGHTS) == set(DOMAINS)
    assert "0.30" in open("docs/matching.md").read() and "skills 0.30" in open("docs/matching.md").read()


def test_blend_is_the_weighted_mean():
    w = effective_weights()
    s = {"skills": 0.8, "experience": 0.6, "wants": 0.4, "evidence": 0.2}
    assert blend(s, w) == pytest.approx(0.30 * 0.8 + 0.35 * 0.6 + 0.15 * 0.4 + 0.20 * 0.2)


def test_blend_reweights_over_missing_domains():
    w = effective_weights()
    got = blend({"skills": 0.8, "experience": None, "wants": 0.4, "evidence": None}, w)
    assert got == pytest.approx((0.30 * 0.8 + 0.15 * 0.4) / 0.45)
    assert blend({"skills": None}, w) == 0.0


# ---- weight overrides
def test_location_x2_doubles_the_wants_share():
    w = effective_weights({"location": 2})
    assert sum(w.values()) == pytest.approx(1.0)
    assert w["wants"] == pytest.approx(0.30 / 1.15)
    assert w["wants"] / w["skills"] == pytest.approx(2 * 0.15 / 0.30)


def test_bad_overrides_are_refused():
    with pytest.raises(ValueError, match="unknown domain"):
        effective_weights({"hobbies": 2})
    with pytest.raises(ValueError):
        effective_weights({"skills": -1})
    with pytest.raises(ValueError):
        effective_weights({d: 0 for d in DOMAINS})


def test_override_changes_the_ranking_and_the_blend():
    m = make()
    base = {x.person_id: x for x in m.rank(BRIEF)}
    wants_x10 = {x.person_id: x for x in m.rank(BRIEF, weights={"wants": 10})}
    for pid in base:   # same domain cosines, different blend
        assert base[pid].domain_scores == wants_x10[pid].domain_scores
    assert base["p1"].cosine != wants_x10["p1"].cosine
    only_wants = {x.person_id: x for x in m.rank(BRIEF, weights={"skills": 0, "experience": 0, "evidence": 0})}
    assert only_wants["p1"].cosine == pytest.approx(only_wants["p1"].domain_scores["wants"])


def test_brief_and_matcher_weights_are_applied_and_call_wins():
    brief = SearchBrief("s1", "VP of Finance", "Acme", "fintech", "vice president", "x", ("open to relocating",),
                        domain_weights=(("location", 5.0),))
    m = make(weights={"skills": 3})
    assert m.weights_for(brief) == effective_weights({"skills": 3, "location": 5.0})
    assert m.weights_for(brief, {"skills": 1}) == effective_weights({"skills": 1, "location": 5.0})


# ---- matcher in domain mode
def test_domain_mode_ranks_best_first_and_keeps_every_candidate():
    ranked = make().rank(BRIEF)
    assert ranked[0].person_id == "p1" and len(ranked) == 3
    assert all(set(m.domain_scores) <= set(DOMAINS) for m in ranked)
    p3 = next(m for m in ranked if m.person_id == "p3")
    assert p3.domain_scores["skills"] is None and p3.domain_scores["evidence"] is not None


def test_single_mode_is_untouched():
    m = make("single")
    assert m.rank(BRIEF)[0].person_id == "p1"
    assert all(not x.domain_scores for x in m.rank(BRIEF))
    assert make("domains").mode == "domains"
    with pytest.raises(ValueError):
        TwoTowerMatcher(StubEmbedder(), mode="triple")


def test_domain_mode_without_domain_vectors_says_so():
    m = TwoTowerMatcher(StubEmbedder(), mode="single")
    m.index([profile("p1", [G1])])
    m.mode = "domains"
    with pytest.raises(ValueError, match="index_domains"):
        m.rank(BRIEF)


def test_rerank_still_applies_to_the_top_n_in_domain_mode():
    class Spy:
        name = "spy"
        seen = 0

        def score(self, q, passages):
            Spy.seen = len(passages)
            return [0.0] * len(passages)

    m = TwoTowerMatcher(StubEmbedder(), Spy(), mode="domains")
    m.index([profile(f"p{i}", [(f"c{i}", f"(For context: VP of Finance at Meridian financial.) {i}")]) for i in range(70)])
    assert len(m.rank(BRIEF)) == 70 and Spy.seen == 50


def test_hard_rule_flags_are_unchanged_in_domain_mode():
    from recruiting_context_layer.matching import StaticFactSource
    m = make()
    facts = {p.person_id: p.facts for p in m._profiles.values()}
    out = m.rank(BRIEF, requirements=SearchRequirements(salary_max=150000, location="Nowhere"), fact_source=StaticFactSource(facts))
    flags = {x.person_id: x.flags for x in out}
    assert flags["p1"] == ["above range"] and flags["p2"] == ["won't relocate"]
    assert len(out) == 3


# ---- explanation
def test_explanation_reports_per_domain_scores_and_cited_facts():
    top = make().match(BRIEF, limit=1)[0]
    assert top.person_id == "p1"
    assert set(top.domain_scores) == set(DOMAINS) and all(isinstance(v, float) for v in top.domain_scores.values())
    text = top.domain_summary()
    for label in ("skills", "experience", "pay and location fit", "evidence"):
        assert label in text
    assert all(w in ("strong", "fair", "weak") for w in [seg.split(" on ")[0] for seg in text.split(", ")])
    assert {"g1", "z1"} <= {r.chunk_id for rs in top.domain_facts.values() for r in rs}
    assert any("Compensation expectation" in r.text for r in top.domain_facts["wants"])
    assert top.explanation and all(r.chunk_id for r in top.explanation)     # the single-mode explanation is still there


def test_describe_wording_and_bands():
    s = describe({"skills": 0.82, "experience": 0.6, "wants": 0.31, "evidence": None})
    assert s == "strong on skills 0.82, fair on experience 0.60, weak on pay and location fit 0.31, no data on evidence"


# ---- bench plumbing
def test_verdict_flips_only_when_four_domains_win_in_both_settings():
    def arms(a, b, c, d):
        return {k: {"precision@10": v} for k, v in zip(("single_cosine", "single_rerank", "domains_cosine", "domains_rerank"), (a, b, c, d))}
    assert verdict(arms(.5, .7, .6, .75))["default"] == "domains"
    assert verdict(arms(.5, .7, .6, .65))["default"] == "single"
    assert verdict(arms(.5, .7, .4, .75))["four_domain_wins"] is False


def test_inject_replaces_between_markers_and_appends_when_absent(tmp_path):
    f = tmp_path / "m.md"
    f.write_text("intro\n\n<!-- domain-results:start -->\nold\n<!-- domain-results:end -->\n\ntail\n")
    inject(f, "<!-- domain-results:start -->\nnew\n<!-- domain-results:end -->\n")
    assert f.read_text() == "intro\n\n<!-- domain-results:start -->\nnew\n<!-- domain-results:end -->\ntail\n"
    g = tmp_path / "n.md"
    g.write_text("only\n")
    inject(g, "<!-- domain-results:start -->\nnew\n<!-- domain-results:end -->\n")
    assert "new" in g.read_text()


# ---- facts the generator must state + the world wiring the bench needs

def test_facts_extractor_reads_location_timing_interest():
    text = ("Based in Austin. I can start in 8 weeks. My notice period is 3 months. "
            "I'm actively looking. Compensation expectation: $185-240k base. "
            "Most of my recent work has been M&A integration and treasury.")
    facts = extract_facts("c1", text)
    fields = {}
    for f in facts:
        fields.setdefault(f.field, []).append(f.value)
    assert fields.get("location") == ["Austin"]
    assert any("start in 8 weeks" in v for v in fields.get("timing", []))
    assert any("notice period" in v for v in fields.get("timing", []))
    assert "actively looking" in fields.get("interest", [])
    assert any("$185-240k base" in v for v in fields.get("compensation", []))
    assert any("M&A integration" in v for v in fields.get("skills", []))


def test_generated_world_wires_location_pay_timing_and_hard_rules(tmp_path):
    """The bench world now carries what the wants domain and hard rules read:
    brief location/pay/timing, per-search SearchRequirements, and facts that
    make the location/compensation rules fire on the generated world."""
    from recruiting_context_layer.generator import world as GW
    from recruiting_context_layer.matching.rules import StaticFactSource, flags_for
    from recruiting_context_layer.matching.world import load_world

    files, gt = GW.make_world(777, GW.SMALL)
    wdir, gdir = tmp_path / "world", tmp_path / "gt"
    for rel, content in files.items():
        (wdir / rel).parent.mkdir(parents=True, exist_ok=True)
        (wdir / rel).write_text(content)
    for rel, content in gt.items():
        (gdir / rel).parent.mkdir(parents=True, exist_ok=True)
        (gdir / rel).write_text(content)

    w = load_world(wdir, gdir)
    for brief in w.briefs.values():
        assert brief.location and brief.pay and brief.timing, brief
    assert w.requirements, "world carries no per-search SearchRequirements"
    for req in w.requirements.values():
        assert req.location and req.salary_max, req

    source = StaticFactSource(w.facts)
    loc_flag = range_flag = False
    for search_id, req in w.requirements.items():
        for pid in w.facts:
            flags = flags_for(source.facts_for(pid), req)
            loc_flag |= any("relocate" in f for f in flags)
            range_flag |= any("range" in f for f in flags)
    assert loc_flag, "no candidate ever trips the location rule"
    assert range_flag, "no candidate ever trips the compensation rule"

"""The learned ranker on top of retrieval: features
from what the system actually sees, a deterministic search split, and a
logistic-regression ranker trained on the train split and evaluated on
held-out searches only.

Notice is NOT a feature in this PR: the generator puts notice_period only in
the held-out label documents, never in world text, so no honest source exists
without a generator change — the fixed world was chosen (option b) and
the gap is listed as NOT DONE in the PR.
"""
import json
import re

from recruiting_context_layer.generator.world import SMALL, make_world
from recruiting_context_layer.matching.ranker import (
    FEATURES,
    LearnedRanker,
    feature_row,
    split_searches,
)
from recruiting_context_layer.matching.world import load_world


def _world(tmp_path, seed=20261208, scale=SMALL):
    world, gt = make_world(seed, scale)
    for root, files in (("w", world), ("g", gt)):
        for rel, content in files.items():
            p = tmp_path / root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
    return load_world(str(tmp_path / "w"), str(tmp_path / "g"), dataset_id="test")


def test_feature_set_is_the_specced_six():
    assert FEATURES == ("cosine", "tier_match", "industry_match",
                        "currently_at_client", "comp_in_range", "location_ok")


def _comp_bounds(value):
    """(lo, hi) in whole currency units from a '$150-230k base' fact value."""
    nums = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", value)]
    scaled = [n * 1000 if n < 1000 else n for n in nums]
    if not scaled:
        return None
    return scaled[0], scaled[1] if len(scaled) > 1 else scaled[0]


def test_feature_row_recomputes_from_world_data(tmp_path):
    """Every feature for every candidate of one search equals the value
    recomputed from the world's own fields: extracted facts, the ATS employer,
    the brief and the requirements — what the system sees, never the
    canonical block or the right-fit labels."""
    w = _world(tmp_path)
    sid = w.dataset.searches[0].search_id
    brief, req = w.briefs[sid], w.requirements[sid]
    for person in w.dataset.people:
        pid = person.person_id
        row = dict(zip(FEATURES, feature_row(w, sid, pid, 0.42)))
        assert row["cosine"] == 0.42
        by: dict[str, list[str]] = {}
        for f in w.facts.get(pid, []):
            by.setdefault(f.field, []).append(f.value)
        seniority = [v.lower() for v in by.get("seniority", [])]
        assert row["tier_match"] == int(bool(brief.seniority)
                                        and brief.seniority.lower() in seniority)
        ats = w.employer.get(pid, "")
        company = ats or (by["employer"][0] if by.get("employer") else "")
        assert row["currently_at_client"] == int(bool(brief.company) and company == brief.company)
        assert row["industry_match"] == int(bool(company)
                                            and w.industry_by_company.get(company) == brief.industry)
        locs = [v.lower() for v in by.get("location", [])]
        relocs = [v.lower() for v in by.get("relocation", [])]
        if req.location:
            loc_ok = (any(req.location.lower() in v for v in locs)
                      or "open to relocating" in relocs)
        else:
            loc_ok = True
        assert row["location_ok"] == int(loc_ok)
        comp = _comp_bounds(by["compensation"][0]) if by.get("compensation") else None
        if comp and req.salary_min is not None and req.salary_max is not None:
            in_range = comp[1] >= req.salary_min and comp[0] <= req.salary_max
        else:
            in_range = False
        assert row["comp_in_range"] == int(in_range)


def test_requirements_carry_the_whole_salary_band(tmp_path):
    """SearchRequirements gains salary_min: the band's floor, so the ranker's
    comp-in-range feature has both edges (only salary_max existed)."""
    w = _world(tmp_path)
    searches = {}
    for line in (tmp_path / "w" / "searches.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        searches[row["id"]] = row
    for sid, req in w.requirements.items():
        assert req.salary_min == searches[sid]["salary_min"]
        assert req.salary_max == searches[sid]["salary_max"]


def test_split_searches_is_deterministic_disjoint_and_eighty_twenty():
    ids = [f"s{i:03d}" for i in range(100)]
    a = split_searches(ids, seed=7)
    b = split_searches(ids, seed=7)
    assert a == b
    train, held = a
    assert not set(train) & set(held)
    assert set(train) | set(held) == set(ids)
    assert len(train) == 80 and len(held) == 20


def test_learned_ranker_trains_on_train_and_ranks_held_out(tmp_path):
    """The ranker fits on the train split's (search, candidate) pairs labelled
    by the fits truth, then ranks a held-out search's candidates by learned
    score: deterministic, over the full candidate set, and it keeps its split
    (the leakage guard the bench table relies on)."""
    w = _world(tmp_path)
    all_ids = [s.search_id for s in w.dataset.searches]
    train, held = split_searches(all_ids, seed=20261208)
    ranker = LearnedRanker(seed=20261208).fit(w, train)
    assert set(ranker.train_ids) == set(train)
    pids = [p.person_id for p in w.dataset.people]
    cosines = {pid: (i % 50) / 100.0 for i, pid in enumerate(pids)}
    r1 = ranker.rank(w, held[0], pids, cosines)
    r2 = ranker.rank(w, held[0], pids, cosines)
    assert r1 == r2
    assert set(r1) == set(pids)
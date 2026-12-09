"""M3 identity resolution tests.

Three layers are tested here:
- deterministic rules (exact email/phone/LinkedIn) — no Splink needed;
- the band logic (high merge / middle review queue / low separate) with an
  injected scorer, so it is testable without training;
- the loader/grading path against the generator's ground truth, plus a
  real Splink run at SMALL scale holding the spec's F1 bar.
"""

from __future__ import annotations

import json
import os
import tempfile

import pytest

from recruiting_context_layer.generator import world as W
from recruiting_context_layer.identity import (
    IdentityRecord,
    Grade,
    Resolution,
    canonicalise_first_name,
    grade_resolution,
    load_world_records,
    resolve_records,
    splink_scorer,
)

SEED = 777


def rec(source, rid, name=None, email=None, phone=None, linkedin=None,
        kind="message_participant"):
    return IdentityRecord(
        source=source,
        source_record_id=rid,
        kind=kind,
        display_name=name,
        emails=(email,) if email else (),
        phone=phone,
        linkedin_url=linkedin,
    )


def constant_scorer(score_map):
    """A scorer stub: returns the score for each given pair, 0.0 otherwise."""
    def scorer(records, already_merged):
        out = []
        keys = [r.key for r in records]
        for i in range(len(keys)):
            for j in range(i + 1, len(keys)):
                pair = frozenset((keys[i], keys[j]))
                out.append((keys[i], keys[j], score_map.get(pair, 0.0)))
        return out
    return scorer


# ------------------------------------------------------------- deterministic


def test_exact_email_merges_across_sources():
    records = [
        rec("lever", "L1", name="Robert Smith", email="bob.smith@gmail.com",
            kind="candidate_record"),
        rec("gmail", "G1:from", name="Bob Smith", email="bob.smith@gmail.com"),
        rec("gmail", "G2:to", name="R. Smith", email="BOB.SMITH@GMAIL.COM"),
    ]
    res = resolve_records(records)  # scorer=None: deterministic only
    assert res.cluster_of("lever", "L1") == res.cluster_of("gmail", "G1:from")
    assert res.cluster_of("gmail", "G1:from") == res.cluster_of("gmail", "G2:to")


def test_exact_phone_and_linkedin_merge():
    records = [
        rec("lever", "L1", name="Robert Smith", kind="candidate_record",
            phone="+1-555-0100", linkedin="https://www.linkedin.com/in/robert-smith-1"),
        rec("calendar", "C1:att:0", name="Bob Smith", phone="+1-555-0100"),
        rec("zoom", "T1:spk:0", name="R Smith",
            linkedin="https://www.linkedin.com/in/robert-smith-1"),
        rec("gmail", "G1:from", name="Someone Else", email="other@x.com"),
    ]
    res = resolve_records(records)
    assert res.cluster_of("lever", "L1") == res.cluster_of("calendar", "C1:att:0")
    assert res.cluster_of("lever", "L1") == res.cluster_of("zoom", "T1:spk:0")
    assert res.cluster_of("lever", "L1") != res.cluster_of("gmail", "G1:from")


def test_distinct_people_stay_separate():
    records = [
        rec("lever", "L1", name="Alice Wong", email="alice.wong@proton.me",
            kind="candidate_record"),
        rec("gmail", "G1:from", name="Alice Wong", email="alice.wong@proton.me"),
        rec("gmail", "G2:from", name="Brian Cole", email="brian.cole@fastmail.com"),
        rec("lever", "L2", name="Brian Cole", email="brian.cole@fastmail.com",
            kind="candidate_record"),
    ]
    res = resolve_records(records)
    assert res.cluster_of("lever", "L1") == res.cluster_of("gmail", "G1:from")
    assert res.cluster_of("lever", "L2") == res.cluster_of("gmail", "G2:from")
    assert res.cluster_of("lever", "L1") != res.cluster_of("lever", "L2")


# ------------------------------------------------------------------- bands


def test_high_band_merges_middle_band_queues_low_band_separates():
    key_a = ("lever", "L1")
    key_b = ("gmail", "G1:from")
    key_c = ("calendar", "C1:att:0")
    key_d = ("zoom", "T1:spk:0")
    records = [
        rec("lever", "L1", name="Margaret Chen", kind="candidate_record"),
        rec("gmail", "G1:from", name="Peggy Chen"),
        rec("calendar", "C1:att:0", name="M. Chen"),
        rec("zoom", "T1:spk:0", name="Marguerite C"),
    ]
    scores = {
        frozenset((key_a, key_b)): 0.97,   # high -> merge
        frozenset((key_a, key_c)): 0.70,   # middle -> review queue
        frozenset((key_a, key_d)): 0.10,   # low -> separate
    }
    res = resolve_records(records, scorer=constant_scorer(scores))
    assert res.cluster_of(*key_a) == res.cluster_of(*key_b), "high band must merge"
    assert res.cluster_of(*key_a) != res.cluster_of(*key_c), "middle band must not merge"
    assert res.cluster_of(*key_a) != res.cluster_of(*key_d), "low band must not merge"
    queued = {pair for pair, _ in res.review_pairs}
    assert frozenset((key_a, key_c)) in queued
    assert all(score >= res.review_low for _, score in res.review_pairs)
    assert all(score < res.high for _, score in res.review_pairs)


def test_review_queue_reports_scores():
    key_a, key_b = ("lever", "L1"), ("gmail", "G1:from")
    records = [rec("lever", "L1", name="X Y", kind="candidate_record"),
               rec("gmail", "G1:from", name="X Y")]
    scores = {frozenset((key_a, key_b)): 0.66}
    res = resolve_records(records, scorer=constant_scorer(scores))
    assert len(res.review_pairs) == 1
    pair, score = res.review_pairs[0]
    assert score == 0.66
    assert set(pair) == {key_a, key_b}


# --------------------------------------------------------------- nicknames


def test_nickname_canonicalisation():
    assert canonicalise_first_name("Peggy") == "margaret"
    assert canonicalise_first_name("Bob") == "robert"
    assert canonicalise_first_name("Margaret") == "margaret"
    assert canonicalise_first_name("Zqxrl") == "zqxrl"  # unknown names untouched


# ------------------------------------------------------------ grading math


def test_grade_resolution_math():
    records = [
        rec("lever", "L1", kind="candidate_record"),
        rec("gmail", "G1:from"),
        rec("gmail", "G2:from"),
        rec("calendar", "C1:att:0"),
    ]
    # truth: L1+G1 are person P1; G2+C1 are person P2
    truth = {
        ("lever", "L1"): "P1",
        ("gmail", "G1:from"): "P1",
        ("gmail", "G2:from"): "P2",
        ("calendar", "C1:att:0"): "P2",
    }
    # predicted: one cluster {L1, G1} (correct) and {G2, C1} (correct).
    # Built by hand: the deterministic rules alone would not merge records
    # with no shared identifiers, and this test grades the math, not the model.
    res = Resolution._for_test(
        records,
        cluster_map={
            ("lever", "L1"): 0, ("gmail", "G1:from"): 0,
            ("gmail", "G2:from"): 1, ("calendar", "C1:att:0"): 1,
        },
        review_pairs=[], high=0.9, review_low=0.5,
    )
    g = grade_resolution(records, res, truth)
    assert g.true_pairs == 2 and g.predicted_pairs == 2 and g.correct_pairs == 2
    assert g.precision == 1.0 and g.recall == 1.0 and g.f1 == 1.0
    assert g.review_queue_size == 0

    # a wrong merge drops precision
    res2 = Resolution._for_test(
        records,
        cluster_map={
            ("lever", "L1"): 0, ("gmail", "G1:from"): 0,
            ("gmail", "G2:from"): 0, ("calendar", "C1:att:0"): 1,
        },
        review_pairs=[], high=0.9, review_low=0.5,
    )
    g2 = grade_resolution(records, res2, truth)
    # truth pairs: L1-G1 (P1), G2-C1 (P2) = 2; predicted pairs: L1-G1, L1-G2, G1-G2 = 3
    assert g2.true_pairs == 2 and g2.predicted_pairs == 3 and g2.correct_pairs == 1
    assert g2.precision == pytest.approx(1 / 3)
    assert g2.recall == 0.5
    assert g2.f1 == pytest.approx(2 * (1 / 3) * 0.5 / ((1 / 3) + 0.5))


# ------------------------------------------------------- loader vs ground truth


@pytest.fixture(scope="module")
def small_world(tmp_path_factory):
    world, gt = W.make_world(SEED, W.SMALL)
    root = tmp_path_factory.mktemp("small-world")
    for rel, text in world.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return root, gt


def test_loader_finds_every_ground_truth_record(small_world):
    root, gt = small_world
    records = load_world_records(root)
    loaded = {r.key for r in records}
    truth_keys = set()
    for line in gt["clusters.jsonl"].splitlines():
        c = json.loads(line)
        for r in c["records"]:
            truth_keys.add((r["source"], r["source_record_id"]))
    missing = truth_keys - loaded
    assert not missing, f"loader missed {len(missing)} ground-truth records, e.g. {sorted(missing)[:3]}"


def test_spec_scale_f1_bar_on_small_world(small_world):
    """The real Splink scorer at SMALL scale must hold the spec's bar.

    The spec-scale eval report (scripts/eval_identity.py) is the headline
    evidence; this test keeps the model honest on every suite run.
    """
    root, gt = small_world
    records = load_world_records(root)
    truth = {}
    for line in gt["clusters.jsonl"].splitlines():
        c = json.loads(line)
        for r in c["records"]:
            truth[(r["source"], r["source_record_id"])] = c["person_id"]
    res = resolve_records(records, scorer=splink_scorer)  # real Splink, EM-trained
    g = grade_resolution(records, res, truth)
    assert g.f1 >= 0.95, (
        f"F1 {g.f1:.4f} below the 0.95 bar "
        f"(precision {g.precision:.4f}, recall {g.recall:.4f}, "
        f"review queue {g.review_queue_size})"
    )

# ---------------------------------------------------------------------------------------------------------
# Name-variant pass: name-only transcript speakers (exports without a participant list)
# ---------------------------------------------------------------------------------------------------------


def test_name_only_speaker_joins_the_identified_cluster_by_exact_name():
    """A Zoom VTT export carries no participant list, so a transcript speaker
    arrives with no email, phone or LinkedIn and the identifier rules cannot
    reach them — the two live-DB e2e tests failed exactly here.
    An unambiguous canonical name must link the speaker to the ATS record."""
    records = [
        rec("lever", "c1", name="Kofi Marchetti", email="kofi.marchetti@outlook.com"),
        rec("zoom", "t1#Kofi Marchetti", name="Kofi Marchetti", kind="transcript_speaker"),
    ]
    res = resolve_records(records, scorer=None)
    assert res.cluster_map[records[0].key] == res.cluster_map[records[1].key]


def test_name_variant_pass_canonicalises_nicknames():
    records = [
        rec("lever", "c1", name="Edward Marchetti", email="edward@x.com"),
        rec("zoom", "t1#Ed Marchetti", name="Ed Marchetti", kind="transcript_speaker"),
    ]
    res = resolve_records(records, scorer=None)
    assert res.cluster_map[records[0].key] == res.cluster_map[records[1].key]


def test_name_variant_pass_tolerates_a_surname_typo():
    records = [
        rec("lever", "c1", name="Theodore Caldwell", email="theodore@x.com"),
        rec("zoom", "t1#Theodore aCldwell", name="Theodore aCldwell", kind="transcript_speaker"),
    ]
    res = resolve_records(records, scorer=None)
    assert res.cluster_map[records[0].key] == res.cluster_map[records[1].key]


def test_name_variant_pass_refuses_an_ambiguous_name():
    """Two identified people share the name: the name-only speaker stays
    separate rather than being merged onto a guess."""
    records = [
        rec("lever", "c1", name="Charles Bramble", email="charles@x.com"),
        rec("lever", "c2", name="Charles Bramble", email="cbramble@y.com"),
        rec("zoom", "t1#Charles Bramble", name="Charles Bramble", kind="transcript_speaker"),
    ]
    res = resolve_records(records, scorer=None)
    assert res.cluster_map[records[0].key] != res.cluster_map[records[2].key]
    assert res.cluster_map[records[1].key] != res.cluster_map[records[2].key]


def test_name_variant_pass_leaves_unrelated_names_alone():
    records = [
        rec("lever", "c1", name="Kofi Marchetti", email="kofi@x.com"),
        rec("zoom", "t1#Silas Aldridge", name="Silas Aldridge", kind="transcript_speaker"),
    ]
    res = resolve_records(records, scorer=None)
    assert res.cluster_map[records[0].key] != res.cluster_map[records[1].key]


def test_name_variant_pass_merges_only_against_identified_records():
    """Two name-only records with the same name are not guessed together:
    the pass links speakers to ATS records, never speakers to each other."""
    records = [
        rec("zoom", "t1#Silas Aldridge", name="Silas Aldridge", kind="transcript_speaker"),
        rec("zoom", "t2#Silas Aldridge", name="Silas Aldridge", kind="transcript_speaker"),
    ]
    res = resolve_records(records, scorer=None)
    assert res.cluster_map[records[0].key] != res.cluster_map[records[1].key]

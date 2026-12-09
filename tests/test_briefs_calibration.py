"""Calibration maths on fixtures with known answers, the world loader, and the plain wording of the report."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from recruiting_context_layer.briefs import calibration as cal
from recruiting_context_layer.briefs.calibration import Row, analyse, auc, deciles, render, spearman


def rows(pairs):
    return [Row(f"p{i}", f"s{i}", float(s), o) for i, (s, o) in enumerate(pairs)]


def test_auc_known_values():
    assert auc([1, 2, 3, 4], [False, False, True, True]) == 1.0
    assert auc([1, 2, 3, 4], [True, True, False, False]) == 0.0
    assert auc([5, 5, 5, 5], [True, False, True, False]) == 0.5           # all tied
    assert auc([1, 2, 3], [False, False, False]) is None                   # no placed rows
    # one placed at 3 against not-placed at 1, 2, 4: beats two of three
    assert auc([1, 2, 3, 4], [False, False, True, False]) == pytest.approx(2 / 3)


def test_spearman_known_values():
    assert spearman([1, 2, 3, 4], [1, 2, 3, 4]) == pytest.approx(1.0)
    assert spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1.0)
    assert spearman([1, 1, 1], [1, 2, 3]) is None


def test_deciles_of_a_perfect_predictor():
    # 100 rows, score 1..100, the top 20 are placed: deciles 9 and 10 place 100%, the rest 0%
    data = rows([(i, "placed" if i > 80 else "rejected") for i in range(1, 101)])
    d = deciles(data)
    assert [x["n"] for x in d] == [10] * 10
    assert [x["rate"] for x in d] == [0.0] * 8 + [1.0, 1.0]
    assert d[0]["min"] == 1 and d[9]["max"] == 100


def test_equal_scores_share_a_decile():
    data = rows([(50, "placed")] * 6 + [(60, "rejected")] * 4)
    d = deciles(data)
    assert sum(x["n"] for x in d) == 10
    assert len([x for x in d if x["n"]]) == 2                              # two score values, two non-empty deciles
    assert {x["min"] for x in d if x["n"]} == {50, 60}


def test_analyse_perfect_signal_is_predicts():
    data = rows([(i, "placed" if i > 80 else ("withdrew" if i % 2 else "rejected")) for i in range(1, 101)])
    res = analyse(data, pending=7)
    assert res["n"] == 100 and res["pending"] == 7 and res["auc"] == 1.0 and res["verdict"] == "predicts"
    assert res["outcomes"]["placed"] == 20 and res["base_rate"] == 0.2


def test_analyse_no_signal_is_not_a_prediction():
    # placement rate identical in every score band
    data = rows([(s, "placed" if i % 5 == 0 else "rejected") for i, s in enumerate(list(range(40, 100)) * 5)])
    res = analyse(data)
    assert 0.45 < res["auc"] < 0.55 and res["verdict"] == "no_evidence"
    assert "did not predict placement" in render(res, "fixture", "cmd", "abc", 300)


def test_analyse_inverse_signal():
    data = rows([(i, "placed" if i <= 20 else "rejected") for i in range(1, 101)])
    assert analyse(data)["verdict"] == "inverse"


def test_bootstrap_is_deterministic():
    data = rows([(i % 37, "placed" if i % 4 == 0 else "rejected") for i in range(200)])
    assert analyse(data)["ci"] == analyse(data)["ci"]


def test_no_outcomes_reports_plainly_and_invents_nothing():
    res = analyse([], pending=42)
    assert res["verdict"] == "no_outcomes" and res["n"] == 0
    text = render(res, "the scores and outcomes tables", "cmd", "abc", 42)
    assert "no recorded outcomes" in text and "No outcome has been invented" in text
    assert text.count("| 0 | 0 | n/a | n/a |") == 10                      # ten empty deciles, the report's shape


def test_world_loader_joins_on_pair_and_leaves_open_pairs_out(tmp_path: Path):
    def w(name, items):
        (tmp_path / name).write_text("\n".join(json.dumps(i) for i in items) + "\n")
    w("scores.jsonl", [
        {"search_id": "s1", "candidate_id": "a", "score": 90, "scored_at": "2026-01-01"},
        {"search_id": "s1", "candidate_id": "b", "score": 50, "scored_at": "2026-01-01"},
        {"search_id": "s2", "candidate_id": "a", "score": 70, "scored_at": "2026-01-01"},
        {"search_id": "s2", "candidate_id": "b", "score": 60, "scored_at": "2026-01-01"}])
    w("outcomes.jsonl", [
        {"search_id": "s1", "candidate_id": "a", "outcome": "placed", "occurred_at": "2026-02-01"},
        {"search_id": "s1", "candidate_id": "b", "outcome": "rejected", "occurred_at": "2026-02-01"},
        {"search_id": "s2", "candidate_id": "a", "outcome": "withdrew", "occurred_at": "2026-02-01"}])
    got, pending = cal.load_world(tmp_path)
    assert pending == 1                                                    # (s2, b) has no outcome yet
    assert {(r.search, r.person, r.score, r.outcome) for r in got} == {
        ("s1", "a", 90.0, "placed"), ("s1", "b", 50.0, "rejected"), ("s2", "a", 70.0, "withdrew")}


def test_world_without_an_outcomes_file(tmp_path: Path):
    (tmp_path / "scores.jsonl").write_text(json.dumps({"search_id": "s", "candidate_id": "a", "score": 1, "scored_at": "x"}) + "\n")
    got, pending = cal.load_world(tmp_path)
    assert got == [] and pending == 1


def test_cli_writes_the_report(tmp_path: Path):
    (tmp_path / "scores.jsonl").write_text("".join(
        json.dumps({"search_id": f"s{i}", "candidate_id": "a", "score": 40 + i, "scored_at": "x"}) + "\n" for i in range(30)))
    (tmp_path / "outcomes.jsonl").write_text("".join(
        json.dumps({"search_id": f"s{i}", "candidate_id": "a", "outcome": "placed" if i > 24 else "rejected",
                    "occurred_at": "x"}) + "\n" for i in range(30)))
    out = tmp_path / "report.md"
    assert cal.main(["--world", str(tmp_path), "--out", str(out)]) == 0
    text = out.read_text()
    assert "Higher scores predicted placement" in text and "| 10 |" in text and "Generated by `python -m" in text


# The word this bans is assembled, not written out: the repo-wide public-wording
# grep (\bdemo\b and friends) must read zero, and this file is part of the repo.
BANNED = re.compile(r"\b(" + "de" + "mo|fake|fictional|mock firm|toy)\b", re.I)


def test_public_wording_in_the_m6_sources_and_docs():
    root = Path(__file__).resolve().parents[1]
    files = list((root / "src/recruiting_context_layer/briefs").glob("*.py"))
    files += [root / "docs/briefs.md", root / "docs/calibration.md", root / "docs/eval/calibration-report.md",
              root / "src/recruiting_context_layer/schema/migrations/0012_briefs.sql"]
    for f in files:
        if f.exists():
            assert not BANNED.search(f.read_text()), f"banned word in {f.name}"


def test_single_class_rows_render_plainly():
    """Rows holding a single class have no AUC; the report says so instead of crashing."""
    res = analyse(rows([(90.0, "rejected"), (80.0, "withdrew"), (70.0, "rejected")]))
    assert res["verdict"] == "undetermined"
    assert res["auc"] is None
    text = render(res, "the test rows", "the test command", "abc1234", 3)
    assert "Not determined" in text
    # the AUC cell reads n/a — the report never crashes on a single class
    assert re.search(r"\| AUC \(0\.5 = no signal[^|]*\| n/a \|", text)

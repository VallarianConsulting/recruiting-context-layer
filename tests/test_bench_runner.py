import json
import subprocess
import sys
from pathlib import Path

import pytest

from recruiting_context_layer.bench import (AfterNotBuilt, GroundTruthError, JsonGroundTruth, KeywordRetriever,
                                            RetrievalResult, load_dataset, run_benchmark, write_report)

FX = Path(__file__).parent / "fixtures" / "bench"
ROOT = Path(__file__).resolve().parents[1]


def _load():
    ds = load_dataset(FX / "dataset.json")
    return ds, JsonGroundTruth(FX / "ground_truth.json")


def test_fixture_loads():
    ds, gt = _load()
    assert len(ds.people) == 15 and len(ds.searches) == 4
    assert gt.right_fit_ids("s04") == set()


def test_end_to_end_writes_both_files_with_provenance(tmp_path):
    ds, gt = _load()
    rep = run_benchmark(ds, gt, KeywordRetriever(ds), AfterNotBuilt(), command="cmd x")
    jp, mp = write_report(rep, tmp_path)
    data = json.loads(jp.read_text())
    assert mp.read_text().startswith("# Benchmark report")
    m = data["systems"]["before"]["metrics"]["recall@10"]
    assert m["status"] == "measured" and 0 < m["value"] <= 1
    assert m["searches_scored"] == 3 and m["searches_skipped_empty_truth"] == 1
    p = m["provenance"]
    assert p["command"] == "cmd x" and p["git_sha"] and p["timestamp"]
    assert p["dataset"] == {"id": "bench-fixture-v1", "people": 15, "searches": 4}
    t = data["systems"]["before"]["metrics"]["time_to_shortlist_s"]
    assert t["median"] >= 0 and t["p90"] >= t["median"]


def test_after_slot_reports_not_measured_never_zero(tmp_path):
    ds, gt = _load()
    rep = run_benchmark(ds, gt, KeywordRetriever(ds), AfterNotBuilt(), command="c")
    after = rep["systems"]["after"]
    assert after["status"] == "not_built"
    for m in after["metrics"].values():
        assert m["value"] is None and m["display"] == "not measured yet"
    md = write_report(rep, tmp_path)[1].read_text()
    assert "not measured yet" in md and "not built yet" in md


def test_brief_grading_through_runner_flags_foreign_fact():
    ds, gt = _load()

    class Leaky:
        name = "leaky"

        def search(self, spec):
            return RetrievalResult(["p01"], briefs={"p01": ["Based in Boston", "Based in Lisbon"]})

    rep = run_benchmark(ds, gt, Leaky(), AfterNotBuilt(), command="c")
    m = rep["systems"]["before"]["metrics"]
    assert m["foreign_facts"]["value"] == 4 and m["foreign_facts"]["passed"] is False  # 1 per search x 4
    assert m["brief_fact_recall"]["facts_present"] == 4


def test_no_briefs_means_not_measured():
    ds, gt = _load()
    rep = run_benchmark(ds, gt, KeywordRetriever(ds), AfterNotBuilt(), command="c")
    assert rep["systems"]["before"]["metrics"]["foreign_facts"]["value"] is None


def test_search_set_mismatch_is_an_error(tmp_path):
    ds, _ = _load()
    gtd = json.loads((FX / "ground_truth.json").read_text())
    gtd["searches"].pop()
    p = tmp_path / "gt.json"
    p.write_text(json.dumps(gtd))
    with pytest.raises(ValueError, match="differ"):
        run_benchmark(ds, JsonGroundTruth(p), KeywordRetriever(ds), AfterNotBuilt(), command="c")


@pytest.mark.parametrize("mutate,msg", [
    (lambda d: d.pop("searches"), "missing required field 'searches'"),
    (lambda d: d.update(schema_version=9), "schema_version"),
    (lambda d: d["searches"][0].update(right_fit_ids="p01"), "must be list"),
    (lambda d: d["searches"][0].update(right_fit_ids=["ghost"]), "not listed under people"),
    (lambda d: d["people"].append(d["people"][0]), "duplicate person_id"),
])
def test_malformed_ground_truth_raises_clear_error(tmp_path, mutate, msg):
    d = json.loads((FX / "ground_truth.json").read_text())
    mutate(d)
    p = tmp_path / "gt.json"
    p.write_text(json.dumps(d))
    with pytest.raises(GroundTruthError, match=msg):
        JsonGroundTruth(p)


def test_not_json_and_missing_file(tmp_path):
    p = tmp_path / "x.json"
    p.write_text("{nope")
    with pytest.raises(GroundTruthError, match="not valid JSON"):
        JsonGroundTruth(p)
    with pytest.raises(GroundTruthError, match="not found"):
        JsonGroundTruth(tmp_path / "absent.json")


def test_cli_refuses_malformed_input(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("[]")
    r = subprocess.run([sys.executable, str(ROOT / "scripts/run_bench.py"), "--dataset", str(FX / "dataset.json"),
                        "--ground-truth", str(bad), "--out", str(tmp_path / "o")], capture_output=True, text=True)
    assert r.returncode == 2 and "top level must be an object" in r.stderr
    assert not (tmp_path / "o").exists()

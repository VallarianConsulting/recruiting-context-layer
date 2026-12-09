"""The A/B script on a small generated world with stub models: report files and the injected docs table."""
import json

from recruiting_context_layer.generator.world import SMALL, make_world
from recruiting_context_layer.matching.domain_bench import run


def test_ab_report_is_generated_and_injected(tmp_path):
    world, gt = make_world(20261208, SMALL)
    for root, files in (("w", world), ("g", gt)):
        for rel, content in files.items():
            p = tmp_path / root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
    docs = tmp_path / "matching.md"
    docs.write_text("# m\n\n<!-- domain-results:start -->\nplaceholder\n<!-- domain-results:end -->\n")
    report = run(str(tmp_path / "w"), str(tmp_path / "g"), str(tmp_path / "out"), docs=str(docs), stub=True, command="test")
    assert set(report["arms"]) == {"single_cosine", "single_rerank", "domains_cosine", "domains_rerank"}
    for arm in report["arms"].values():
        assert 0.0 <= arm["precision@10"] <= 1.0 and arm["time_median_s"] >= 0
        assert {"precision@25", "recall@10"} <= set(arm)
    assert report["verdict"]["default"] in ("single", "domains")
    json.loads((tmp_path / "out" / "bench-report.json").read_text())
    md = (tmp_path / "out" / "bench-report.md").read_text()
    assert "precision@10" in md and "time per search" in md
    injected = docs.read_text()
    assert "placeholder" not in injected and "precision@10" in injected and "four domains + re-rank" in injected


def test_run_arm_passes_requirements_and_fact_source(tmp_path, monkeypatch):
    """Every matcher.rank call inside the A/B arms carries the search's
    requirements and the world's extracted facts — the domain arms run through
    the hard rules too, like the main bench.
    Before the wiring the arms scored with no requirements and no fact
    source, so the rules never fired there."""
    from recruiting_context_layer.matching import matcher as matcher_mod
    from recruiting_context_layer.matching.domain_bench import run
    from recruiting_context_layer.matching.world import load_world

    world, gt = make_world(20261208, SMALL)
    for root, files in (("w", world), ("g", gt)):
        for rel, content in files.items():
            p = tmp_path / root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")

    captured = []
    real_rank = matcher_mod.TwoTowerMatcher.rank
    def spy(self, brief, sv=None, requirements=None, fact_source=None, weights=None):
        captured.append((brief.search_id, requirements, fact_source))
        return real_rank(self, brief, sv, requirements, fact_source, weights)
    monkeypatch.setattr(matcher_mod.TwoTowerMatcher, "rank", spy)

    run(str(tmp_path / "w"), str(tmp_path / "g"), str(tmp_path / "out"), stub=True, command="test")
    assert captured, "matcher.rank was never called"
    loaded = load_world(str(tmp_path / "w"), str(tmp_path / "g"), dataset_id="spy")
    for sid, req, fs in captured:
        assert req == loaded.requirements.get(sid), sid
        assert fs is not None, sid

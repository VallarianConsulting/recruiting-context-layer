"""The matcher plugged into the bench harness as `after`, on a small generated world with stub models."""
import json

from recruiting_context_layer.generator.world import SMALL, make_world
from recruiting_context_layer.matching.bench import run


def test_after_slot_runs_and_reports_generated_numbers(tmp_path):
    world, gt = make_world(20261208, SMALL)
    for root, files in (("w", world), ("g", gt)):
        for rel, content in files.items():
            p = tmp_path / root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
    report = run(str(tmp_path / "w"), str(tmp_path / "g"), str(tmp_path / "out"), stub=True, command="test")
    after = report["systems"]["after"]
    assert after["status"] == "measured"
    assert after["metrics"]["recall@10"]["value"] is not None
    x = report["matching"]
    for system in ("before", "after", "after_cosine_only"):
        assert 0.0 <= x[system]["precision@10"] <= 1.0
    assert x["example"]["top"] and all(t["explanation"] for t in x["example"]["top"][:1])
    assert "precision@10" in (tmp_path / "out" / "bench-report.md").read_text()
    json.loads((tmp_path / "out" / "bench-report.json").read_text())


def test_matching_table_reports_five_methods_on_the_held_out_split(tmp_path):
    """The report carries the specced comparison table: random,
    keyword, cosine, cosine+rerank and the learned ranker — each with
    precision@10 and recall@50, all measured on the same held-out searches
    (the ranker trains on the train split only, seed fixed)."""
    from recruiting_context_layer.matching.ranker import split_searches

    world, gt = make_world(20261208, SMALL)
    for root, files in (("w", world), ("g", gt)):
        for rel, content in files.items():
            p = tmp_path / root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
    report = run(str(tmp_path / "w"), str(tmp_path / "g"), str(tmp_path / "out"), stub=True, command="test")
    x = report["matching"]
    table = x["table"]
    assert set(table) == {"random", "keyword", "cosine", "cosine_rerank", "ranker"}
    for method, m in table.items():
        assert 0.0 <= m["precision@10"] <= 1.0, method
        assert 0.0 <= m["recall@50"] <= 1.0, method
    meta = x["table_meta"]
    assert meta["evaluated_on"] == "held_out"
    all_ids = sorted(json.loads(line)["id"]
                     for line in (tmp_path / "w" / "searches.jsonl").read_text(encoding="utf-8").splitlines())
    _, held = split_searches(all_ids, seed=meta["split_seed"])
    assert len(held) == meta["held_out_searches"]
    assert "ranker" in (tmp_path / "out" / "bench-report.md").read_text()

"""Reciprocal rank fusion math, checked by hand."""
import pytest

from recruiting_context_layer.search import rrf_fuse


def test_two_rankings_hand_computed():
    out = dict(rrf_fuse([["a", "b", "c"], ["b", "d"]], k=60))
    assert out["a"] == pytest.approx(1 / 61)
    assert out["b"] == pytest.approx(1 / 62 + 1 / 61)
    assert out["c"] == pytest.approx(1 / 63)
    assert out["d"] == pytest.approx(1 / 62)


def test_order_best_first_and_item_in_both_lists_wins():
    fused = rrf_fuse([["a", "b", "c"], ["b", "d"]])
    assert [i for i, _ in fused] == ["b", "a", "d", "c"]


def test_ties_break_by_first_appearance():
    assert [i for i, _ in rrf_fuse([["x", "y"], ["y", "x"]])] == ["x", "y"]


def test_duplicates_in_one_ranking_count_once_at_best_rank():
    assert dict(rrf_fuse([["a", "a", "b"]], k=0)) == {"a": 1.0, "b": 0.5}


def test_empty_and_negative_k():
    assert rrf_fuse([]) == [] and rrf_fuse([[], []]) == []
    with pytest.raises(ValueError):
        rrf_fuse([["a"]], k=-1)

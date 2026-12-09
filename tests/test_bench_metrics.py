import pytest

from recruiting_context_layer.bench.metrics import brief_accuracy, median, percentile, recall_at_k


def test_recall_exact_values():
    ranked = ["a", "x", "b", "y", "c"]
    truth = {"a", "b", "c", "d"}
    assert recall_at_k(ranked, truth, 1) == 0.25
    assert recall_at_k(ranked, truth, 3) == 0.5
    assert recall_at_k(ranked, truth, 10) == 0.75


def test_recall_empty_truth_is_none_not_zero():
    assert recall_at_k(["a"], set(), 10) is None


def test_recall_bad_k():
    with pytest.raises(ValueError):
        recall_at_k(["a"], {"a"}, 0)


def test_percentiles():
    assert median([3, 1, 2]) == 2
    assert median([1, 2, 3, 4]) == 2.5
    assert percentile(list(range(1, 11)), 90) == 9
    assert percentile([], 90) is None


def test_brief_accuracy_counts_wrong_person_fact():
    facts = {"p1": {"Based in Boston", "Likes CFO roles"}, "p2": {"Based in Lisbon"}}
    briefs = {"p1": ["based in  boston", "Based in Lisbon"], "p2": ["Based in Lisbon"]}
    g = brief_accuracy(briefs, facts)
    assert g["facts_expected"] == 3 and g["facts_present"] == 2
    assert g["fact_recall"] == pytest.approx(2 / 3)
    assert g["foreign_facts"] == 1  # p2's fact stated in p1's brief


def test_brief_accuracy_clean_brief_has_zero_foreign():
    g = brief_accuracy({"p1": ["Based in Boston"]}, {"p1": {"Based in Boston"}, "p2": {"X"}})
    assert g["foreign_facts"] == 0 and g["fact_recall"] == 1.0

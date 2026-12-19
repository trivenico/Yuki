import pytest

from evaluation.memory_retrieval_metrics import retrieval_metrics


def test_metrics_report_rank_quality():
    result = retrieval_metrics(["a", "b", "c"], {"b", "c"}, k=3)
    assert result["precision_at_k"] == pytest.approx(2 / 3)
    assert result["recall_at_k"] == 1.0
    assert result["reciprocal_rank"] == 0.5
    assert 0.0 < result["ndcg_at_k"] <= 1.0


def test_empty_relevance_has_zero_recall_and_ndcg():
    result = retrieval_metrics(["a"], set(), k=5)
    assert result["recall_at_k"] == 0.0
    assert result["ndcg_at_k"] == 0.0


def test_rejects_duplicate_ranked_ids_and_invalid_k():
    with pytest.raises(ValueError):
        retrieval_metrics(["a", "a"], {"a"})
    with pytest.raises(ValueError):
        retrieval_metrics(["a"], {"a"}, k=0)

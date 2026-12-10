"""Tests for the optional local BM25S memory retriever."""
import sys
import types
from types import SimpleNamespace

import pytest

from companion.bm25_memory_retriever import BM25MemoryRetriever


class FakeBM25:
    def __init__(self, **kwargs):
        self.corpus = []

    def index(self, corpus, show_progress=True):
        self.corpus = corpus

    def retrieve(self, queries, *, k, show_progress=True):
        scores = [
            sum(token in document for token in queries[0])
            for document in self.corpus
        ]
        ranked = sorted(range(len(scores)), key=lambda i: (-scores[i], -i))[:k]
        return SimpleNamespace(
            documents=[[ranked_id for ranked_id in ranked]],
            scores=[[scores[ranked_id] for ranked_id in ranked]],
        )


def fake_bm25s():
    return types.SimpleNamespace(BM25=FakeBM25)


def test_bm25_retriever_returns_ranked_ids_only(monkeypatch):
    monkeypatch.setitem(sys.modules, "bm25s", fake_bm25s())
    rows = BM25MemoryRetriever().search(
        "deployment region",
        entries=[
            {"id": "old", "text": "The project has a deployment region."},
            {"id": "new", "text": "Deployment region is east."},
            {"id": "unrelated", "text": "Favorite music is jazz."},
        ],
        limit=2,
    )
    assert [row["id"] for row in rows] == ["new", "old"]
    assert all(0.0 < row["score"] <= 1.0 for row in rows)
    assert all(set(row) == {"id", "score"} for row in rows)


def test_bm25_retriever_returns_empty_for_no_token_overlap(monkeypatch):
    monkeypatch.setitem(sys.modules, "bm25s", fake_bm25s())
    rows = BM25MemoryRetriever().search(
        "unmatchedterm",
        entries=[{"id": "a", "text": "Remember the office location."}],
        limit=5,
    )
    assert rows == []


@pytest.mark.parametrize("kwargs", [
    {"k1": True}, {"k1": float("nan")}, {"b": -0.1}, {"b": 1.1},
])
def test_bm25_configuration_rejects_invalid_parameters(kwargs):
    with pytest.raises(ValueError):
        BM25MemoryRetriever(**kwargs)


@pytest.mark.parametrize("entries", [
    [{"id": "bad\\nid", "text": "valid text"}],
    [{"id": "valid", "text": " "}],
    [{"id": "valid", "text": "x" * 4001}],
])
def test_bm25_retriever_rejects_malformed_snapshot(entries, monkeypatch):
    monkeypatch.setitem(sys.modules, "bm25s", fake_bm25s())
    with pytest.raises(ValueError):
        BM25MemoryRetriever().search("valid query", entries=entries, limit=5)


def test_bm25_retriever_requires_optional_extra_when_used(monkeypatch):
    import builtins

    original_import = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name == "bm25s":
            raise ImportError("not installed")
        return original_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "bm25s", raising=False)
    monkeypatch.setattr(builtins, "__import__", blocked)
    with pytest.raises(RuntimeError, match="memory-bm25"):
        BM25MemoryRetriever().search(
            "deployment",
            entries=[{"id": "a", "text": "deployment planning"}],
            limit=5,
        )

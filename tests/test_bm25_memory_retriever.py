"""Tests for the optional local BM25 memory retriever."""
import sys
import types

import pytest

from companion.bm25_memory_retriever import BM25MemoryRetriever


class FakeBM25:
    def __init__(self, corpus, **kwargs):
        self.corpus = corpus

    def get_scores(self, query_tokens):
        return [
            sum(token in document for token in query_tokens)
            for document in self.corpus
        ]


def test_bm25_retriever_returns_ranked_ids_only(monkeypatch):
    monkeypatch.setitem(sys.modules, "rank_bm25", types.SimpleNamespace(BM25Okapi=FakeBM25))
    retriever = BM25MemoryRetriever()
    rows = retriever.search(
        "deployment region",
        entries=[
            {"id": "old", "text": "The project has a deployment region."},
            {"id": "new", "text": "Deployment region is east."},
            {"id": "unrelated", "text": "Favorite music is jazz."},
        ],
        limit=2,
    )
    assert rows == [{"id": "new"}, {"id": "old"}]
    assert all(set(row) == {"id"} for row in rows)


def test_bm25_retriever_returns_empty_for_no_token_overlap(monkeypatch):
    monkeypatch.setitem(sys.modules, "rank_bm25", types.SimpleNamespace(BM25Okapi=FakeBM25))
    rows = BM25MemoryRetriever().search(
        "unmatchedterm",
        entries=[{"id": "a", "text": "Remember the office location."}],
        limit=5,
    )
    assert rows == []


@pytest.mark.parametrize("kwargs", [
    {"k1": True}, {"k1": float("nan")}, {"b": -0.1}, {"epsilon": 1.1},
])
def test_bm25_configuration_rejects_invalid_parameters(kwargs):
    with pytest.raises(ValueError):
        BM25MemoryRetriever(**kwargs)


@pytest.mark.parametrize("entries", [
    [{"id": "bad\nid", "text": "valid text"}],
    [{"id": "valid", "text": " "}],
    [{"id": "valid", "text": "x" * 4001}],
])
def test_bm25_retriever_rejects_malformed_snapshot(entries, monkeypatch):
    monkeypatch.setitem(sys.modules, "rank_bm25", types.SimpleNamespace(BM25Okapi=FakeBM25))
    with pytest.raises(ValueError):
        BM25MemoryRetriever().search("valid query", entries=entries, limit=5)


def test_bm25_retriever_requires_optional_extra_when_used(monkeypatch):
    import builtins

    original_import = builtins.__import__

    def blocked(name, *args, **kwargs):
        if name == "rank_bm25":
            raise ImportError("not installed")
        return original_import(name, *args, **kwargs)

    monkeypatch.delitem(sys.modules, "rank_bm25", raising=False)
    monkeypatch.setattr(builtins, "__import__", blocked)
    with pytest.raises(RuntimeError, match="memory-bm25"):
        BM25MemoryRetriever().search(
            "deployment",
            entries=[{"id": "a", "text": "deployment planning"}],
            limit=5,
        )

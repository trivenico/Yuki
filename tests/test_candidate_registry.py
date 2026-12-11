"""Regression tests for immutable research candidate identity and lineage."""
from __future__ import annotations

import hashlib

import pytest

from evaluation.candidate_registry import CandidateConflict, CandidateRegistry


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def test_register_candidate_is_durable_and_idempotent(tmp_path):
    path = tmp_path / "candidates.sqlite3"
    registry = CandidateRegistry(path)
    created = registry.register(
        owner_id="owner-a", candidate_id="prompt-v1", artifact_type="prompt",
        content_digest=_digest("prompt-v1"), metadata={"purpose": "factuality"},
    )
    reopened = CandidateRegistry(path).get(owner_id="owner-a", candidate_id="prompt-v1")
    assert reopened == created
    assert CandidateRegistry.verify(reopened)
    assert CandidateRegistry(path).register(
        owner_id="owner-a", candidate_id="prompt-v1", artifact_type="prompt",
        content_digest=_digest("prompt-v1"), metadata={"purpose": "factuality"},
    ) == created


def test_candidate_id_cannot_be_rebound_to_different_content(tmp_path):
    registry = CandidateRegistry(tmp_path / "candidates.sqlite3")
    registry.register(
        owner_id="owner-a", candidate_id="candidate-1", artifact_type="prompt",
        content_digest=_digest("content-a"),
    )
    with pytest.raises(CandidateConflict):
        registry.register(
            owner_id="owner-a", candidate_id="candidate-1", artifact_type="prompt",
            content_digest=_digest("content-b"),
        )


def test_parent_must_exist_for_same_owner_and_digest_must_match(tmp_path):
    registry = CandidateRegistry(tmp_path / "candidates.sqlite3")
    with pytest.raises(CandidateConflict):
        registry.register(
            owner_id="owner-a", candidate_id="child", artifact_type="prompt",
            content_digest=_digest("child"), parent_candidate_id="parent",
            parent_content_digest=_digest("parent"),
        )
    parent = registry.register(
        owner_id="owner-a", candidate_id="parent", artifact_type="prompt",
        content_digest=_digest("parent"),
    )
    with pytest.raises(CandidateConflict):
        registry.register(
            owner_id="owner-a", candidate_id="child", artifact_type="prompt",
            content_digest=_digest("child"), parent_candidate_id="parent",
            parent_content_digest=_digest("wrong-parent"),
        )
    with pytest.raises(CandidateConflict):
        registry.register(
            owner_id="owner-b", candidate_id="child", artifact_type="prompt",
            content_digest=_digest("child"), parent_candidate_id="parent",
            parent_content_digest=parent.content_digest,
        )


def test_lineage_returns_current_candidate_then_verified_ancestors(tmp_path):
    registry = CandidateRegistry(tmp_path / "candidates.sqlite3")
    root = registry.register(
        owner_id="owner-a", candidate_id="root", artifact_type="prompt",
        content_digest=_digest("root"),
    )
    child = registry.register(
        owner_id="owner-a", candidate_id="child", artifact_type="prompt",
        content_digest=_digest("child"), parent_candidate_id=root.candidate_id,
        parent_content_digest=root.content_digest,
    )
    leaf = registry.register(
        owner_id="owner-a", candidate_id="leaf", artifact_type="prompt",
        content_digest=_digest("leaf"), parent_candidate_id=child.candidate_id,
        parent_content_digest=child.content_digest,
    )
    assert [item.candidate_id for item in registry.lineage(
        owner_id="owner-a", candidate_id=leaf.candidate_id,
    )] == ["leaf", "child", "root"]


def test_lineage_is_owner_scoped_and_bounded(tmp_path):
    registry = CandidateRegistry(tmp_path / "candidates.sqlite3")
    root = registry.register(
        owner_id="owner-a", candidate_id="root", artifact_type="prompt",
        content_digest=_digest("root"),
    )
    registry.register(
        owner_id="owner-a", candidate_id="child", artifact_type="prompt",
        content_digest=_digest("child"), parent_candidate_id="root",
        parent_content_digest=root.content_digest,
    )
    with pytest.raises(KeyError):
        registry.lineage(owner_id="owner-b", candidate_id="child")
    with pytest.raises(ValueError):
        registry.lineage(owner_id="owner-a", candidate_id="child", limit=1)


def test_metadata_and_digest_inputs_are_bounded_and_validated(tmp_path):
    registry = CandidateRegistry(tmp_path / "candidates.sqlite3")
    with pytest.raises(ValueError):
        registry.register(
            owner_id="owner-a", candidate_id="bad id", artifact_type="prompt",
            content_digest=_digest("valid"),
        )
    with pytest.raises(ValueError):
        registry.register(
            owner_id="owner-a", candidate_id="candidate", artifact_type="prompt",
            content_digest="not-a-digest",
        )
    with pytest.raises(ValueError):
        registry.register(
            owner_id="owner-a", candidate_id="candidate", artifact_type="prompt",
            content_digest=_digest("valid"), metadata={"large": "x" * 20_000},
        )

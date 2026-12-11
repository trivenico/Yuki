"""Regression tests for immutable research candidate identity and lineage."""
from __future__ import annotations

import hashlib
import sqlite3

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


def test_register_artifact_hashes_and_persists_exact_bytes(tmp_path):
    registry = CandidateRegistry(tmp_path / "artifacts.sqlite3")
    artifact = b'{"prompt":"be accurate"}'
    record = registry.register_artifact(
        owner_id="owner-a", candidate_id="artifact-v1", artifact_type="prompt",
        artifact_bytes=artifact, metadata={"format": "json"},
    )
    assert record.content_digest == _digest(artifact.decode("utf-8"))
    assert registry.has_artifact(owner_id="owner-a", candidate_id="artifact-v1")
    assert registry.get_artifact(owner_id="owner-a", candidate_id="artifact-v1") == artifact


def test_digest_only_candidate_has_no_artifact_bytes(tmp_path):
    registry = CandidateRegistry(tmp_path / "artifacts.sqlite3")
    registry.register(
        owner_id="owner-a", candidate_id="digest-only", artifact_type="prompt",
        content_digest=_digest("not stored"),
    )
    assert not registry.has_artifact(owner_id="owner-a", candidate_id="digest-only")
    with pytest.raises(KeyError):
        registry.get_artifact(owner_id="owner-a", candidate_id="digest-only")


def test_artifact_registration_is_immutable_and_rejects_different_bytes(tmp_path):
    registry = CandidateRegistry(tmp_path / "artifacts.sqlite3")
    registry.register_artifact(
        owner_id="owner-a", candidate_id="artifact-v1", artifact_type="prompt",
        artifact_bytes=b"first version",
    )
    assert registry.register_artifact(
        owner_id="owner-a", candidate_id="artifact-v1", artifact_type="prompt",
        artifact_bytes=b"first version",
    ).content_digest == _digest("first version")
    with pytest.raises(CandidateConflict):
        registry.register_artifact(
            owner_id="owner-a", candidate_id="artifact-v1", artifact_type="prompt",
            artifact_bytes=b"second version",
        )


def test_artifact_size_and_type_are_bounded(tmp_path):
    registry = CandidateRegistry(tmp_path / "artifacts.sqlite3")
    with pytest.raises(TypeError):
        registry.register_artifact(
            owner_id="owner-a", candidate_id="artifact-v1", artifact_type="prompt",
            artifact_bytes="not bytes",
        )
    with pytest.raises(ValueError):
        registry.register_artifact(
            owner_id="owner-a", candidate_id="artifact-v1", artifact_type="prompt",
            artifact_bytes=b"x" * (5 * 1024 * 1024 + 1),
        )



def test_artifact_and_candidate_identity_roll_back_together_on_storage_failure(tmp_path):
    path = tmp_path / "artifacts.sqlite3"
    registry = CandidateRegistry(path)
    with sqlite3.connect(path) as db:
        db.execute("""
            CREATE TRIGGER reject_candidate_artifact
            BEFORE INSERT ON research_candidate_artifacts
            BEGIN
                SELECT RAISE(ABORT, 'simulated artifact storage failure');
            END
        """)

    with pytest.raises(sqlite3.IntegrityError):
        registry.register_artifact(
            owner_id="owner-a", candidate_id="atomic-v1", artifact_type="prompt",
            artifact_bytes=b"must not leave a dangling candidate",
        )

    with pytest.raises(KeyError):
        registry.get(owner_id="owner-a", candidate_id="atomic-v1")

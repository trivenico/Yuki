"""Bridge the POSIX secure reader to Knowledge Core's source verifier contract.

A new reader is created for each verification. Its before/after read callbacks
resolve the live session and current source authorization; identity and digest
must exactly match the staged generation input.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Callable

from knowledge.sqlite_generation_repository import (
    KnowledgeGenerationError,
    canonical_posix_file_identity,
)


class PosixKnowledgeSourceVerifier:
    """Callable adapter for KnowledgeGenerationRepository.verify_source.

    reader_factory(workspace_id, authorize=callback) must return a fresh
    PosixSecureSourceReader-compatible context manager pinned to that workspace.
    policy_revision_resolver(workspace_id, source_id) must return the current
    policy revision from the authoritative Knowledge Core database.
    """

    def __init__(
        self,
        *,
        reader_factory: Callable[..., Any],
        authorizer: Any,
        policy_revision_resolver: Callable[[str, str], str],
    ):
        if not callable(reader_factory) or not callable(policy_revision_resolver):
            raise TypeError("reader factory and policy revision resolver are required")
        if not callable(getattr(authorizer, "authorize", None)):
            raise TypeError("FreshWorkspaceAuthorizer-compatible authorizer is required")
        self._reader_factory = reader_factory
        self._authorizer = authorizer
        self._resolve_revision = policy_revision_resolver

    @staticmethod
    def _identity(value: str) -> str:
        if not isinstance(value, str) or not 2 <= len(value) <= 512:
            raise KnowledgeGenerationError("invalid_source_file_identity")
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError) as exc:
            raise KnowledgeGenerationError("invalid_source_file_identity") from exc
        expected = {"kind", "device", "inode", "link_count", "size", "mtime_ns", "ctime_ns"}
        if not isinstance(parsed, dict) or set(parsed) != expected or parsed["kind"] != "posix-stat-v1":
            raise KnowledgeGenerationError("unsupported_source_file_identity")
        canonical = json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        if canonical != value:
            raise KnowledgeGenerationError("noncanonical_source_file_identity")
        return canonical

    def __call__(
        self,
        session_token: str,
        workspace_id: str,
        source_id: str,
        relative_path: str,
        source_file_identity: str,
        content_sha256: str,
        *,
        action: str,
    ) -> bool:
        if action not in {"knowledge:ingest", "knowledge:read"}:
            raise KnowledgeGenerationError("unsupported_source_verification_action")
        expected_identity = self._identity(source_file_identity)
        if (not isinstance(content_sha256, str) or len(content_sha256) != 64
                or any(ch not in "0123456789abcdef" for ch in content_sha256)):
            raise KnowledgeGenerationError("invalid_source_content_digest")
        observed_revision: str | None = None

        def authorize(path: str, opened_identity: Any, phase: str) -> bool:
            nonlocal observed_revision
            if path != relative_path or phase not in {"before_read", "after_read"}:
                return False
            if canonical_posix_file_identity(opened_identity) != expected_identity:
                return False
            # Resolve policy at each boundary and require one stable revision.
            # A policy update during the read forces a fresh verification attempt.
            revision = self._resolve_revision(workspace_id, source_id)
            if not isinstance(revision, str) or not revision.strip() or len(revision) > 128:
                return False
            if observed_revision is None:
                if phase != "before_read":
                    return False
                observed_revision = revision
            elif revision != observed_revision:
                return False
            context = self._authorizer.authorize(
                session_token=session_token,
                workspace_id=workspace_id,
                resource_id=source_id,
                action=action,
                policy_revision=revision,
            )
            return (
                getattr(context, "workspace_id", None) == workspace_id
                and getattr(context, "resource_id", None) == source_id
                and getattr(context, "action", None) == action
                and getattr(context, "policy_revision", None) == revision
            )

        try:
            with self._reader_factory(workspace_id, authorize=authorize) as reader:
                result = reader.read(relative_path)
        except Exception:
            return False
        if result.relative_path != relative_path:
            return False
        if canonical_posix_file_identity(result.identity) != expected_identity:
            return False
        if result.byte_count != result.identity.size:
            return False
        return (
            hashlib.sha256(result.content).hexdigest() == content_sha256
            and result.sha256 == content_sha256
        )

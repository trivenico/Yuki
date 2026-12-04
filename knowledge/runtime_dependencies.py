"""Explicit host composition for the Knowledge Core read path.

This factory does not discover workspace roots, mount topology, policy state,
or parser implementations. Those trust anchors must be supplied by the host.
"""
from __future__ import annotations

from dataclasses import dataclass
import sqlite3
from typing import Any, Callable

from core.workspace_session_authorizer import FreshWorkspaceAuthorizer
from knowledge.posix_source_reader import PosixSecureSourceReader
from knowledge.posix_source_verifier import PosixKnowledgeSourceVerifier
from knowledge.sqlite_generation_repository import KnowledgeGenerationRepository


@dataclass(frozen=True)
class KnowledgeCoreReadDependencies:
    """Composed read-path objects; the host still owns their lifecycle."""

    repository: KnowledgeGenerationRepository
    authorizer: FreshWorkspaceAuthorizer
    source_verifier: PosixKnowledgeSourceVerifier


def build_knowledge_core_read_dependencies(
    connection: sqlite3.Connection,
    *,
    resolve_session: Callable[[str], Any],
    membership_check: Callable[[str, str, str, str, str], bool],
    authorization_audit: Callable[[dict[str, Any]], None],
    workspace_root_resolver: Callable[[str], str],
    policy_revision_resolver: Callable[[str, str], str],
    verify_parsed_chunks: Callable[..., bool],
    trusted_mount_topology: bool,
    max_source_bytes: int = 16 * 1024 * 1024,
) -> KnowledgeCoreReadDependencies:
    """Compose the protected repository with fresh auth and secure source reads.

    All callbacks are host-owned trust boundaries. In particular,
    workspace_root_resolver must return a configured root for the workspace ID
    supplied by the repository, never a model-provided path. The caller must
    separately ensure the SQLite connection is private, migrated to schema v4,
    and not shared concurrently across requests.
    """
    if not isinstance(connection, sqlite3.Connection):
        raise TypeError("connection must be a sqlite3.Connection")
    if connection.in_transaction:
        raise RuntimeError("Knowledge Core connection must be idle during composition")
    callbacks = {
        "resolve_session": resolve_session,
        "membership_check": membership_check,
        "authorization_audit": authorization_audit,
        "workspace_root_resolver": workspace_root_resolver,
        "policy_revision_resolver": policy_revision_resolver,
        "verify_parsed_chunks": verify_parsed_chunks,
    }
    if any(not callable(callback) for callback in callbacks.values()):
        raise TypeError("all authoritative Knowledge Core callbacks are required")
    if trusted_mount_topology is not True:
        raise ValueError("trusted mount topology must be explicitly attested by the host")
    if isinstance(max_source_bytes, bool) or not isinstance(max_source_bytes, int):
        raise TypeError("max_source_bytes must be an integer")
    if not 1 <= max_source_bytes <= 16 * 1024 * 1024:
        raise ValueError("max_source_bytes must be between 1 and 16777216")

    authorizer = FreshWorkspaceAuthorizer(
        resolve_session=resolve_session,
        membership_check=membership_check,
        audit=authorization_audit,
    )

    def reader_factory(workspace_id: str, *, authorize):
        root = workspace_root_resolver(workspace_id)
        if not isinstance(root, str) or not root.strip():
            raise ValueError("trusted workspace root is unavailable")
        return PosixSecureSourceReader(
            root,
            authorize=authorize,
            trusted_mount_topology=trusted_mount_topology,
            max_bytes=max_source_bytes,
        )

    source_verifier = PosixKnowledgeSourceVerifier(
        reader_factory=reader_factory,
        authorizer=authorizer,
        policy_revision_resolver=policy_revision_resolver,
    )

    def authorize_repository(
        session_token: str,
        workspace_id: str,
        source_id: str,
        action: str,
        policy_revision: str,
    ):
        return authorizer.authorize(
            session_token=session_token,
            workspace_id=workspace_id,
            resource_id=source_id,
            action=action,
            policy_revision=policy_revision,
        )

    repository = KnowledgeGenerationRepository(
        connection,
        authorize=authorize_repository,
        verify_source=source_verifier,
        verify_parsed_chunks=verify_parsed_chunks,
    )
    return KnowledgeCoreReadDependencies(
        repository=repository,
        authorizer=authorizer,
        source_verifier=source_verifier,
    )

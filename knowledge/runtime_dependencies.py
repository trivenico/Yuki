"""Explicit host composition for the Knowledge Core read path.

This factory does not discover workspace roots, mount topology, policy state,
or parser implementations. Those trust anchors must be supplied by the host.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import sqlite3
from typing import Any, Callable
import uuid

from core.authorization import Principal
from core.workspace_session_authorizer import FreshWorkspaceAuthorizer
from knowledge.posix_source_reader import PosixSecureSourceReader
from knowledge.posix_source_verifier import PosixKnowledgeSourceVerifier
from knowledge.sqlite_authorization import KnowledgeAuthorizationRepository
from knowledge.sqlite_generation_repository import KnowledgeGenerationRepository


@dataclass(frozen=True)
class KnowledgeSQLiteAuthorizationCallbacks:
    """Fresh-connection callbacks backed by the Knowledge Core authorization tables."""

    membership_check: Callable[[str, str, str, str, str], bool]
    workspace_resolver: Callable[[Any], str | None]
    authorization_audit: Callable[[dict[str, Any]], None]
    policy_revision_resolver: Callable[[str, str], str]


def build_sqlite_knowledge_authorization_callbacks(
    connection_factory: Callable[[], sqlite3.Connection],
) -> KnowledgeSQLiteAuthorizationCallbacks:
    """Build current-grant, durable-audit and policy callbacks.

    connection_factory must open a new connection to the same private,
    migrated Knowledge Core database on every call. Connections are closed
    here and are never shared with the generation repository or across threads.
    """
    if not callable(connection_factory):
        raise TypeError("connection_factory must be callable")

    def with_connection(operation):
        connection = connection_factory()
        if not isinstance(connection, sqlite3.Connection):
            raise TypeError("connection_factory must return a sqlite3.Connection")
        try:
            if connection.in_transaction:
                raise RuntimeError("authorization connections must start idle")
            if connection.execute("PRAGMA user_version").fetchone()[0] != 4:
                raise RuntimeError("knowledge_schema_v4_required")
            return operation(connection)
        finally:
            connection.close()

    def workspace_resolver(principal: Any) -> str | None:
        """Resolve scope from the authenticated principal used by tool adapters."""
        try:
            # Knowledge workspace memberships represent human users. A
            # workload/service Principal must not inherit a human workspace
            # merely because its principal_id collides with a user_id.
            if isinstance(principal, Principal) and principal.kind != "human":
                return None
            # Keep user_id as a compatibility path for authenticated session
            # objects used by older local adapters; never accept a bare string.
            actor_id = getattr(principal, "principal_id", None)
            if actor_id is None:
                actor_id = getattr(principal, "user_id", None)
        except Exception:
            # Principal implementations may be lazy proxies; a broken identity
            # accessor must deny scope resolution rather than escape the guard.
            return None
        if not isinstance(actor_id, str) or not actor_id.strip():
            return None
        try:
            return with_connection(
                lambda connection: KnowledgeAuthorizationRepository(
                    connection
                ).resolve_unique_active_workspace(actor_id)
            )
        except (sqlite3.Error, RuntimeError, TypeError, ValueError):
            # Invalid actor identifiers (including NULs) are ordinary scope
            # resolution denials, not errors that should escape the adapter.
            # Database unavailability or an incompatible schema must not
            # prevent the adapter from returning a normal authorization denial.
            return None

    def membership_check(
        actor_id: str, workspace_id: str, source_id: str,
        action: str, policy_revision: str,
    ) -> bool:
        return with_connection(
            lambda connection: KnowledgeAuthorizationRepository(
                connection
            ).is_authorized(
                actor_id, workspace_id, source_id, action, policy_revision
            )
        )

    def authorization_audit(event: dict[str, Any]) -> None:
        if not isinstance(event, dict):
            raise TypeError("authorization audit event must be a dictionary")
        actor = event.get("actor_id")
        workspace = event.get("workspace_id")
        action = event.get("action")
        target = event.get("resource_id")
        outcome = event.get("outcome")
        for value, name in (
            (actor, "actor_id"), (workspace, "workspace_id"),
            (action, "action"), (target, "resource_id"),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > 256 or "\x00" in value:
                raise ValueError(f"invalid authorization audit {name}")
        if outcome not in {"allowed", "denied"}:
            raise ValueError("invalid authorization audit outcome")

        def write(connection):
            connection.execute(
                """INSERT INTO knowledge_authorization_audit
                   (event_id, actor_id, workspace_id, action, target_id, outcome, occurred_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    uuid.uuid4().hex, actor, workspace, action, target, outcome,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            connection.commit()

        with_connection(write)

    def policy_revision_resolver(workspace_id: str, source_id: str) -> str:
        def read(connection):
            row = connection.execute(
                """SELECT sc.policy_version
                   FROM knowledge_sources AS s
                   JOIN knowledge_scopes AS sc
                     ON sc.scope_id=s.scope_id AND sc.workspace_id=s.workspace_id
                   WHERE s.workspace_id=? AND s.source_id=?
                     AND s.status IN ('pending','active','stale')
                     AND sc.status='active'""",
                (workspace_id, source_id),
            ).fetchone()
            if row is None or not isinstance(row[0], str) or not row[0]:
                raise PermissionError("current knowledge policy is unavailable")
            return row[0]

        return with_connection(read)

    return KnowledgeSQLiteAuthorizationCallbacks(
        membership_check=membership_check,
        workspace_resolver=workspace_resolver,
        authorization_audit=authorization_audit,
        policy_revision_resolver=policy_revision_resolver,
    )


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
    schema_version = connection.execute("PRAGMA user_version").fetchone()[0]
    if schema_version != 4:
        raise RuntimeError("knowledge_schema_v4_required")
    foreign_keys_enabled = connection.execute("PRAGMA foreign_keys").fetchone()[0]
    if foreign_keys_enabled != 1:
        raise RuntimeError("knowledge_foreign_keys_required")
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

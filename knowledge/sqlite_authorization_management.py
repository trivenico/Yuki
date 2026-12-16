"""Authenticated management operations for Knowledge Core grants.

The transport supplies a live session token; actor identity is derived from
its authoritative session resolver. Model-supplied principals are never trusted.
Every mutation and its audit event commit in one BEGIN IMMEDIATE transaction.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import sqlite3
import uuid

from knowledge.erasure import KnowledgeErasureError, assert_owner_not_erased


class KnowledgeAuthorizationManagementError(PermissionError):
    """A management operation was invalid, unauthorized, or not auditable."""


class KnowledgeAuthorizationManager:
    def __init__(self, connection: sqlite3.Connection, *, resolve_session):
        if not isinstance(connection, sqlite3.Connection):
            raise TypeError("connection must be a sqlite3.Connection")
        if not callable(resolve_session):
            raise TypeError("live resolve_session callback is required")
        self._db = connection
        self._resolve_session = resolve_session

    def _actor(self, session_token: str) -> str:
        token = self._value(session_token, "session_token", 512)
        try:
            session = self._resolve_session(token)
            return self._value(getattr(session, "user_id", None), "authenticated user id")
        except Exception as exc:
            raise KnowledgeAuthorizationManagementError("live_management_session_required") from exc

    @staticmethod
    def _value(value: str, field: str, maximum: int = 200) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
            raise ValueError(f"{field} must be bounded non-empty text")
        return value

    @contextmanager
    def _transaction(self, *, actor: str, session_token: str, workspace: str, action: str, target: str):
        if self._db.in_transaction:
            raise KnowledgeAuthorizationManagementError("caller_transaction_not_allowed")
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield
            # Re-resolve immediately before commit to narrow the revocation
            # window between initial authentication and durable mutation.
            if self._actor(session_token) != actor:
                raise KnowledgeAuthorizationManagementError("management_session_changed")
            self._db.commit()
        except Exception:
            self._db.rollback()
            # Persist denial separately so rollback cannot erase the security event.
            try:
                self._db.execute("BEGIN IMMEDIATE")
                self._audit(actor, workspace, action, target, outcome="denied")
                self._db.commit()
            except Exception as audit_error:
                self._db.rollback()
                raise KnowledgeAuthorizationManagementError(
                    "management_denial_audit_failed"
                ) from audit_error
            raise

    def _audit(self, actor: str, workspace: str, action: str, target: str, outcome: str = "allowed"):
        self._db.execute(
            """INSERT INTO knowledge_authorization_audit
               (event_id,actor_id,workspace_id,action,target_id,outcome,occurred_at)
               VALUES (?,?,?,?,?,?,?)""",
            (uuid.uuid4().hex, actor, workspace, action, target, outcome,
             datetime.now(timezone.utc).isoformat()),
        )

    def bootstrap_workspace_owner(self, *, session_token: str, workspace_id: str, scope_id: str) -> None:
        """Create the initial owner membership, only for the scope's recorded owner."""
        actor = self._actor(session_token)
        workspace = self._value(workspace_id, "workspace_id")
        scope = self._value(scope_id, "scope_id")
        with self._transaction(actor=actor, session_token=session_token, workspace=workspace, action="membership.bootstrap_owner", target=actor):
            try:
                assert_owner_not_erased(self._db, actor)
            except KnowledgeErasureError as exc:
                raise KnowledgeAuthorizationManagementError("owner_knowledge_erased") from exc
            row = self._db.execute(
                "SELECT owner_id FROM knowledge_scopes WHERE scope_id=? AND workspace_id=? AND status='active'",
                (scope, workspace),
            ).fetchone()
            if row is None or row[0] != actor:
                raise KnowledgeAuthorizationManagementError("workspace_owner_bootstrap_denied")
            existing = self._db.execute(
                "SELECT 1 FROM knowledge_workspace_memberships WHERE workspace_id=? LIMIT 1",
                (workspace,),
            ).fetchone()
            if existing is not None:
                raise KnowledgeAuthorizationManagementError("workspace_membership_already_initialized")
            now = datetime.now(timezone.utc).isoformat()
            self._db.execute(
                "INSERT INTO knowledge_workspace_memberships VALUES (?,?,?,?,?,?)",
                (workspace, actor, "owner", "active", now, now),
            )
            self._audit(actor, workspace, "membership.bootstrap_owner", actor)

    def set_membership(self, *, session_token: str, workspace_id: str,
                       user_id: str, role: str = "member") -> None:
        actor = self._actor(session_token)
        workspace = self._value(workspace_id, "workspace_id")
        user = self._value(user_id, "user_id")
        if role not in {"admin", "member"}:
            raise ValueError("new membership role must be admin or member")
        with self._transaction(actor=actor, session_token=session_token, workspace=workspace, action="membership.set", target=user):
            assert_owner_not_erased(self._db, user)
            manager_role = self._require_manager(actor, workspace)
            if role == "admin" and manager_role != "owner":
                raise KnowledgeAuthorizationManagementError("only_owner_can_promote_admin")
            now = datetime.now(timezone.utc).isoformat()
            existing = self._db.execute(
                "SELECT role,status FROM knowledge_workspace_memberships WHERE workspace_id=? AND user_id=?",
                (workspace, user),
            ).fetchone()
            if existing and existing[0] == "owner":
                raise KnowledgeAuthorizationManagementError("workspace_owner_role_is_immutable")
            if existing and existing[0] == "admin" and manager_role != "owner":
                if role != "admin":
                    raise KnowledgeAuthorizationManagementError("only_owner_can_demote_admin")
                if existing[1] == "revoked":
                    raise KnowledgeAuthorizationManagementError("only_owner_can_restore_admin")
            self._db.execute(
                """INSERT INTO knowledge_workspace_memberships
                   (workspace_id,user_id,role,status,created_at,updated_at)
                   VALUES (?,?,?,'active',?,?)
                   ON CONFLICT(workspace_id,user_id) DO UPDATE SET
                     role=excluded.role,status='active',updated_at=excluded.updated_at""",
                (workspace, user, role, now, now),
            )
            self._audit(actor, workspace, "membership.set", user)

    def revoke_membership(self, *, session_token: str, workspace_id: str, user_id: str) -> None:
        actor = self._actor(session_token)
        workspace = self._value(workspace_id, "workspace_id")
        user = self._value(user_id, "user_id")
        with self._transaction(actor=actor, session_token=session_token, workspace=workspace, action="membership.revoke", target=user):
            manager_role = self._require_manager(actor, workspace)
            row = self._db.execute(
                "SELECT role,status FROM knowledge_workspace_memberships WHERE workspace_id=? AND user_id=?",
                (workspace, user),
            ).fetchone()
            if row is None or row[1] != "active":
                raise KnowledgeAuthorizationManagementError("active_membership_not_found")
            if row[0] == "owner":
                raise KnowledgeAuthorizationManagementError("workspace_owner_cannot_be_revoked")
            if row[0] == "admin" and manager_role != "owner":
                raise KnowledgeAuthorizationManagementError("only_owner_can_revoke_admin")
            now = datetime.now(timezone.utc).isoformat()
            self._db.execute(
                "UPDATE knowledge_workspace_memberships SET status='revoked',updated_at=? "
                "WHERE workspace_id=? AND user_id=?",
                (now, workspace, user),
            )
            self._db.execute(
                "UPDATE knowledge_source_grants SET status='revoked',updated_at=? "
                "WHERE workspace_id=? AND user_id=? AND status='active'",
                (now, workspace, user),
            )
            self._audit(actor, workspace, "membership.revoke", user)

    def set_source_grant(self, *, session_token: str, workspace_id: str, user_id: str,
                         source_id: str, action: str) -> str:
        actor = self._actor(session_token)
        workspace = self._value(workspace_id, "workspace_id")
        user = self._value(user_id, "user_id")
        source = self._value(source_id, "source_id")
        if action not in {"knowledge:read", "knowledge:ingest", "knowledge:manage"}:
            raise ValueError("unsupported knowledge action")
        with self._transaction(actor=actor, session_token=session_token, workspace=workspace, action="source_grant.set", target=f"{source}:{user}:{action}"):
            assert_owner_not_erased(self._db, user)
            self._require_manager(actor, workspace)
            member = self._db.execute(
                "SELECT 1 FROM knowledge_workspace_memberships "
                "WHERE workspace_id=? AND user_id=? AND status='active'",
                (workspace, user),
            ).fetchone()
            source_row = self._db.execute(
                """SELECT s.scope_id FROM knowledge_sources s
                   JOIN knowledge_scopes sc ON sc.scope_id=s.scope_id
                   WHERE s.source_id=? AND s.workspace_id=?
                     AND s.status IN ('pending','active','stale') AND sc.status='active'""",
                (source, workspace),
            ).fetchone()
            if member is None or source_row is None:
                raise KnowledgeAuthorizationManagementError("grant_target_not_active_in_workspace")
            now = datetime.now(timezone.utc).isoformat()
            existing = self._db.execute(
                "SELECT grant_id FROM knowledge_source_grants "
                "WHERE source_id=? AND user_id=? AND action=?",
                (source, user, action),
            ).fetchone()
            grant_id = existing[0] if existing else uuid.uuid4().hex
            self._db.execute(
                """INSERT INTO knowledge_source_grants
                   (grant_id,source_id,scope_id,workspace_id,user_id,action,status,created_at,updated_at)
                   VALUES (?,?,?,?,?,?,'active',?,?)
                   ON CONFLICT(source_id,user_id,action) DO UPDATE SET
                     status='active',updated_at=excluded.updated_at""",
                (grant_id, source, source_row[0], workspace, user, action, now, now),
            )
            self._audit(actor, workspace, "source_grant.set", f"{source}:{user}:{action}")
            return grant_id

    def revoke_source_grant(self, *, session_token: str, workspace_id: str,
                            user_id: str, source_id: str, action: str) -> None:
        actor = self._actor(session_token)
        workspace = self._value(workspace_id, "workspace_id")
        user = self._value(user_id, "user_id")
        source = self._value(source_id, "source_id")
        if action not in {"knowledge:read", "knowledge:ingest", "knowledge:manage"}:
            raise ValueError("unsupported knowledge action")
        with self._transaction(actor=actor, session_token=session_token, workspace=workspace, action="source_grant.revoke", target=f"{source}:{user}:{action}"):
            self._require_manager(actor, workspace)
            now = datetime.now(timezone.utc).isoformat()
            cursor = self._db.execute(
                """UPDATE knowledge_source_grants SET status='revoked',updated_at=?
                   WHERE workspace_id=? AND user_id=? AND source_id=? AND action=? AND status='active'""",
                (now, workspace, user, source, action),
            )
            if cursor.rowcount != 1:
                raise KnowledgeAuthorizationManagementError("active_source_grant_not_found")
            self._audit(actor, workspace, "source_grant.revoke", f"{source}:{user}:{action}")

    def _require_manager(self, actor: str, workspace: str) -> str:
        row = self._db.execute(
            """SELECT role FROM knowledge_workspace_memberships
               WHERE workspace_id=? AND user_id=? AND status='active'
                 AND role IN ('owner','admin')""",
            (workspace, actor),
        ).fetchone()
        if row is None:
            raise KnowledgeAuthorizationManagementError("workspace_management_denied")
        return row[0]

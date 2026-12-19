"""Current workspace membership and source-grant checks for Knowledge Core.

The caller owns the SQLite connection and transaction. This module is read-only:
membership/grant administration must be exposed only through an authenticated,
audited management service. A missing row, malformed input, or database error
is a denial.
"""
from __future__ import annotations

import sqlite3


class KnowledgeAuthorizationRepository:
    def __init__(self, connection: sqlite3.Connection):
        if not isinstance(connection, sqlite3.Connection):
            raise TypeError("connection must be a sqlite3.Connection")
        self._connection = connection

    @staticmethod
    def _text(value: str, name: str, maximum: int = 200) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
            raise ValueError(f"{name} must be bounded non-empty text")
        return value

    def resolve_unique_active_workspace(self, user_id: str) -> str | None:
        """Resolve one active workspace for an actor, denying zero or ambiguity.

        This is a conservative default for hosts without an explicit selected-
        workspace session claim. Multiple memberships are never resolved by
        arbitrary ordering; the host must supply an explicit trusted selection.
        """
        try:
            user = self._text(user_id, "user_id")
            rows = self._connection.execute(
                """
                SELECT workspace_id
                FROM knowledge_workspace_memberships
                WHERE user_id=? AND status='active'
                ORDER BY workspace_id
                LIMIT 2
                """,
                (user,),
            ).fetchall()
            if len(rows) != 1:
                return None
            workspace = rows[0][0]
            if not isinstance(workspace, str) or not workspace.strip():
                return None
            return workspace
        except (ValueError, sqlite3.Error, TypeError):
            return None

    def is_authorized(
        self,
        user_id: str,
        workspace_id: str,
        source_id: str,
        action: str,
        policy_revision: str,
    ) -> bool:
        """Check current active membership and exact active source grant.

        Call inside the same short-lived authorization transaction used by the
        protected operation. The caller must not cache this result across
        read/activation/retrieval boundaries.
        """
        try:
            user = self._text(user_id, "user_id")
            workspace = self._text(workspace_id, "workspace_id")
            source = self._text(source_id, "source_id")
            operation = self._text(action, "action", 64)
            revision = self._text(policy_revision, "policy_revision", 200)
            if operation not in {"knowledge:read", "knowledge:ingest", "knowledge:manage"}:
                return False
            row = self._connection.execute(
                """
                SELECT 1
                FROM knowledge_workspace_memberships AS m
                JOIN knowledge_source_grants AS g
                  ON g.workspace_id=m.workspace_id AND g.user_id=m.user_id
                JOIN knowledge_sources AS s
                  ON s.source_id=g.source_id AND s.workspace_id=g.workspace_id
                JOIN knowledge_scopes AS sc
                  ON sc.scope_id=s.scope_id AND sc.workspace_id=s.workspace_id
                WHERE m.user_id=? AND m.workspace_id=? AND m.status='active'
                  AND g.source_id=? AND g.action=? AND g.status='active'
                  AND s.status IN ('pending','active','stale')
                  AND sc.status='active' AND sc.policy_version=?
                LIMIT 1
                """,
                (user, workspace, source, operation, revision),
            ).fetchone()
            return row is not None
        except (ValueError, sqlite3.Error, TypeError):
            return False

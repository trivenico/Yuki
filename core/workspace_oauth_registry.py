"""Workspace OAuth consent, safe connection metadata, and append-only audit.

No access or refresh tokens are stored here. Consent is explicit, workspace-
scoped, and required before a connection can be registered.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import re
import secrets
import sqlite3
import time
from typing import Any, Callable

from core.sqlite_file_security import prepare_private_sqlite_path

_WORKSPACE = re.compile(r"^ws-[A-Za-z0-9_-]{20,80}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}$")
_SCOPE = re.compile(r"^[\x21\x23-\x5B\x5D-\x7E]{1,128}$")


class WorkspaceOAuthRegistryDenied(PermissionError):
    pass


class WorkspaceOAuthConsentRequired(RuntimeError):
    pass


@dataclass(frozen=True)
class WorkspaceOAuthConnection:
    workspace_id: str
    provider_id: str
    account_id: str
    scopes: tuple[str, ...]
    connected_at: int


@dataclass(frozen=True)
class WorkspaceOAuthAuditEvent:
    event_id: str
    actor_id: str
    workspace_id: str
    action: str
    provider_id: str
    account_id: str
    created_at: int


class SQLiteWorkspaceOAuthRegistry:
    """Persist consent and non-secret connection metadata under workspace scope."""

    def __init__(self, database_path: str, *, authorize: Callable,
                 clock: Callable[[], float] = time.time):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be non-empty")
        if not callable(authorize) or not callable(clock):
            raise TypeError("trusted authorization and clock callbacks are required")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._authorize = authorize
        self._clock = clock
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS workspace_oauth_consents (
                workspace_id TEXT NOT NULL, provider_id TEXT NOT NULL,
                account_id TEXT NOT NULL, scopes_json TEXT NOT NULL,
                granted_by TEXT NOT NULL, granted_at INTEGER NOT NULL,
                revoked_at INTEGER,
                PRIMARY KEY(workspace_id,provider_id,account_id)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS workspace_oauth_connections (
                workspace_id TEXT NOT NULL, provider_id TEXT NOT NULL,
                account_id TEXT NOT NULL, scopes_json TEXT NOT NULL,
                connected_at INTEGER NOT NULL,
                PRIMARY KEY(workspace_id,provider_id,account_id)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS workspace_oauth_audit (
                event_id TEXT PRIMARY KEY, actor_id TEXT NOT NULL,
                workspace_id TEXT NOT NULL, action TEXT NOT NULL,
                provider_id TEXT NOT NULL, account_id TEXT NOT NULL,
                created_at INTEGER NOT NULL
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_workspace_oauth_audit
                ON workspace_oauth_audit(workspace_id,created_at,event_id)""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS workspace_oauth_audit_no_update
                BEFORE UPDATE ON workspace_oauth_audit
                BEGIN SELECT RAISE(ABORT, 'workspace OAuth audit is immutable'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS workspace_oauth_audit_no_delete
                BEFORE DELETE ON workspace_oauth_audit
                BEGIN SELECT RAISE(ABORT, 'workspace OAuth audit is immutable'); END""")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        try:
            yield db
        finally:
            db.close()

    @staticmethod
    def _identity(value, pattern, label):
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise ValueError("invalid_" + label)
        return value

    @classmethod
    def _scopes(cls, values):
        if not isinstance(values, (list, tuple)) or len(values) > 64:
            raise ValueError("invalid_scopes")
        result = tuple(sorted(values))
        if any(not isinstance(v, str) or not _SCOPE.fullmatch(v) for v in result):
            raise ValueError("invalid_scopes")
        if len(set(result)) != len(result):
            raise ValueError("duplicate_scopes")
        return result

    def _require(self, actor: Any, action: str, workspace_id: str):
        self._identity(workspace_id, _WORKSPACE, "workspace_id")
        try:
            allowed = self._authorize(actor, action, workspace_id) is True
        except Exception:
            allowed = False
        if not allowed:
            raise WorkspaceOAuthRegistryDenied("workspace OAuth action denied")

    @classmethod
    def _actor_identity(cls, actor, actor_id):
        trusted_id = getattr(actor, "user_id", None)
        cls._identity(trusted_id, _ID, "actor_id")
        if actor_id != trusted_id:
            raise WorkspaceOAuthRegistryDenied("actor identity mismatch")
        return trusted_id

    def _audit(self, db, actor_id, workspace_id, action, provider_id, account_id, now):
        db.execute("INSERT INTO workspace_oauth_audit VALUES(?,?,?,?,?,?,?)", (
            secrets.token_urlsafe(18), actor_id, workspace_id, action,
            provider_id, account_id, now,
        ))

    def grant_consent(self, *, actor: Any, actor_id: str, workspace_id: str,
                      provider_id: str, account_id: str, scopes) -> None:
        self._require(actor, "integrations:manage", workspace_id)
        actor_id = self._actor_identity(actor, actor_id)
        provider = self._identity(provider_id, _ID, "provider_id")
        account = self._identity(account_id, _ID, "account_id")
        normalized = self._scopes(scopes)
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""INSERT INTO workspace_oauth_consents
                VALUES(?,?,?,?,?,?,NULL)
                ON CONFLICT(workspace_id,provider_id,account_id) DO UPDATE SET
                scopes_json=excluded.scopes_json, granted_by=excluded.granted_by,
                granted_at=excluded.granted_at, revoked_at=NULL""",
                (workspace_id, provider, account, json.dumps(normalized), actor_id, now))
            self._audit(db, actor_id, workspace_id, "consent.granted", provider, account, now)
            db.execute("COMMIT")

    def revoke_consent(self, *, actor: Any, actor_id: str, workspace_id: str,
                       provider_id: str, account_id: str) -> bool:
        self._require(actor, "integrations:manage", workspace_id)
        actor_id = self._actor_identity(actor, actor_id)
        provider = self._identity(provider_id, _ID, "provider_id")
        account = self._identity(account_id, _ID, "account_id")
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT revoked_at FROM workspace_oauth_consents
                WHERE workspace_id=? AND provider_id=? AND account_id=?""",
                (workspace_id, provider, account)).fetchone()
            if row is None or row["revoked_at"] is not None:
                db.execute("COMMIT")
                return False
            db.execute("""UPDATE workspace_oauth_consents SET revoked_at=?
                WHERE workspace_id=? AND provider_id=? AND account_id=? AND revoked_at IS NULL""",
                (now, workspace_id, provider, account))
            db.execute("DELETE FROM workspace_oauth_connections WHERE workspace_id=? AND provider_id=? AND account_id=?",
                       (workspace_id, provider, account))
            self._audit(db, actor_id, workspace_id, "consent.revoked", provider, account, now)
            db.execute("COMMIT")
            return True

    def register(self, *, actor: Any, actor_id: str, workspace_id: str,
                 provider_id: str, account_id: str, scopes) -> WorkspaceOAuthConnection:
        self._require(actor, "integrations:manage", workspace_id)
        actor_id = self._actor_identity(actor, actor_id)
        provider = self._identity(provider_id, _ID, "provider_id")
        account = self._identity(account_id, _ID, "account_id")
        normalized = self._scopes(scopes)
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            consent = db.execute("""SELECT scopes_json,revoked_at FROM workspace_oauth_consents
                WHERE workspace_id=? AND provider_id=? AND account_id=?""",
                (workspace_id, provider, account)).fetchone()
            if (consent is None or consent["revoked_at"] is not None
                    or not set(normalized).issubset(set(json.loads(consent["scopes_json"])))):
                db.execute("ROLLBACK")
                raise WorkspaceOAuthConsentRequired("active consent for requested scopes is required")
            db.execute("""INSERT INTO workspace_oauth_connections VALUES(?,?,?,?,?)
                ON CONFLICT(workspace_id,provider_id,account_id) DO UPDATE SET
                scopes_json=excluded.scopes_json,connected_at=excluded.connected_at""",
                (workspace_id, provider, account, json.dumps(normalized), now))
            self._audit(db, actor_id, workspace_id, "connection.registered", provider, account, now)
            db.execute("COMMIT")
        return WorkspaceOAuthConnection(workspace_id, provider, account, normalized, now)


    def has_active_consent(self, *, actor: Any, workspace_id: str,
                           provider_id: str, account_id: str, scopes) -> bool:
        """Return whether exact workspace/provider/account scope set is consented."""
        self._require(actor, "integrations:manage", workspace_id)
        provider = self._identity(provider_id, _ID, "provider_id")
        account = self._identity(account_id, _ID, "account_id")
        requested = set(self._scopes(scopes))
        with self._connect() as db:
            row = db.execute("""SELECT scopes_json,revoked_at FROM workspace_oauth_consents
                WHERE workspace_id=? AND provider_id=? AND account_id=?""",
                (workspace_id, provider, account)).fetchone()
        return bool(
            row is not None and row["revoked_at"] is None
            and requested.issubset(set(json.loads(row["scopes_json"])))
        )

    def list_for_member(self, *, actor: Any, workspace_id: str):
        self._require(actor, "integrations:read", workspace_id)
        with self._connect() as db:
            rows = db.execute("""SELECT provider_id,account_id,scopes_json,connected_at
                FROM workspace_oauth_connections WHERE workspace_id=?
                ORDER BY connected_at DESC,provider_id,account_id LIMIT 100""",
                (workspace_id,)).fetchall()
        return [WorkspaceOAuthConnection(
            workspace_id, row["provider_id"], row["account_id"],
            self._scopes(json.loads(row["scopes_json"])), row["connected_at"],
        ) for row in rows]

    def list_audit(self, *, actor: Any, workspace_id: str, limit: int = 100):
        self._require(actor, "workspace:audit:read", workspace_id)
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("invalid_limit")
        with self._connect() as db:
            rows = db.execute("""SELECT event_id,actor_id,workspace_id,action,
                provider_id,account_id,created_at FROM workspace_oauth_audit
                WHERE workspace_id=? ORDER BY created_at DESC,event_id DESC LIMIT ?""",
                (workspace_id, limit)).fetchall()
        return [WorkspaceOAuthAuditEvent(
            row["event_id"], row["actor_id"], row["workspace_id"], row["action"],
            row["provider_id"], row["account_id"], row["created_at"],
        ) for row in rows]

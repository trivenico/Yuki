"""Durable, fail-closed user-to-workspace membership mapping."""
from __future__ import annotations

import re
import secrets
import sqlite3
from pathlib import Path
from typing import Callable

from core.sqlite_file_security import prepare_private_sqlite_path

_NAME = re.compile(r"^[^\x00-\x1f\x7f]{1,120}$")
_USER = re.compile(r"^[^\x00-\x20\x7f]{1,200}$")
_WORKSPACE = re.compile(r"^ws-[A-Za-z0-9_-]{20,80}$")


class WorkspaceMembershipError(RuntimeError):
    pass


class WorkspaceMembershipDenied(PermissionError):
    pass


class WorkspaceMembershipConflict(WorkspaceMembershipError):
    pass


class SQLiteWorkspaceMembershipStore:
    """Authoritative workspace membership, revocation, and unique-owner lookup.

    The database is expected to be the existing BuiltInAuthService database.
    All mutations require a trusted application authorization callback.
    """

    def __init__(self, database_path: str, authorize: Callable):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path")
        if not callable(authorize):
            raise TypeError("trusted authorize callback is required")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._authorize = authorize
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            auth_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='auth_users'"
            ).fetchone()
            if auth_table is None:
                raise ValueError("workspace membership must share the BuiltInAuthService database")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS workspaces (
                    workspace_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('active','disabled')),
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS workspace_memberships (
                    workspace_id TEXT NOT NULL REFERENCES workspaces(workspace_id),
                    user_id TEXT NOT NULL,
                    membership_role TEXT NOT NULL CHECK(membership_role IN ('owner','admin','member')),
                    status TEXT NOT NULL CHECK(status IN ('active','revoked')),
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    revoked_at TEXT,
                    PRIMARY KEY(workspace_id,user_id)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_workspace_memberships_user_active
                ON workspace_memberships(user_id,status,workspace_id)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS workspace_membership_audit (
                    event_id TEXT PRIMARY KEY,
                    actor_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    workspace_id TEXT NOT NULL,
                    target_user_id TEXT,
                    created_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_workspace_membership_audit_workspace
                ON workspace_membership_audit(workspace_id,created_at,event_id)
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS workspace_membership_audit_no_update
                BEFORE UPDATE ON workspace_membership_audit
                BEGIN SELECT RAISE(ABORT, 'workspace audit events are immutable'); END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS workspace_membership_audit_no_delete
                BEFORE DELETE ON workspace_membership_audit
                BEGIN SELECT RAISE(ABORT, 'workspace audit events are immutable'); END
            """)

    def _connect(self):
        connection = sqlite3.connect(self.database_path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")
        return connection

    def _allowed(self, actor_id: str, action: str, workspace_id: str | None) -> bool:
        try:
            return self._authorize(actor_id, action, workspace_id) is True
        except Exception:
            return False

    @staticmethod
    def _identity(value, pattern, label):
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise ValueError(f"invalid {label}")
        return value

    def _audit(self, db, actor_id, action, workspace_id, target_user_id, created_at):
        db.execute(
            "INSERT INTO workspace_membership_audit VALUES(?,?,?,?,?,?)",
            (secrets.token_urlsafe(18), actor_id, action, workspace_id, target_user_id, created_at),
        )

    def create_workspace(self, actor_id: str, display_name: str) -> str:
        self._identity(actor_id, _USER, "actor")
        if not isinstance(display_name, str) or not _NAME.fullmatch(display_name.strip()):
            raise ValueError("invalid workspace display name")
        if not self._allowed(actor_id, "workspace:create", None):
            raise WorkspaceMembershipDenied("workspace creation is not authorized")
        workspace_id = "ws-" + secrets.token_urlsafe(24)
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            actor = db.execute(
                "SELECT 1 FROM auth_users WHERE user_id=? AND disabled=0", (actor_id,)
            ).fetchone()
            if actor is None:
                raise WorkspaceMembershipDenied("active actor account required")
            db.execute(
                "INSERT INTO workspaces VALUES(?,?,?,?,?)",
                (workspace_id, display_name.strip(), "active", actor_id, now),
            )
            db.execute(
                "INSERT INTO workspace_memberships VALUES(?,?,?,?,?,?,NULL)",
                (workspace_id, actor_id, "owner", "active", actor_id, now),
            )
            self._audit(db, actor_id, "workspace.created", workspace_id, actor_id, now)
        return workspace_id

    def add_member(self, actor_id: str, workspace_id: str, user_id: str,
                   membership_role: str = "member") -> None:
        self._identity(actor_id, _USER, "actor")
        self._identity(user_id, _USER, "user")
        self._identity(workspace_id, _WORKSPACE, "workspace")
        if membership_role not in {"admin", "member"}:
            raise ValueError("new membership role must be admin or member")
        required_action = "workspace:admins:manage" if membership_role == "admin" else "workspace:members:manage"
        if not self._allowed(actor_id, required_action, workspace_id):
            raise WorkspaceMembershipDenied("membership management is not authorized")
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            actor = db.execute(
                "SELECT 1 FROM auth_users WHERE user_id=? AND disabled=0", (actor_id,)
            ).fetchone()
            target = db.execute(
                "SELECT 1 FROM auth_users WHERE user_id=? AND disabled=0", (user_id,)
            ).fetchone()
            if actor is None or target is None:
                raise WorkspaceMembershipDenied("active actor and target accounts required")
            workspace = db.execute(
                "SELECT status FROM workspaces WHERE workspace_id=?", (workspace_id,)
            ).fetchone()
            if workspace is None or workspace["status"] != "active":
                raise WorkspaceMembershipConflict("workspace is unavailable")
            existing = db.execute(
                "SELECT status FROM workspace_memberships WHERE workspace_id=? AND user_id=?",
                (workspace_id, user_id),
            ).fetchone()
            if existing is not None and existing["status"] == "active":
                raise WorkspaceMembershipConflict("membership already active")
            if existing is not None:
                db.execute(
                    """UPDATE workspace_memberships
                       SET membership_role=?,status='active',created_by=?,created_at=?,revoked_at=NULL
                       WHERE workspace_id=? AND user_id=?""",
                    (membership_role, actor_id, now, workspace_id, user_id),
                )
            else:
                db.execute(
                    "INSERT INTO workspace_memberships VALUES(?,?,?,?,?,?,NULL)",
                    (workspace_id, user_id, membership_role, "active", actor_id, now),
                )
            self._audit(db, actor_id, "membership.granted", workspace_id, user_id, now)

    def revoke_member(self, actor_id: str, workspace_id: str, user_id: str) -> bool:
        self._identity(actor_id, _USER, "actor")
        self._identity(user_id, _USER, "user")
        self._identity(workspace_id, _WORKSPACE, "workspace")
        if not self._allowed(actor_id, "workspace:members:manage", workspace_id):
            raise WorkspaceMembershipDenied("membership management is not authorized")
        from datetime import datetime, timezone
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            actor = db.execute(
                "SELECT 1 FROM auth_users WHERE user_id=? AND disabled=0", (actor_id,)
            ).fetchone()
            if actor is None:
                raise WorkspaceMembershipDenied("active actor account required")
            row = db.execute(
                """SELECT membership_role,status FROM workspace_memberships
                   WHERE workspace_id=? AND user_id=?""", (workspace_id, user_id)
            ).fetchone()
            if row is None or row["status"] != "active":
                return False
            if row["membership_role"] == "owner":
                owners = db.execute(
                    """SELECT COUNT(*) FROM workspace_memberships
                       WHERE workspace_id=? AND membership_role='owner' AND status='active'""",
                    (workspace_id,),
                ).fetchone()[0]
                if owners <= 1:
                    raise WorkspaceMembershipConflict("cannot revoke the last active owner")
            db.execute(
                """UPDATE workspace_memberships SET status='revoked',revoked_at=?
                   WHERE workspace_id=? AND user_id=?""",
                (datetime.now(timezone.utc).isoformat(), workspace_id, user_id),
            )
            self._audit(db, actor_id, "membership.revoked", workspace_id, user_id,
                        datetime.now(timezone.utc).isoformat())
            return True

    def transfer_ownership(self, actor_id: str, workspace_id: str, new_owner_id: str) -> None:
        """Atomically transfer the sole owner role to an existing active member."""
        self._identity(actor_id, _USER, "actor")
        self._identity(new_owner_id, _USER, "new owner")
        self._identity(workspace_id, _WORKSPACE, "workspace")
        if actor_id == new_owner_id:
            raise WorkspaceMembershipConflict("new owner must be a different member")
        if not self._allowed(actor_id, "workspace:owner:transfer", workspace_id):
            raise WorkspaceMembershipDenied("ownership transfer is not authorized")
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            actor = db.execute(
                "SELECT 1 FROM auth_users WHERE user_id=? AND disabled=0", (actor_id,)
            ).fetchone()
            target = db.execute(
                "SELECT 1 FROM auth_users WHERE user_id=? AND disabled=0", (new_owner_id,)
            ).fetchone()
            if actor is None or target is None:
                raise WorkspaceMembershipDenied("active actor and target accounts required")
            workspace = db.execute(
                "SELECT status FROM workspaces WHERE workspace_id=?", (workspace_id,)
            ).fetchone()
            if workspace is None or workspace["status"] != "active":
                raise WorkspaceMembershipConflict("workspace is unavailable")
            current_owner = db.execute(
                """SELECT membership_role,status FROM workspace_memberships
                   WHERE workspace_id=? AND user_id=?""", (workspace_id, actor_id)
            ).fetchone()
            target_member = db.execute(
                """SELECT membership_role,status FROM workspace_memberships
                   WHERE workspace_id=? AND user_id=?""", (workspace_id, new_owner_id)
            ).fetchone()
            if current_owner is None or current_owner["status"] != "active" or current_owner["membership_role"] != "owner":
                raise WorkspaceMembershipDenied("active workspace owner required")
            if target_member is None or target_member["status"] != "active":
                raise WorkspaceMembershipConflict("new owner must be an active workspace member")
            db.execute(
                """UPDATE workspace_memberships SET membership_role='admin'
                   WHERE workspace_id=? AND user_id=? AND status='active'""",
                (workspace_id, actor_id),
            )
            db.execute(
                """UPDATE workspace_memberships SET membership_role='owner'
                   WHERE workspace_id=? AND user_id=? AND status='active'""",
                (workspace_id, new_owner_id),
            )
            self._audit(db, actor_id, "workspace.ownership_transferred", workspace_id, new_owner_id, now)

    def disable_workspace(self, actor_id: str, workspace_id: str) -> bool:
        self._identity(actor_id, _USER, "actor")
        self._identity(workspace_id, _WORKSPACE, "workspace")
        if not self._allowed(actor_id, "workspace:disable", workspace_id):
            raise WorkspaceMembershipDenied("workspace disable is not authorized")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            actor = db.execute(
                "SELECT 1 FROM auth_users WHERE user_id=? AND disabled=0", (actor_id,)
            ).fetchone()
            if actor is None:
                raise WorkspaceMembershipDenied("active actor account required")
            result = db.execute(
                "UPDATE workspaces SET status='disabled' WHERE workspace_id=? AND status='active'",
                (workspace_id,),
            )
            if result.rowcount == 1:
                from datetime import datetime, timezone
                self._audit(
                    db, actor_id, "workspace.disabled", workspace_id, None,
                    datetime.now(timezone.utc).isoformat(),
                )
            return result.rowcount == 1

    def resolve_unique_workspace_for_user(self, user_id: str) -> str | None:
        """Return an owner only for exactly one active membership in an active workspace."""
        if not isinstance(user_id, str) or not _USER.fullmatch(user_id):
            return None
        with self._connect() as db:
            rows = db.execute(
                """SELECT m.workspace_id
                   FROM workspace_memberships m
                   JOIN workspaces w ON w.workspace_id=m.workspace_id
                   JOIN auth_users u ON u.user_id=m.user_id AND u.disabled=0
                   WHERE m.user_id=? AND m.status='active' AND w.status='active'
                   ORDER BY m.workspace_id LIMIT 2""",
                (user_id,),
            ).fetchall()
        if len(rows) != 1:
            return None
        return rows[0]["workspace_id"]

    def resolve_workspace_for_user(self, user_id: str, workspace_id: str) -> str | None:
        """Resolve only an explicitly selected active workspace membership."""
        if not isinstance(user_id, str) or not _USER.fullmatch(user_id):
            return None
        if not isinstance(workspace_id, str) or not _WORKSPACE.fullmatch(workspace_id):
            return None
        with self._connect() as db:
            row = db.execute(
                """SELECT w.workspace_id FROM workspace_memberships m
                   JOIN workspaces w ON w.workspace_id=m.workspace_id
                   JOIN auth_users u ON u.user_id=m.user_id AND u.disabled=0
                   WHERE m.user_id=? AND m.workspace_id=?
                     AND m.status='active' AND w.status='active'""",
                (user_id, workspace_id),
            ).fetchone()
        return row["workspace_id"] if row is not None else None

    def list_active_memberships(self, actor_id: str, user_id: str) -> tuple[str, ...]:
        self._identity(actor_id, _USER, "actor")
        self._identity(user_id, _USER, "user")
        # This endpoint is self-service only. A future administrative directory
        # must use a distinct action with explicit target-scoped authorization.
        if actor_id != user_id:
            raise WorkspaceMembershipDenied("users may only list their own memberships")
        if not self._allowed(actor_id, "workspace:members:read", None):
            raise WorkspaceMembershipDenied("membership listing is not authorized")
        with self._connect() as db:
            rows = db.execute(
                """SELECT m.workspace_id FROM workspace_memberships m
                   JOIN workspaces w ON w.workspace_id=m.workspace_id
                   JOIN auth_users u ON u.user_id=m.user_id AND u.disabled=0
                   WHERE m.user_id=? AND m.status='active' AND w.status='active'
                   ORDER BY m.workspace_id""",
                (user_id,),
            ).fetchall()
        return tuple(row["workspace_id"] for row in rows)

    def list_audit_events(self, actor_id: str, workspace_id: str, limit: int = 100) -> tuple[dict, ...]:
        self._identity(actor_id, _USER, "actor")
        self._identity(workspace_id, _WORKSPACE, "workspace")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be from 1 to 200")
        if not self._allowed(actor_id, "workspace:audit:read", workspace_id):
            raise WorkspaceMembershipDenied("workspace audit is not authorized")
        with self._connect() as db:
            actor = db.execute(
                "SELECT 1 FROM auth_users WHERE user_id=? AND disabled=0", (actor_id,)
            ).fetchone()
            if actor is None:
                raise WorkspaceMembershipDenied("active actor account required")
            rows = db.execute(
                """SELECT event_id,actor_id,action,workspace_id,target_user_id,created_at
                   FROM workspace_membership_audit
                   WHERE workspace_id=? ORDER BY created_at DESC,event_id DESC LIMIT ?""",
                (workspace_id, limit),
            ).fetchall()
        return tuple(dict(row) for row in rows)

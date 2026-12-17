"""Owner-scoped, expiring capability grants for paired Yuki devices.

This store records narrow authorization decisions. It does not execute tasks,
provide an OS sandbox, or make an untrusted handler safe. Callers must supply
an explicit allowlist of capabilities backed by reviewed task handlers.
"""
from __future__ import annotations

from contextlib import closing

from datetime import datetime, timedelta, timezone
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Iterable

from core.device_pairing import DevicePairingService
from core.sqlite_file_security import prepare_private_sqlite_path

_CAPABILITY = re.compile(r"^[a-z][a-z0-9_.-]{0,95}$")
_GRANT_ID = re.compile(r"^[0-9a-f]{32}$")
_MIN_TTL_SECONDS = 60
_MAX_TTL_SECONDS = 90 * 24 * 60 * 60


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat()


class _ManagedConnection:
    """Commit or roll back explicitly, then always close the SQLite handle."""

    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self.connection

    def __exit__(self, exc_type, exc, traceback):
        try:
            if exc_type is None:
                self.connection.commit()
            else:
                self.connection.rollback()
        finally:
            self.connection.close()
        return False


class DeviceCapabilityGrantStore:
    """Persist explicit owner/device/capability grants; every lookup fails closed."""

    def __init__(
        self,
        database_path: str | Path,
        pairing: DevicePairingService,
        *,
        allowed_capabilities: Iterable[str] = (),
    ) -> None:
        if not isinstance(pairing, DevicePairingService):
            raise TypeError("pairing must be a DevicePairingService")
        self.database_path = prepare_private_sqlite_path(database_path)
        if Path(self.database_path).resolve() != Path(pairing.database_path).expanduser().resolve():
            raise ValueError("device_grants_and_pairing_must_share_database")
        capabilities = frozenset(allowed_capabilities)
        if any(not isinstance(item, str) or not _CAPABILITY.fullmatch(item) for item in capabilities):
            raise ValueError("invalid_capability_allowlist")
        if capabilities.intersection({"*", "all", "admin", "root"}):
            raise ValueError("wildcard_or_administrative_capabilities_are_forbidden")
        self.allowed_capabilities = capabilities
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS device_capability_grants (
                    grant_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    capability TEXT NOT NULL,
                    granted_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    revoked_at TEXT,
                    CHECK(capability NOT IN ('*','all','admin','root'))
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_device_capability_grants_lookup
                ON device_capability_grants(owner_id,device_id,capability,expires_at,revoked_at)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS device_capability_audit (
                    event_id TEXT PRIMARY KEY,
                    grant_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    capability TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    event_type TEXT NOT NULL CHECK(event_type IN ('grant_created','grant_revoked')),
                    occurred_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_device_capability_audit_owner
                ON device_capability_audit(owner_id,occurred_at)
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS device_capability_audit_no_update
                BEFORE UPDATE ON device_capability_audit
                BEGIN SELECT RAISE(ABORT,'capability_audit_is_append_only'); END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS device_capability_audit_no_delete
                BEFORE DELETE ON device_capability_audit
                BEGIN SELECT RAISE(ABORT,'capability_audit_is_append_only'); END
            """)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA foreign_keys=ON")
        return _ManagedConnection(db)

    def grant(
        self,
        owner_id: str,
        device_id: str,
        capability: str,
        *,
        actor_id: str,
        expires_in_seconds: int,
    ) -> dict:
        """Grant one allowlisted capability to one active device for a bounded time."""
        self._validate_identity(owner_id, "owner_id")
        self._validate_identity(device_id, "device_id")
        if actor_id != owner_id:
            raise PermissionError("owner_approval_required")
        if not isinstance(capability, str) or not _CAPABILITY.fullmatch(capability):
            raise ValueError("invalid_capability")
        if capability not in self.allowed_capabilities:
            raise PermissionError("capability_not_in_reviewed_allowlist")
        if isinstance(expires_in_seconds, bool) or not isinstance(expires_in_seconds, int):
            raise ValueError("invalid_grant_ttl")
        if not _MIN_TTL_SECONDS <= expires_in_seconds <= _MAX_TTL_SECONDS:
            raise ValueError("invalid_grant_ttl")

        now = _now()
        created = _stamp(now)
        expires = _stamp(now + timedelta(seconds=expires_in_seconds))
        grant_id = uuid.uuid4().hex
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute("""
                SELECT 1 FROM paired_devices
                WHERE owner_id=? AND device_id=? AND revoked_at IS NULL
            """, (owner_id, device_id)).fetchone()
            if active is None:
                raise PermissionError("device_not_active_or_not_owned")
            db.execute("""
                INSERT INTO device_capability_grants(
                    grant_id,owner_id,device_id,capability,granted_by,created_at,expires_at,revoked_at
                ) VALUES(?,?,?,?,?,?,?,NULL)
            """, (grant_id, owner_id, device_id, capability, actor_id, created, expires))
            self._audit(db, grant_id, owner_id, device_id, capability, actor_id, "grant_created", created)
        return {
            "grant_id": grant_id, "device_id": device_id, "capability": capability,
            "created_at": created, "expires_at": expires, "revoked_at": None,
        }

    def revoke(self, owner_id: str, grant_id: str, *, actor_id: str) -> bool:
        """Revoke only a grant belonging to the authenticated owner."""
        self._validate_identity(owner_id, "owner_id")
        if actor_id != owner_id:
            raise PermissionError("owner_approval_required")
        if not isinstance(grant_id, str) or not _GRANT_ID.fullmatch(grant_id):
            return False
        now = _stamp(_now())
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM device_capability_grants WHERE owner_id=? AND grant_id=?
            """, (owner_id, grant_id)).fetchone()
            if row is None or row["revoked_at"] is not None:
                return False
            changed = db.execute("""
                UPDATE device_capability_grants SET revoked_at=?
                WHERE owner_id=? AND grant_id=? AND revoked_at IS NULL
            """, (now, owner_id, grant_id)).rowcount
            if changed != 1:
                return False
            self._audit(
                db, grant_id, owner_id, row["device_id"], row["capability"],
                actor_id, "grant_revoked", now,
            )
        return True

    def is_authorized_in_transaction(
        self, db: sqlite3.Connection, owner_id: str, device_id: str, capability: str,
    ) -> bool:
        """Check a grant using the caller's active SQLite transaction.

        DeviceTaskQueue holds BEGIN IMMEDIATE while claiming/completing a task.
        Reusing that connection makes grant revocation and task acceptance
        serialize atomically, without a second connection waiting on itself.
        """
        try:
            self._validate_identity(owner_id, "owner_id")
            self._validate_identity(device_id, "device_id")
        except ValueError:
            return False
        if not isinstance(capability, str) or capability not in self.allowed_capabilities:
            return False
        now = _stamp(_now())
        active = db.execute("""
            SELECT 1 FROM paired_devices
            WHERE owner_id=? AND device_id=? AND revoked_at IS NULL
        """, (owner_id, device_id)).fetchone()
        if active is None:
            return False
        grant = db.execute("""
            SELECT 1 FROM device_capability_grants
            WHERE owner_id=? AND device_id=? AND capability=?
              AND revoked_at IS NULL AND expires_at>?
            LIMIT 1
        """, (owner_id, device_id, capability, now)).fetchone()
        return grant is not None

    def is_authorized(self, owner_id: str, device_id: str, capability: str) -> bool:
        """Return true only for a current grant and an active device owned by owner_id."""
        with closing(self._connect()) as db, db:
            return self.is_authorized_in_transaction(db, owner_id, device_id, capability)

    def list_grants(self, owner_id: str, *, include_revoked: bool = False) -> list[dict]:
        self._validate_identity(owner_id, "owner_id")
        query = "SELECT * FROM device_capability_grants WHERE owner_id=?"
        if not include_revoked:
            query += " AND revoked_at IS NULL"
        query += " ORDER BY created_at DESC,grant_id"
        with closing(self._connect()) as db, db:
            rows = db.execute(query, (owner_id,)).fetchall()
        return [dict(row) for row in rows]

    def audit_events(self, owner_id: str, *, limit: int = 100) -> list[dict]:
        self._validate_identity(owner_id, "owner_id")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("invalid_audit_limit")
        with closing(self._connect()) as db, db:
            rows = db.execute("""
                SELECT * FROM device_capability_audit
                WHERE owner_id=? ORDER BY occurred_at DESC,event_id DESC LIMIT ?
            """, (owner_id, limit)).fetchall()
        return [dict(row) for row in rows]

    @staticmethod
    def _audit(db, grant_id, owner_id, device_id, capability, actor_id, event_type, occurred_at):
        db.execute("""
            INSERT INTO device_capability_audit(
                event_id,grant_id,owner_id,device_id,capability,actor_id,event_type,occurred_at
            ) VALUES(?,?,?,?,?,?,?,?)
        """, (uuid.uuid4().hex, grant_id, owner_id, device_id, capability,
              actor_id, event_type, occurred_at))

    @staticmethod
    def _validate_identity(value: str, field: str) -> None:
        if not isinstance(value, str) or not value.strip() or len(value) > 128:
            raise ValueError("invalid_" + field)

"""Private SQLite revocation and one-use replay state for workload credentials.

This store is suitable for a single-host deployment only. Multi-host workers
must use a shared transactional state service implementing the same protocol.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import sqlite3
import time

from core.sqlite_file_security import prepare_private_sqlite_path


class SQLiteWorkloadCredentialState:
    """Durably track revoked and consumed credential IDs without storing tokens."""

    def __init__(self, database_path: str | Path, *, clock=time.time) -> None:
        if not callable(clock):
            raise TypeError("clock must be callable")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._clock = clock
        with self._connect() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1):
                raise RuntimeError("workload_credential_state_schema_unsupported")
            db.execute("""
                CREATE TABLE IF NOT EXISTS workload_credential_revocations (
                    issuer TEXT NOT NULL,
                    token_id TEXT NOT NULL,
                    expires_at INTEGER NOT NULL,
                    revoked_at INTEGER NOT NULL,
                    PRIMARY KEY (issuer, token_id)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS workload_credential_consumptions (
                    issuer TEXT NOT NULL,
                    token_id TEXT NOT NULL,
                    expires_at INTEGER NOT NULL,
                    consumed_at INTEGER NOT NULL,
                    PRIMARY KEY (issuer, token_id)
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_workload_credential_consumptions_expiry ON workload_credential_consumptions(expires_at)")
            if version == 0:
                db.execute("PRAGMA user_version=1")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA busy_timeout=10000")
            db.execute("PRAGMA synchronous=FULL")
            yield db
        finally:
            db.close()

    @staticmethod
    def _identity(issuer: object, token_id: object) -> tuple[str, str]:
        for value, label in ((issuer, "issuer"), (token_id, "token_id")):
            if (
                not isinstance(value, str) or not value or len(value) > 512
                or value != value.strip() or "\x00" in value
            ):
                raise ValueError(label + "_invalid")
        return issuer, token_id

    @staticmethod
    def _expiry(expires_at: object) -> int:
        if type(expires_at) is not int or expires_at <= 0:
            raise ValueError("credential_expiry_invalid")
        return expires_at

    def _now(self) -> int:
        value = self._clock()
        if type(value) not in (int, float) or value < 0:
            raise RuntimeError("credential_state_clock_invalid")
        return int(value)

    def is_revoked(self, issuer: str, token_id: str) -> bool:
        issuer, token_id = self._identity(issuer, token_id)
        now = self._now()
        with self._connect() as db:
            row = db.execute(
                "SELECT 1 FROM workload_credential_revocations "
                "WHERE issuer=? AND token_id=? AND expires_at>?",
                (issuer, token_id, now),
            ).fetchone()
        return row is not None

    def consume_once(self, issuer: str, token_id: str, expires_at: int) -> bool:
        """Atomically reject revoked/replayed credentials and consume a live ID."""
        issuer, token_id = self._identity(issuer, token_id)
        expiry = self._expiry(expires_at)
        now = self._now()
        if expiry <= now:
            return False
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            revoked = db.execute(
                "SELECT 1 FROM workload_credential_revocations "
                "WHERE issuer=? AND token_id=? AND expires_at>?",
                (issuer, token_id, now),
            ).fetchone()
            if revoked is not None:
                db.rollback()
                return False
            try:
                cursor = db.execute(
                    "INSERT INTO workload_credential_consumptions "
                    "(issuer, token_id, expires_at, consumed_at) VALUES (?, ?, ?, ?)",
                    (issuer, token_id, expiry, now),
                )
            except sqlite3.IntegrityError:
                db.rollback()
                return False
            accepted = cursor.rowcount == 1
            db.commit()
            return accepted

    def revoke(self, issuer: str, token_id: str, expires_at: int) -> bool:
        """Persist host-authorized revocation until the credential expires."""
        issuer, token_id = self._identity(issuer, token_id)
        expiry = self._expiry(expires_at)
        now = self._now()
        if expiry <= now:
            return False
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(
                "INSERT INTO workload_credential_revocations "
                "(issuer, token_id, expires_at, revoked_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(issuer, token_id) DO NOTHING",
                (issuer, token_id, expiry, now),
            )
            db.commit()
            return cursor.rowcount == 1

    def purge_expired(self, *, limit: int = 500) -> int:
        """Bounded maintenance of expired replay/revocation records."""
        if type(limit) is not int or not 1 <= limit <= 5000:
            raise ValueError("purge_limit_invalid")
        now = self._now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            consumed = db.execute(
                "DELETE FROM workload_credential_consumptions WHERE rowid IN "
                "(SELECT rowid FROM workload_credential_consumptions WHERE expires_at<=? LIMIT ?)",
                (now, limit),
            ).rowcount
            remaining = max(0, limit - consumed)
            revoked = 0
            if remaining:
                revoked = db.execute(
                    "DELETE FROM workload_credential_revocations WHERE rowid IN "
                    "(SELECT rowid FROM workload_credential_revocations WHERE expires_at<=? LIMIT ?)",
                    (now, remaining),
                ).rowcount
            db.commit()
        return consumed + revoked

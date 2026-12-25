"""SQLite registry of non-secret owner-scoped OAuth connection metadata."""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager, nullcontext
from pathlib import Path
import time
from dataclasses import dataclass

from core.owner_erasure_fence import OwnerErasureFence

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}$")
_SCOPE = re.compile(r"^[\\x21\\x23-\\x5B\\x5D-\\x7E]{1,128}$")


def _owner_write_fenced(method):
    """Serialize one owner-scoped OAuth write against the shared erasure tombstone."""
    from functools import wraps

    @wraps(method)
    def wrapped(self, *args, **kwargs):
        owner_id = kwargs.get("owner_id")
        if owner_id is None:
            raise ValueError("owner_id_required")
        with self._owner_write_guard(owner_id):
            return method(self, *args, **kwargs)

    return wrapped


def _owner_read_fenced(method):
    """Reject OAuth connection metadata reads after owner erasure begins."""
    from functools import wraps

    @wraps(method)
    def wrapped(self, *args, **kwargs):
        owner_id = kwargs.get("owner_id")
        if owner_id is None:
            raise ValueError("owner_id_required")
        with self._owner_read_guard(owner_id):
            return method(self, *args, **kwargs)

    return wrapped


@dataclass(frozen=True)
class OAuthConnectionRecord:
    provider_id: str
    account_id: str
    scopes: tuple[str, ...]
    connected_at: int
    generation: int


class SQLiteOAuthConnectionRegistry:
    """Persist connection metadata only; bearer and refresh tokens never enter here."""

    def __init__(self, database_path: str, *, clock=time.time, erasure_fence: OwnerErasureFence | None = None):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be non-empty")
        if not callable(clock):
            raise ValueError("clock must be callable")
        self.database_path = str(Path(database_path).expanduser())
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        if erasure_fence is not None and (
            not callable(getattr(erasure_fence, "owner_write_guard", None))
            or not callable(getattr(erasure_fence, "owner_read_guard", None))
            or not callable(getattr(erasure_fence, "owner_cleanup_guard", None))
        ):
            raise ValueError("erasure_fence must provide owner_read_guard, owner_write_guard and owner_cleanup_guard")
        self._erasure_fence = erasure_fence
        with self._connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS oauth_connections (
                    owner_id TEXT NOT NULL,
                    provider_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    scopes_json TEXT NOT NULL,
                    connected_at INTEGER NOT NULL,
                    generation INTEGER NOT NULL DEFAULT 1 CHECK(generation > 0),
                    PRIMARY KEY(owner_id, provider_id, account_id)
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(oauth_connections)")}
            if "generation" not in columns:
                db.execute(
                    "ALTER TABLE oauth_connections ADD COLUMN generation INTEGER NOT NULL DEFAULT 1 CHECK(generation > 0)"
                )
            db.execute("CREATE INDEX IF NOT EXISTS idx_oauth_connections_owner ON oauth_connections(owner_id, connected_at DESC)")

    @property
    def erasure_fence(self):
        """The shared owner-erasure fence configured for this registry, if any."""
        return self._erasure_fence

    def _owner_write_guard(self, owner_id):
        if self._erasure_fence is None:
            return nullcontext()
        return self._erasure_fence.owner_write_guard(owner_id=owner_id)

    def _owner_read_guard(self, owner_id):
        if self._erasure_fence is None:
            return nullcontext()
        return self._erasure_fence.owner_read_guard(owner_id=owner_id)

    def _owner_cleanup_guard(self, owner_id):
        if self._erasure_fence is None:
            return nullcontext()
        return self._erasure_fence.owner_cleanup_guard(owner_id=owner_id)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        return db

    @contextmanager
    def _connection(self):
        """Commit/rollback transaction semantics and always release the OS handle."""
        db = self._connect()
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _identifier(value, label):
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError(f"{label} is invalid")
        return value

    @staticmethod
    def _scopes(values):
        if not isinstance(values, (list, tuple)) or len(values) > 64:
            raise ValueError("scopes must be a bounded list")
        if any(not isinstance(s, str) or not _SCOPE.fullmatch(s) for s in values):
            raise ValueError("scope is invalid")
        if len(set(values)) != len(values):
            raise ValueError("duplicate scopes")
        return tuple(sorted(values))

    @staticmethod
    def _record(row):
        return OAuthConnectionRecord(
            row["provider_id"], row["account_id"],
            SQLiteOAuthConnectionRegistry._scopes(json.loads(row["scopes_json"])),
            row["connected_at"], row["generation"],
        )

    @_owner_write_fenced
    def register(self, *, owner_id, provider_id, account_id, scopes):
        owner_id = self._identifier(owner_id, "owner_id")
        provider_id = self._identifier(provider_id, "provider_id")
        account_id = self._identifier(account_id, "account_id")
        scopes = self._scopes(scopes)
        connected_at = int(self._clock())
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("""
                    INSERT INTO oauth_connections
                        (owner_id, provider_id, account_id, scopes_json, connected_at, generation)
                    VALUES(?,?,?,?,?,1)
                    ON CONFLICT(owner_id, provider_id, account_id) DO UPDATE SET
                        scopes_json=excluded.scopes_json,
                        connected_at=excluded.connected_at,
                        generation=oauth_connections.generation + 1
                """, (owner_id, provider_id, account_id, json.dumps(scopes), connected_at))
                row = db.execute("""
                    SELECT provider_id, account_id, scopes_json, connected_at, generation
                    FROM oauth_connections WHERE owner_id=? AND provider_id=? AND account_id=?
                """, (owner_id, provider_id, account_id)).fetchone()
                db.execute("COMMIT")
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        return self._record(row)

    @_owner_read_fenced
    def list_for_owner(self, *, owner_id):
        owner_id = self._identifier(owner_id, "owner_id")
        with self._connection() as db:
            rows = db.execute("""
                SELECT provider_id, account_id, scopes_json, connected_at, generation
                FROM oauth_connections WHERE owner_id=? ORDER BY connected_at DESC, provider_id, account_id
                LIMIT 100
            """, (owner_id,)).fetchall()
        return [self._record(row) for row in rows]

    @_owner_read_fenced
    def get(self, *, owner_id, provider_id, account_id):
        owner_id = self._identifier(owner_id, "owner_id")
        provider_id = self._identifier(provider_id, "provider_id")
        account_id = self._identifier(account_id, "account_id")
        with self._connection() as db:
            row = db.execute("""
                SELECT provider_id, account_id, scopes_json, connected_at, generation
                FROM oauth_connections WHERE owner_id=? AND provider_id=? AND account_id=?
            """, (owner_id, provider_id, account_id)).fetchone()
        return None if row is None else self._record(row)

    @_owner_write_fenced
    def remove(self, *, owner_id, provider_id, account_id, expected_generation=None):
        owner_id = self._identifier(owner_id, "owner_id")
        provider_id = self._identifier(provider_id, "provider_id")
        account_id = self._identifier(account_id, "account_id")
        if expected_generation is not None and (
            type(expected_generation) is not int or expected_generation < 1
        ):
            raise ValueError("expected_generation is invalid")
        with self._connection() as db:
            if expected_generation is None:
                cursor = db.execute("""
                    DELETE FROM oauth_connections WHERE owner_id=? AND provider_id=? AND account_id=?
                """, (owner_id, provider_id, account_id))
            else:
                cursor = db.execute("""
                    DELETE FROM oauth_connections
                    WHERE owner_id=? AND provider_id=? AND account_id=? AND generation=?
                """, (owner_id, provider_id, account_id, expected_generation))
            return cursor.rowcount == 1

    def delete_owner(self, *, owner_id: str) -> int:
        """Delete all local non-secret connection metadata for one owner."""
        owner = self._identifier(owner_id, "owner_id")
        with self._owner_cleanup_guard(owner):
            with self._connection() as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    cursor = db.execute(
                        "DELETE FROM oauth_connections WHERE owner_id=?",
                        (owner,),
                    )
                    deleted = cursor.rowcount
                    db.execute("COMMIT")
                    return deleted
                except Exception:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise

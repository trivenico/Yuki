"""SQLite registry of non-secret owner-scoped OAuth connection metadata."""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
import time
from dataclasses import dataclass

from core.sqlite_file_security import prepare_private_sqlite_path
from core.oauth_erasure_state import (
    assert_owner_not_erasing, begin_owner_erasure, complete_owner_erasure,
    ensure_owner_erasure_schema, owner_erasure_state, owner_key, request_key,
)

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}$")
_SCOPE = re.compile(r"^[\x21\x23-\x5B\x5D-\x7E]{1,128}$")


@dataclass(frozen=True)
class OAuthConnectionRecord:
    provider_id: str
    account_id: str
    scopes: tuple[str, ...]
    connected_at: int
    generation: int = 1


class SQLiteOAuthConnectionRegistry:
    """Persist connection metadata only; bearer and refresh tokens never enter here."""

    def __init__(self, database_path: str, *, clock=time.time):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be non-empty")
        if not callable(clock):
            raise ValueError("clock must be callable")
        self.database_path = prepare_private_sqlite_path(database_path)
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self._clock = clock
        self._work_fence_store = None
        with self._connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS oauth_connections (
                    owner_id TEXT NOT NULL,
                    provider_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    scopes_json TEXT NOT NULL,
                    connected_at INTEGER NOT NULL,
                    generation INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY(owner_id, provider_id, account_id)
                )
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(oauth_connections)")}
            if "generation" not in columns:
                db.execute("ALTER TABLE oauth_connections ADD COLUMN generation INTEGER NOT NULL DEFAULT 1")
            db.execute("CREATE INDEX IF NOT EXISTS idx_oauth_connections_owner ON oauth_connections(owner_id, connected_at DESC)")
            ensure_owner_erasure_schema(db)
            db.execute("""
                CREATE TABLE IF NOT EXISTS oauth_erasure_attempts (
                    owner_key TEXT NOT NULL,
                    provider_key TEXT NOT NULL,
                    account_key TEXT NOT NULL,
                    request_key TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN
                        ('attempting','confirmed','ambiguous','unsupported','failed')),
                    receipt_ref TEXT,
                    attempted_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(owner_key,provider_key,account_key)
                )
            """)
            journal_columns = db.execute("PRAGMA table_info(oauth_erasure_attempts)").fetchall()
            journal_expected = {
                "owner_key", "provider_key", "account_key", "request_key",
                "status", "receipt_ref", "attempted_at", "updated_at",
            }
            if {row[1] for row in journal_columns} != journal_expected:
                raise RuntimeError("oauth_revocation_journal_schema_invalid")
            journal_defs = {
                row[1]: (row[2].upper(), row[3], row[5]) for row in journal_columns
            }
            if (any(journal_defs.get(name) != ("TEXT", 1, pk)
                    for name, pk in (("owner_key", 1), ("provider_key", 2), ("account_key", 3)))
                    or any(journal_defs.get(name) != ("TEXT", 1, 0)
                           for name in ("request_key", "status", "attempted_at", "updated_at"))
                    or journal_defs.get("receipt_ref") != ("TEXT", 0, 0)):
                raise RuntimeError("oauth_revocation_journal_schema_invalid")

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

    def bind_owner_work_fence_store(self, store) -> None:
        """Bind the shared ConversationStore write fence before erasure use."""
        if not callable(getattr(store, "owner_work_write_guard", None)):
            raise ValueError("owner_work_fence_store_required")
        if self._work_fence_store is not None and self._work_fence_store is not store:
            raise ValueError("owner_work_fence_store_already_bound")
        self._work_fence_store = store

    @contextmanager
    def _owner_work_write_guard(self, owner_id: str):
        if self._work_fence_store is None:
            raise RuntimeError("owner_work_fence_store_not_bound")
        with self._work_fence_store.owner_work_write_guard(owner_id=owner_id):
            yield

    def register(self, *, owner_id, provider_id, account_id, scopes):
        owner_id = self._identifier(owner_id, "owner_id")
        provider_id = self._identifier(provider_id, "provider_id")
        account_id = self._identifier(account_id, "account_id")
        scopes = self._scopes(scopes)
        connected_at = int(self._clock())
        with self._owner_work_write_guard(owner_id):
            with self._connection() as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    assert_owner_not_erasing(db, owner_id)
                    db.execute("""
                        INSERT INTO oauth_connections(owner_id, provider_id, account_id, scopes_json, connected_at)
                        VALUES(?,?,?,?,?)
                        ON CONFLICT(owner_id, provider_id, account_id) DO UPDATE SET
                            scopes_json=excluded.scopes_json, connected_at=excluded.connected_at,
                            generation=oauth_connections.generation+1
                    """, (owner_id, provider_id, account_id, json.dumps(scopes), connected_at))
                    generation = db.execute(
                        "SELECT generation FROM oauth_connections WHERE owner_id=? AND provider_id=? AND account_id=?",
                        (owner_id, provider_id, account_id),
                    ).fetchone()[0]
                    db.execute("COMMIT")
                except Exception:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise
            return OAuthConnectionRecord(provider_id, account_id, scopes, connected_at, generation)
    
    def list_for_owner(self, *, owner_id, limit=100):
        owner_id = self._identifier(owner_id, "owner_id")
        if type(limit) is not int or not 1 <= limit <= 1001:
            raise ValueError("limit is invalid")
        with self._connection() as db:
            rows = db.execute("""
                SELECT provider_id, account_id, scopes_json, connected_at, generation
                FROM oauth_connections WHERE owner_id=? ORDER BY connected_at DESC, provider_id, account_id
                LIMIT ?
            """, (owner_id, limit)).fetchall()
        records = []
        for row in rows:
            scopes = json.loads(row["scopes_json"])
            records.append(OAuthConnectionRecord(
                row["provider_id"], row["account_id"], self._scopes(scopes),
                row["connected_at"], row["generation"]
            ))
        return records

    def get(self, *, owner_id, provider_id, account_id):
        owner_id = self._identifier(owner_id, "owner_id")
        provider_id = self._identifier(provider_id, "provider_id")
        account_id = self._identifier(account_id, "account_id")
        with self._connection() as db:
            row = db.execute("""
                SELECT provider_id, account_id, scopes_json, connected_at, generation
                FROM oauth_connections WHERE owner_id=? AND provider_id=? AND account_id=?
            """, (owner_id, provider_id, account_id)).fetchone()
        if row is None:
            return None
        return OAuthConnectionRecord(
            row["provider_id"], row["account_id"],
            self._scopes(json.loads(row["scopes_json"])), row["connected_at"],
            row["generation"]
        )

    def remove(self, *, owner_id, provider_id, account_id, expected_generation=None):
        owner_id = self._identifier(owner_id, "owner_id")
        provider_id = self._identifier(provider_id, "provider_id")
        account_id = self._identifier(account_id, "account_id")
        if expected_generation is not None and (
            type(expected_generation) is not int or expected_generation < 1
        ):
            raise ValueError("expected_generation is invalid")
        with self._owner_work_write_guard(owner_id):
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

    def delete_owner(self, *, owner_id: str, request_id: str) -> int:
        """Delete owner metadata only inside its exact in-progress erasure request."""
        owner = self._identifier(owner_id, "owner_id")
        request = request_key(request_id)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                state = owner_erasure_state(db, owner)
                if state is None or state[0] != request:
                    raise ValueError("oauth_erasure_request_not_active")
                if state[1] == "completed":
                    if db.execute(
                        "SELECT 1 FROM oauth_connections WHERE owner_id=? LIMIT 1", (owner,)
                    ).fetchone():
                        raise ValueError("oauth_connection_rows_reappeared")
                    db.execute("COMMIT")
                    return 0
                if state[1] != "in_progress":
                    raise ValueError("oauth_erasure_request_not_active")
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


    def owner_erasure_state(self, *, owner_id):
        owner = self._identifier(owner_id, "owner_id")
        with self._connection() as db:
            return owner_erasure_state(db, owner)

    def begin_owner_erasure(self, *, owner_id, request_id):
        owner = self._identifier(owner_id, "owner_id")
        request_key(request_id)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                created = begin_owner_erasure(db, owner, request_id)
                db.execute("COMMIT")
                return created
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def complete_owner_erasure(self, *, owner_id, request_id):
        owner = self._identifier(owner_id, "owner_id")
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                state = owner_erasure_state(db, owner)
                if state is None or state[0] != request_key(request_id):
                    raise ValueError("oauth_erasure_request_mismatch")
                if db.execute(
                    "SELECT 1 FROM oauth_connections WHERE owner_id=? LIMIT 1", (owner,)
                ).fetchone():
                    raise ValueError("oauth_connection_rows_remain")
                if db.execute(
                    """SELECT 1 FROM oauth_erasure_attempts
                       WHERE owner_key=? AND request_key=? AND status!='confirmed' LIMIT 1""",
                    (owner_key(owner), request_key(request_id)),
                ).fetchone():
                    raise ValueError("oauth_remote_revocation_unconfirmed")
                complete_owner_erasure(db, owner, request_id)
                db.execute("COMMIT")
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def get_erasure_attempt(self, *, owner_id, provider_id, account_id, request_id):
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        request = request_key(request_id)
        with self._connection() as db:
            row = db.execute(
                """SELECT request_key,status,receipt_ref FROM oauth_erasure_attempts
                   WHERE owner_key=? AND provider_key=? AND account_key=?""",
                (owner_key(owner), owner_key(provider), owner_key(account)),
            ).fetchone()
        if row is None:
            return None
        if row["request_key"] != request:
            raise ValueError("oauth_revocation_request_mismatch")
        return {"status": row["status"], "receipt_ref": row["receipt_ref"]}

    def begin_erasure_attempt(self, *, owner_id, provider_id, account_id, request_id):
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        request = request_key(request_id)
        now = str(int(self._clock()))
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                erasure = owner_erasure_state(db, owner)
                if erasure is None or erasure[0] != request or erasure[1] != "in_progress":
                    raise ValueError("oauth_erasure_not_in_progress")
                row = db.execute(
                    """SELECT request_key,status,receipt_ref FROM oauth_erasure_attempts
                       WHERE owner_key=? AND provider_key=? AND account_key=?""",
                    (owner_key(owner), owner_key(provider), owner_key(account)),
                ).fetchone()
                if row is not None:
                    if row["request_key"] != request:
                        raise ValueError("oauth_revocation_request_mismatch")
                    db.execute("COMMIT")
                    return {
                        "status": row["status"], "receipt_ref": row["receipt_ref"],
                        "created": False,
                    }
                db.execute(
                    """INSERT INTO oauth_erasure_attempts
                       (owner_key,provider_key,account_key,request_key,status,receipt_ref,attempted_at,updated_at)
                       VALUES (?,?,?,?, 'attempting',NULL,?,?)""",
                    (owner_key(owner), owner_key(provider), owner_key(account), request, now, now),
                )
                db.execute("COMMIT")
                return {"status": "attempting", "receipt_ref": None, "created": True}
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def finish_erasure_attempt(
        self, *, owner_id, provider_id, account_id, request_id, status, receipt_ref=None,
    ):
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        request = request_key(request_id)
        if status not in {"confirmed", "ambiguous", "unsupported", "failed"}:
            raise ValueError("oauth_revocation_status_invalid")
        if receipt_ref is not None and (
            not isinstance(receipt_ref, str) or not receipt_ref.startswith("oauth-revocation:")
            or len(receipt_ref) > 500
        ):
            raise ValueError("oauth_revocation_receipt_invalid")
        if status == "confirmed" and receipt_ref is None:
            raise ValueError("oauth_revocation_receipt_required")
        now = str(int(self._clock()))
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                erasure = owner_erasure_state(db, owner)
                if erasure is None or erasure[0] != request or erasure[1] != "in_progress":
                    raise ValueError("oauth_erasure_not_in_progress")
                row = db.execute(
                    """SELECT request_key,status,receipt_ref FROM oauth_erasure_attempts
                       WHERE owner_key=? AND provider_key=? AND account_key=?""",
                    (owner_key(owner), owner_key(provider), owner_key(account)),
                ).fetchone()
                if row is None or row["request_key"] != request:
                    raise ValueError("oauth_revocation_attempt_not_found")
                if row["status"] != "attempting":
                    if row["status"] == status and row["receipt_ref"] == receipt_ref:
                        db.execute("COMMIT")
                        return
                    raise ValueError("oauth_revocation_attempt_already_final")
                db.execute(
                    """UPDATE oauth_erasure_attempts SET status=?,receipt_ref=?,updated_at=?
                       WHERE owner_key=? AND provider_key=? AND account_key=? AND request_key=?""",
                    (status, receipt_ref, now, owner_key(owner), owner_key(provider),
                     owner_key(account), request),
                )
                db.execute("COMMIT")
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise


    def count_confirmed_erasure_attempts(self, *, owner_id, request_id):
        owner = self._identifier(owner_id, "owner_id")
        request = request_key(request_id)
        with self._connection() as db:
            return db.execute(
                """SELECT COUNT(*) FROM oauth_erasure_attempts
                   WHERE owner_key=? AND request_key=? AND status='confirmed'""",
                (owner_key(owner), request),
            ).fetchone()[0]

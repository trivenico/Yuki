"""SQLite registry of non-secret owner-scoped OAuth connection metadata."""
from __future__ import annotations

import json
import re
import sqlite3
import secrets
from contextlib import contextmanager
from pathlib import Path
import time

from core.sqlite_file_security import prepare_private_sqlite_path
from dataclasses import dataclass

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}$")
_SCOPE = re.compile(r"^[\x21\x23-\x5B\x5D-\x7E]{1,128}$")


@dataclass(frozen=True)
class OAuthConnectionRecord:
    provider_id: str
    account_id: str
    scopes: tuple[str, ...]
    connected_at: int
    generation: int = 1
    credential_generation: str | None = None


class SQLiteOAuthConnectionRegistry:
    """Persist connection metadata only; bearer and refresh tokens never enter here."""

    def __init__(self, database_path: str, *, clock=time.time):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be non-empty")
        if not callable(clock):
            raise ValueError("clock must be callable")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._clock = clock
        self._enable_wal()
        with self._connection() as db:
            # Acquire the writer lock before any DDL. This serializes first-start
            # table creation, schema inspection, and ALTER TABLE across processes.
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS oauth_connections (
                        owner_id TEXT NOT NULL,
                        provider_id TEXT NOT NULL,
                        account_id TEXT NOT NULL,
                        scopes_json TEXT NOT NULL,
                        connected_at INTEGER NOT NULL,
                        generation INTEGER NOT NULL DEFAULT 1,
                        credential_generation TEXT,
                        disconnect_claim TEXT,
                        PRIMARY KEY(owner_id, provider_id, account_id)
                    )
                """)
                columns = {row["name"] for row in db.execute("PRAGMA table_info(oauth_connections)")}
                if "generation" not in columns:
                    db.execute("ALTER TABLE oauth_connections ADD COLUMN generation INTEGER NOT NULL DEFAULT 1")
                if "credential_generation" not in columns:
                    db.execute("ALTER TABLE oauth_connections ADD COLUMN credential_generation TEXT")
                if "disconnect_claim" not in columns:
                    db.execute("ALTER TABLE oauth_connections ADD COLUMN disconnect_claim TEXT")
                db.execute("CREATE INDEX IF NOT EXISTS idx_oauth_connections_owner ON oauth_connections(owner_id, connected_at DESC)")
                db.execute("COMMIT")
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def _enable_wal(self):
        """Enable WAL with bounded retry for concurrent first-start processes."""
        deadline = time.monotonic() + 15.0
        delay = 0.01
        while True:
            try:
                with self._connection() as db:
                    mode = db.execute("PRAGMA journal_mode=WAL").fetchone()
                    if not mode or str(mode[0]).lower() != "wal":
                        raise sqlite3.OperationalError("could not enable WAL mode")
                return
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or time.monotonic() >= deadline:
                    raise
                time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
                delay = min(delay * 2, 0.25)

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

    def register(self, *, owner_id, provider_id, account_id, scopes, credential_generation=None):
        owner_id = self._identifier(owner_id, "owner_id")
        provider_id = self._identifier(provider_id, "provider_id")
        account_id = self._identifier(account_id, "account_id")
        scopes = self._scopes(scopes)
        if credential_generation is not None and (not isinstance(credential_generation, str) or not re.fullmatch(r"[0-9a-f]{64}", credential_generation)):
            raise ValueError("credential_generation is invalid")
        connected_at = int(self._clock())
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                INSERT INTO oauth_connections(
                    owner_id, provider_id, account_id, scopes_json, connected_at,
                    generation, credential_generation, disconnect_claim
                ) VALUES(?,?,?,?,?,1,?,NULL)
                ON CONFLICT(owner_id, provider_id, account_id) DO UPDATE SET
                    scopes_json=excluded.scopes_json, connected_at=excluded.connected_at,
                    generation=oauth_connections.generation+1,
                    credential_generation=COALESCE(excluded.credential_generation, oauth_connections.credential_generation),
                    disconnect_claim=CASE
                        WHEN excluded.credential_generation IS NOT NULL
                         AND excluded.credential_generation != oauth_connections.credential_generation
                        THEN NULL ELSE oauth_connections.disconnect_claim END
            """, (owner_id, provider_id, account_id, json.dumps(scopes),
                  connected_at, credential_generation))
            row = db.execute(
                "SELECT generation, credential_generation FROM oauth_connections WHERE owner_id=? AND provider_id=? AND account_id=?",
                (owner_id, provider_id, account_id),
            ).fetchone()
        return OAuthConnectionRecord(
            provider_id, account_id, scopes, connected_at,
            row["generation"], row["credential_generation"],
        )

    def claim_disconnect(self, *, owner_id, provider_id, account_id,
                         expected_generation, expected_credential_generation):
        """Atomically reserve the exact registry generation before revocation."""
        owner_id = self._identifier(owner_id, "owner_id")
        provider_id = self._identifier(provider_id, "provider_id")
        account_id = self._identifier(account_id, "account_id")
        if type(expected_generation) is not int or expected_generation < 1:
            raise ValueError("expected_generation is invalid")
        if (not isinstance(expected_credential_generation, str)
                or not re.fullmatch(r"[0-9a-f]{64}", expected_credential_generation)):
            raise ValueError("expected_credential_generation is invalid")
        claim = secrets.token_hex(32)
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute("""
                UPDATE oauth_connections SET disconnect_claim=?
                WHERE owner_id=? AND provider_id=? AND account_id=?
                  AND generation=? AND credential_generation=?
                  AND disconnect_claim IS NULL
            """, (claim, owner_id, provider_id, account_id, expected_generation,
                  expected_credential_generation))
            db.execute("COMMIT")
        return claim if cursor.rowcount == 1 else None

    def release_disconnect_claim(self, *, owner_id, provider_id, account_id, claim):
        """Release only the caller's claim; a newer registration clears old claims."""
        owner_id = self._identifier(owner_id, "owner_id")
        provider_id = self._identifier(provider_id, "provider_id")
        account_id = self._identifier(account_id, "account_id")
        if not isinstance(claim, str) or not re.fullmatch(r"[0-9a-f]{64}", claim):
            raise ValueError("disconnect_claim is invalid")
        with self._connection() as db:
            cursor = db.execute("""
                UPDATE oauth_connections SET disconnect_claim=NULL
                WHERE owner_id=? AND provider_id=? AND account_id=? AND disconnect_claim=?
            """, (owner_id, provider_id, account_id, claim))
            return cursor.rowcount == 1

    def complete_disconnect_claim(self, *, owner_id, provider_id, account_id, claim):
        """Delete only the exact row reserved by this disconnect operation."""
        owner_id = self._identifier(owner_id, "owner_id")
        provider_id = self._identifier(provider_id, "provider_id")
        account_id = self._identifier(account_id, "account_id")
        if not isinstance(claim, str) or not re.fullmatch(r"[0-9a-f]{64}", claim):
            raise ValueError("disconnect_claim is invalid")
        with self._connection() as db:
            cursor = db.execute("""
                DELETE FROM oauth_connections
                WHERE owner_id=? AND provider_id=? AND account_id=? AND disconnect_claim=?
            """, (owner_id, provider_id, account_id, claim))
            return cursor.rowcount == 1

    def list_for_owner(self, *, owner_id):
        owner_id = self._identifier(owner_id, "owner_id")
        with self._connection() as db:
            rows = db.execute("""
                SELECT provider_id, account_id, scopes_json, connected_at, generation, credential_generation
                FROM oauth_connections WHERE owner_id=? ORDER BY connected_at DESC, provider_id, account_id
                LIMIT 100
            """, (owner_id,)).fetchall()
        records = []
        for row in rows:
            scopes = json.loads(row["scopes_json"])
            records.append(OAuthConnectionRecord(
                row["provider_id"], row["account_id"], self._scopes(scopes), row["connected_at"], row["generation"], row["credential_generation"]
            ))
        return records

    def get(self, *, owner_id, provider_id, account_id):
        owner_id = self._identifier(owner_id, "owner_id")
        provider_id = self._identifier(provider_id, "provider_id")
        account_id = self._identifier(account_id, "account_id")
        with self._connection() as db:
            row = db.execute("""
                SELECT provider_id, account_id, scopes_json, connected_at, generation, credential_generation
                FROM oauth_connections WHERE owner_id=? AND provider_id=? AND account_id=?
            """, (owner_id, provider_id, account_id)).fetchone()
        if row is None:
            return None
        return OAuthConnectionRecord(
            row["provider_id"], row["account_id"],
            self._scopes(json.loads(row["scopes_json"])), row["connected_at"], row["generation"], row["credential_generation"]
        )

    def remove(self, *, owner_id, provider_id, account_id, expected_generation=None):
        owner_id = self._identifier(owner_id, "owner_id")
        provider_id = self._identifier(provider_id, "provider_id")
        account_id = self._identifier(account_id, "account_id")
        with self._connection() as db:
            if expected_generation is None:
                cursor = db.execute("""
                    DELETE FROM oauth_connections WHERE owner_id=? AND provider_id=? AND account_id=?
                """, (owner_id, provider_id, account_id))
            else:
                if type(expected_generation) is not int or expected_generation < 1:
                    raise ValueError("expected_generation is invalid")
                cursor = db.execute("""
                    DELETE FROM oauth_connections
                    WHERE owner_id=? AND provider_id=? AND account_id=? AND generation=?
                """, (owner_id, provider_id, account_id, expected_generation))
            return cursor.rowcount == 1

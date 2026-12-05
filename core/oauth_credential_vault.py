"""Encrypted, owner-scoped OAuth credential storage.

Cryptography and key custody are deliberately delegated to a trusted host-provided
AEAD cipher. This module never accepts raw keys and never falls back to plaintext.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
import hmac
import json
from pathlib import Path

from core.sqlite_file_security import prepare_private_sqlite_path
import re
import secrets
import sqlite3
import time
from typing import Callable, Protocol


class OAuthCredentialError(ValueError):
    """Stable, non-sensitive credential vault failure."""


class CredentialCipher(Protocol):
    """Host-managed authenticated encryption with versioned key identifiers."""

    def encrypt(self, plaintext: bytes, *, associated_data: bytes) -> tuple[str, bytes]: ...
    def decrypt(self, key_id: str, ciphertext: bytes, *, associated_data: bytes) -> bytes: ...


@dataclass(frozen=True)
class StoredOAuthCredential:
    owner_id: str
    provider_id: str
    account_id: str
    access_token: str = field(repr=False)
    expires_at: int
    scopes: tuple[str, ...]
    version: int
    connected_at: int
    credential_generation: str
    refresh_token: str | None = field(default=None, repr=False)
    refresh_state: str = "ready"


_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}$")
_TOKEN = re.compile(r"^[A-Za-z0-9._~+/-]{1,8192}={0,}$")
_SCOPE = re.compile(r"^[\x21\x23-\x5B\x5D-\x7E]{1,128}$")


class SQLiteOAuthCredentialVault:
    """SQLite metadata plus host-AEAD encrypted token values.

    The HMAC key is a separate host-managed secret used only for refresh-token
    compare-and-swap fingerprints. It must be stable across restarts and distinct
    from the AEAD key. Cipher implementations must bind associated_data as AEAD AAD.
    """

    def __init__(
        self,
        database_path: str,
        *,
        cipher: CredentialCipher,
        hmac_key: bytes,
        clock: Callable[[], float] = time.time,
    ):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path")
        if not callable(getattr(cipher, "encrypt", None)) or not callable(getattr(cipher, "decrypt", None)):
            raise ValueError("a trusted authenticated-encryption cipher is required")
        if not isinstance(hmac_key, bytes) or len(hmac_key) < 32:
            raise ValueError("hmac_key must contain at least 32 bytes")
        if not callable(clock):
            raise ValueError("clock must be callable")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._cipher = cipher
        self._hmac_key = bytes(hmac_key)
        self._clock = clock
        self._enable_wal()
        with self._connect() as db:
            # Take the write lock before table creation and all schema migration
            # work so simultaneous first-start workers cannot race on DDL.
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute("""CREATE TABLE IF NOT EXISTS oauth_credentials (
                    owner_id TEXT NOT NULL,
                    provider_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    access_key_id TEXT NOT NULL,
                    access_ciphertext BLOB NOT NULL,
                    refresh_key_id TEXT,
                    refresh_ciphertext BLOB,
                    refresh_digest TEXT,
                    expires_at INTEGER NOT NULL,
                    scopes_json TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version > 0),
                    connected_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    credential_generation TEXT,
                    refresh_state TEXT NOT NULL DEFAULT 'ready' CHECK(refresh_state IN ('ready','in_progress','uncertain')),
                    PRIMARY KEY(owner_id, provider_id, account_id)
                )""")
                columns = {row[1] for row in db.execute("PRAGMA table_info(oauth_credentials)")}
                if "credential_generation" not in columns:
                    db.execute("ALTER TABLE oauth_credentials ADD COLUMN credential_generation TEXT")
                if "refresh_state" not in columns:
                    db.execute("ALTER TABLE oauth_credentials ADD COLUMN refresh_state TEXT NOT NULL DEFAULT 'ready' CHECK(refresh_state IN ('ready','in_progress','uncertain'))")
                legacy = db.execute(
                    "SELECT owner_id, provider_id, account_id FROM oauth_credentials WHERE credential_generation IS NULL"
                ).fetchall()
                for owner, provider, account in legacy:
                    db.execute(
                        "UPDATE oauth_credentials SET credential_generation=? WHERE owner_id=? AND provider_id=? AND account_id=?",
                        (secrets.token_hex(32), owner, provider, account),
                    )
                db.execute("""CREATE TABLE IF NOT EXISTS oauth_disconnect_operations (
                    operation_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    provider_id TEXT NOT NULL,
                    account_id TEXT NOT NULL,
                    credential_generation TEXT NOT NULL,
                    credential_version INTEGER NOT NULL CHECK(credential_version > 0),
                    state TEXT NOT NULL CHECK(state IN ('pending','outcome_unknown','remote_result_recorded','local_deleted')),
                    remote_outcome TEXT NOT NULL CHECK(remote_outcome IN ('not_attempted','unknown','succeeded','rejected')),
                    resolution_reference TEXT,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                )""")
                operation_columns = {
                    row[1] for row in db.execute("PRAGMA table_info(oauth_disconnect_operations)")
                }
                if "resolution_reference" not in operation_columns:
                    db.execute("ALTER TABLE oauth_disconnect_operations ADD COLUMN resolution_reference TEXT")
                db.execute("DROP INDEX IF EXISTS idx_oauth_disconnect_one_unresolved")
                db.execute("""CREATE UNIQUE INDEX idx_oauth_disconnect_one_unresolved
                    ON oauth_disconnect_operations(owner_id,provider_id,account_id)
                    WHERE state <> 'local_deleted' OR remote_outcome='unknown'""")
                db.execute("CREATE INDEX IF NOT EXISTS idx_oauth_credentials_owner ON oauth_credentials(owner_id, provider_id)")
                db.execute("COMMIT")
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def _enable_wal(self):
        """Enable WAL with bounded retry while other workers initialize the vault."""
        deadline = time.monotonic() + 15.0
        delay = 0.01
        while True:
            try:
                with self._connect() as db:
                    mode = db.execute("PRAGMA journal_mode=WAL").fetchone()
                    if not mode or str(mode[0]).lower() != "wal":
                        raise sqlite3.OperationalError("could not enable WAL mode")
                return
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or time.monotonic() >= deadline:
                    raise
                time.sleep(min(delay, max(0.0, deadline - time.monotonic())))
                delay = min(delay * 2, 0.25)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        try:
            db.execute("PRAGMA busy_timeout=5000")
            yield db
        finally:
            db.close()

    @staticmethod
    def _identifier(value: str, label: str) -> str:
        if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
            raise OAuthCredentialError("invalid_" + label)
        return value

    @staticmethod
    def _token(value: str | None, label: str, *, required: bool) -> str | None:
        if value is None and not required:
            return None
        if not isinstance(value, str) or not _TOKEN.fullmatch(value):
            raise OAuthCredentialError("invalid_" + label)
        return value

    @staticmethod
    def _scopes(values) -> tuple[str, ...]:
        if not isinstance(values, (tuple, list)) or len(values) > 64:
            raise OAuthCredentialError("invalid_scopes")
        scopes = tuple(values)
        if any(not isinstance(s, str) or not _SCOPE.fullmatch(s) for s in scopes):
            raise OAuthCredentialError("invalid_scopes")
        if len(set(scopes)) != len(scopes):
            raise OAuthCredentialError("duplicate_scopes")
        return tuple(sorted(scopes))

    @staticmethod
    def _aad(owner: str, provider: str, account: str, token_kind: str) -> bytes:
        return json.dumps(
            [1, owner, provider, account, token_kind],
            ensure_ascii=True, separators=(",", ":"),
        ).encode("ascii")

    def _encrypt(self, token: str, aad: bytes) -> tuple[str, bytes]:
        try:
            key_id, ciphertext = self._cipher.encrypt(token.encode("utf-8"), associated_data=aad)
        except Exception:
            raise OAuthCredentialError("credential_encryption_failed") from None
        if not isinstance(key_id, str) or not _IDENTIFIER.fullmatch(key_id):
            raise OAuthCredentialError("invalid_encryption_key_id")
        if not isinstance(ciphertext, bytes) or not 16 <= len(ciphertext) <= 16384:
            raise OAuthCredentialError("invalid_encrypted_credential")
        return key_id, ciphertext

    def _decrypt(self, key_id: str, ciphertext: bytes, aad: bytes, label: str) -> str:
        try:
            value = self._cipher.decrypt(key_id, bytes(ciphertext), associated_data=aad)
            token = value.decode("utf-8")
        except Exception:
            raise OAuthCredentialError(label + "_decryption_failed") from None
        if not _TOKEN.fullmatch(token):
            raise OAuthCredentialError("invalid_decrypted_" + label)
        return token

    def _refresh_digest(self, token: str | None) -> str | None:
        if token is None:
            return None
        return hmac.new(self._hmac_key, b"oauth-refresh\\0" + token.encode("ascii"), hashlib.sha256).hexdigest()

    def store(
        self, *, owner_id: str, provider_id: str, account_id: str,
        access_token: str, refresh_token: str | None, expires_at: int,
        scopes, credential_generation: str | None = None,
    ) -> int:
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        access = self._token(access_token, "access_token", required=True)
        refresh = self._token(refresh_token, "refresh_token", required=False)
        if type(expires_at) is not int or not int(self._clock()) < expires_at <= int(self._clock()) + 31_536_000:
            raise OAuthCredentialError("invalid_token_expiry")
        normalized_scopes = self._scopes(scopes)
        generation = secrets.token_hex(32) if credential_generation is None else credential_generation
        if not isinstance(generation, str) or not re.fullmatch(r"[0-9a-f]{64}", generation):
            raise OAuthCredentialError("invalid_credential_generation")
        access_key, access_cipher = self._encrypt(access, self._aad(owner, provider, account, "access"))
        refresh_key, refresh_cipher = (None, None)
        if refresh is not None:
            refresh_key, refresh_cipher = self._encrypt(refresh, self._aad(owner, provider, account, "refresh"))
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                active = db.execute("""SELECT 1 FROM oauth_disconnect_operations
                    WHERE owner_id=? AND provider_id=? AND account_id=? AND (state <> 'local_deleted' OR remote_outcome='unknown')""",
                    (owner, provider, account)).fetchone()
                if active:
                    raise OAuthCredentialError("disconnect_operation_unresolved")
                row = db.execute(
                    "SELECT version FROM oauth_credentials WHERE owner_id=? AND provider_id=? AND account_id=?",
                    (owner, provider, account),
                ).fetchone()
                if row:
                    raise OAuthCredentialError("credential_already_exists")
                db.execute("""INSERT INTO oauth_credentials
                    (owner_id,provider_id,account_id,access_key_id,access_ciphertext,
                     refresh_key_id,refresh_ciphertext,refresh_digest,expires_at,scopes_json,
                     version,connected_at,updated_at,credential_generation)
                    VALUES (?,?,?,?,?,?,?,?,?,?,1,?,?,?)""",
                    (owner, provider, account, access_key, sqlite3.Binary(access_cipher),
                     refresh_key, sqlite3.Binary(refresh_cipher) if refresh_cipher else None,
                     self._refresh_digest(refresh), expires_at,
                     json.dumps(normalized_scopes, separators=(",", ":")), now, now, generation))
                db.execute("COMMIT")
                return 1
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def replace_uncertain(
        self, *, owner_id: str, provider_id: str, account_id: str,
        expected_version: int, expected_credential_generation: str,
        access_token: str, refresh_token: str | None, expires_at: int,
        scopes, credential_generation: str,
    ) -> int:
        """Replace only the exact grant fenced in an uncertain refresh state.

        This is the explicit recovery path for a user completing a fresh OAuth
        authorization after an ambiguous refresh. Healthy and in-progress grants
        remain protected by the normal duplicate-store and refresh-state rules.
        """
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        if type(expected_version) is not int or expected_version < 1:
            raise OAuthCredentialError("invalid_expected_version")
        if not isinstance(expected_credential_generation, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_credential_generation):
            raise OAuthCredentialError("invalid_credential_generation")
        if not isinstance(credential_generation, str) or not re.fullmatch(r"[0-9a-f]{64}", credential_generation):
            raise OAuthCredentialError("invalid_credential_generation")
        if hmac.compare_digest(expected_credential_generation, credential_generation):
            raise OAuthCredentialError("credential_generation_must_change")
        access = self._token(access_token, "access_token", required=True)
        refresh = self._token(refresh_token, "refresh_token", required=False)
        if type(expires_at) is not int or not int(self._clock()) < expires_at <= int(self._clock()) + 31_536_000:
            raise OAuthCredentialError("invalid_token_expiry")
        normalized_scopes = self._scopes(scopes)
        access_key, access_cipher = self._encrypt(access, self._aad(owner, provider, account, "access"))
        refresh_key, refresh_cipher = (None, None)
        if refresh is not None:
            refresh_key, refresh_cipher = self._encrypt(refresh, self._aad(owner, provider, account, "refresh"))
        now = int(self._clock())
        next_version = expected_version + 1
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                active = db.execute("""SELECT 1 FROM oauth_disconnect_operations
                    WHERE owner_id=? AND provider_id=? AND account_id=? AND (state <> 'local_deleted' OR remote_outcome='unknown')""",
                    (owner, provider, account)).fetchone()
                if active:
                    raise OAuthCredentialError("disconnect_operation_unresolved")
                cursor = db.execute("""UPDATE oauth_credentials SET
                    access_key_id=?,access_ciphertext=?,refresh_key_id=?,refresh_ciphertext=?,
                    refresh_digest=?,expires_at=?,scopes_json=?,version=?,connected_at=?,
                    updated_at=?,credential_generation=?,refresh_state='ready'
                    WHERE owner_id=? AND provider_id=? AND account_id=? AND version=?
                      AND credential_generation=? AND refresh_state='uncertain'""",
                    (access_key, sqlite3.Binary(access_cipher), refresh_key,
                     sqlite3.Binary(refresh_cipher) if refresh_cipher else None,
                     self._refresh_digest(refresh), expires_at,
                     json.dumps(normalized_scopes, separators=(",", ":")),
                     next_version, now, now, credential_generation,
                     owner, provider, account, expected_version,
                     expected_credential_generation))
                if cursor.rowcount != 1:
                    raise OAuthCredentialError("stale_uncertain_credential")
                db.execute("COMMIT")
                return next_version
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def _stored_credential(self, owner: str, provider: str, account: str, row) -> StoredOAuthCredential:
        access = self._decrypt(row[0], row[1], self._aad(owner, provider, account, "access"), "access_token")
        refresh = None
        if row[2] is not None and row[3] is not None:
            refresh = self._decrypt(row[2], row[3], self._aad(owner, provider, account, "refresh"), "refresh_token")
        try:
            scopes = self._scopes(json.loads(row[5]))
        except (TypeError, ValueError):
            raise OAuthCredentialError("invalid_stored_scopes") from None
        return StoredOAuthCredential(
            owner_id=owner, provider_id=provider, account_id=account,
            access_token=access, expires_at=row[4], scopes=scopes,
            version=row[6], connected_at=row[7], refresh_token=refresh,
            credential_generation=row[8], refresh_state=row[9],
        )

    def get(self, *, owner_id: str, provider_id: str, account_id: str) -> StoredOAuthCredential | None:
        """Return a usable grant only when no unresolved disconnect is active."""
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        with self._connect() as db:
            db.execute("BEGIN")
            try:
                active = db.execute("""SELECT 1 FROM oauth_disconnect_operations
                    WHERE owner_id=? AND provider_id=? AND account_id=?
                      AND (state <> 'local_deleted' OR remote_outcome='unknown')""",
                    (owner, provider, account)).fetchone()
                if active:
                    db.execute("COMMIT")
                    return None
                row = db.execute("""SELECT access_key_id,access_ciphertext,refresh_key_id,
                    refresh_ciphertext,expires_at,scopes_json,version,connected_at,credential_generation,refresh_state
                    FROM oauth_credentials WHERE owner_id=? AND provider_id=? AND account_id=?""",
                    (owner, provider, account)).fetchone()
                db.execute("COMMIT")
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        if row is None:
            return None
        return self._stored_credential(owner, provider, account, row)

    def get_for_disconnect(self, *, owner_id: str, provider_id: str, account_id: str,
                            expected_version: int, credential_generation: str) -> StoredOAuthCredential | None:
        """Read token material only for the exact persisted disconnect operation."""
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        if type(expected_version) is not int or expected_version < 1:
            raise OAuthCredentialError("invalid_expected_version")
        if not isinstance(credential_generation, str) or not re.fullmatch(r"[0-9a-f]{64}", credential_generation):
            raise OAuthCredentialError("invalid_credential_generation")
        with self._connect() as db:
            db.execute("BEGIN")
            try:
                operation = db.execute("""SELECT 1 FROM oauth_disconnect_operations
                    WHERE owner_id=? AND provider_id=? AND account_id=?
                      AND credential_version=? AND credential_generation=?
                      AND state IN ('pending','outcome_unknown','remote_result_recorded')""",
                    (owner, provider, account, expected_version, credential_generation)).fetchone()
                if operation is None:
                    db.execute("COMMIT")
                    return None
                row = db.execute("""SELECT access_key_id,access_ciphertext,refresh_key_id,
                    refresh_ciphertext,expires_at,scopes_json,version,connected_at,credential_generation,refresh_state
                    FROM oauth_credentials WHERE owner_id=? AND provider_id=? AND account_id=?
                      AND version=? AND credential_generation=?""",
                    (owner, provider, account, expected_version, credential_generation)).fetchone()
                db.execute("COMMIT")
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        if row is None:
            return None
        return self._stored_credential(owner, provider, account, row)

    def begin_refresh(self, *, owner_id: str, provider_id: str, account_id: str,
                      expected_version: int, expected_refresh_token: str) -> bool:
        """Claim the refresh attempt durably before making a provider request."""
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        if type(expected_version) is not int or expected_version < 1:
            raise OAuthCredentialError("invalid_expected_version")
        token = self._token(expected_refresh_token, "expected_refresh_token", required=True)
        digest = self._refresh_digest(token)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute("""UPDATE oauth_credentials SET refresh_state='in_progress',updated_at=?
                WHERE owner_id=? AND provider_id=? AND account_id=? AND version=?
                  AND refresh_digest=? AND refresh_state='ready'""",
                (int(self._clock()), owner, provider, account, expected_version, digest))
            db.execute("COMMIT")
            return cursor.rowcount == 1

    def mark_refresh_uncertain(self, *, owner_id: str, provider_id: str, account_id: str,
                               expected_version: int) -> bool:
        """Fence an ambiguous provider outcome pending explicit reauthorization."""
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute("""UPDATE oauth_credentials SET refresh_state='uncertain',updated_at=?
                WHERE owner_id=? AND provider_id=? AND account_id=? AND version=?
                  AND refresh_state='in_progress'""",
                (int(self._clock()), owner, provider, account, expected_version))
            db.execute("COMMIT")
            return cursor.rowcount == 1

    def rotate(
        self, *, owner_id: str, provider_id: str, account_id: str,
        expected_version: int, expected_refresh_token: str,
        access_token: str, refresh_token: str | None, expires_at: int, scopes,
    ) -> int:
        """Atomically replace a grant only if the refresh-token generation is current."""
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        old_refresh = self._token(expected_refresh_token, "expected_refresh_token", required=True)
        access = self._token(access_token, "access_token", required=True)
        refresh = self._token(refresh_token, "refresh_token", required=False)
        if type(expected_version) is not int or expected_version < 1:
            raise OAuthCredentialError("invalid_expected_version")
        if type(expires_at) is not int or not int(self._clock()) < expires_at <= int(self._clock()) + 31_536_000:
            raise OAuthCredentialError("invalid_token_expiry")
        normalized_scopes = self._scopes(scopes)
        access_key, access_cipher = self._encrypt(access, self._aad(owner, provider, account, "access"))
        refresh_key, refresh_cipher = (None, None)
        if refresh is not None:
            refresh_key, refresh_cipher = self._encrypt(refresh, self._aad(owner, provider, account, "refresh"))
        now = int(self._clock())
        expected_digest = self._refresh_digest(old_refresh)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("""SELECT version,refresh_digest,refresh_state FROM oauth_credentials
                    WHERE owner_id=? AND provider_id=? AND account_id=?""",
                    (owner, provider, account)).fetchone()
                if row is None:
                    raise OAuthCredentialError("credential_not_found")
                if row[0] != expected_version or row[1] is None or row[2] != "in_progress" or not hmac.compare_digest(row[1], expected_digest):
                    raise OAuthCredentialError("stale_refresh_generation")
                # OAuth refresh responses may omit refresh_token. Retain the
                # current token rather than accidentally disabling future refresh.
                if refresh is None:
                    refresh = old_refresh
                    refresh_key, refresh_cipher = self._encrypt(
                        refresh, self._aad(owner, provider, account, "refresh")
                    )
                next_version = expected_version + 1
                db.execute("""UPDATE oauth_credentials SET access_key_id=?,access_ciphertext=?,
                    refresh_key_id=?,refresh_ciphertext=?,refresh_digest=?,expires_at=?,scopes_json=?,
                    version=?,updated_at=?,refresh_state='ready' WHERE owner_id=? AND provider_id=? AND account_id=? AND version=? AND refresh_state='in_progress'""",
                    (access_key, sqlite3.Binary(access_cipher),
                     refresh_key, sqlite3.Binary(refresh_cipher) if refresh_cipher else None,
                     self._refresh_digest(refresh), expires_at,
                     json.dumps(normalized_scopes, separators=(",", ":")), next_version, now,
                     owner, provider, account, expected_version))
                if db.execute("SELECT changes()").fetchone()[0] != 1:
                    raise OAuthCredentialError("stale_refresh_generation")
                db.execute("COMMIT")
                return next_version
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def get_disconnect_operation(self, *, owner_id: str, provider_id: str, account_id: str) -> dict | None:
        """Return the durable active disconnect operation, if one exists."""
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        with self._connect() as db:
            row = db.execute("""SELECT operation_id,credential_generation,credential_version,
                state,remote_outcome,created_at,updated_at
                FROM oauth_disconnect_operations
                WHERE owner_id=? AND provider_id=? AND account_id=? AND (state <> 'local_deleted' OR remote_outcome='unknown')
                ORDER BY created_at DESC LIMIT 1""", (owner, provider, account)).fetchone()
        if row is None:
            return None
        return {
            "operation_id": row[0], "credential_generation": row[1],
            "credential_version": row[2], "state": row[3],
            "remote_outcome": row[4], "created_at": row[5], "updated_at": row[6],
        }

    def begin_disconnect(self, *, owner_id: str, provider_id: str, account_id: str,
                         expected_version: int, credential_generation: str) -> bool:
        """Atomically create a durable disconnect operation and fence refresh."""
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        if type(expected_version) is not int or expected_version < 1:
            raise OAuthCredentialError("invalid_expected_version")
        if not isinstance(credential_generation, str) or not re.fullmatch(r"[0-9a-f]{64}", credential_generation):
            raise OAuthCredentialError("invalid_credential_generation")
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                active = db.execute("""SELECT 1 FROM oauth_disconnect_operations
                    WHERE owner_id=? AND provider_id=? AND account_id=? AND (state <> 'local_deleted' OR remote_outcome='unknown')""",
                    (owner, provider, account)).fetchone()
                if active:
                    db.execute("ROLLBACK")
                    return False
                cursor = db.execute("""UPDATE oauth_credentials SET refresh_state='uncertain',updated_at=?
                    WHERE owner_id=? AND provider_id=? AND account_id=? AND version=?
                      AND credential_generation=? AND refresh_state IN ('ready','uncertain')""",
                    (now, owner, provider, account, expected_version, credential_generation))
                if cursor.rowcount != 1:
                    db.execute("ROLLBACK")
                    return False
                db.execute("""INSERT INTO oauth_disconnect_operations
                    (operation_id,owner_id,provider_id,account_id,credential_generation,
                     credential_version,state,remote_outcome,created_at,updated_at)
                    VALUES (?,?,?,?,?,?,'pending','not_attempted',?,?)""",
                    (secrets.token_hex(32), owner, provider, account,
                     credential_generation, expected_version, now, now))
                db.execute("COMMIT")
                return True
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def mark_disconnect_outcome_unknown(self, *, owner_id: str, provider_id: str, account_id: str,
                                        expected_version: int, credential_generation: str) -> bool:
        """Persist the no-replay boundary immediately before the network request."""
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        if type(expected_version) is not int or expected_version < 1:
            raise OAuthCredentialError("invalid_expected_version")
        if not isinstance(credential_generation, str) or not re.fullmatch(r"[0-9a-f]{64}", credential_generation):
            raise OAuthCredentialError("invalid_credential_generation")
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute("""UPDATE oauth_disconnect_operations
                SET state='outcome_unknown',remote_outcome='unknown',updated_at=?
                WHERE owner_id=? AND provider_id=? AND account_id=?
                  AND credential_version=? AND credential_generation=? AND state='pending'""",
                (now, owner, provider, account, expected_version, credential_generation))
            db.execute("COMMIT")
            return cursor.rowcount == 1

    def record_disconnect_outcome(self, *, owner_id: str, provider_id: str, account_id: str,
                                  expected_version: int, credential_generation: str,
                                  remote_outcome: str) -> bool:
        """Record only a sanitized outcome; ambiguous transport failures remain unknown."""
        if not isinstance(remote_outcome, str) or remote_outcome not in {"not_attempted", "unknown", "succeeded", "rejected"}:
            raise OAuthCredentialError("invalid_disconnect_outcome")
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        if type(expected_version) is not int or expected_version < 1:
            raise OAuthCredentialError("invalid_expected_version")
        if not isinstance(credential_generation, str) or not re.fullmatch(r"[0-9a-f]{64}", credential_generation):
            raise OAuthCredentialError("invalid_credential_generation")
        state = "outcome_unknown" if remote_outcome == "unknown" else "remote_result_recorded"
        allowed_state = (
            "state='pending'" if remote_outcome == "not_attempted"
            else "state='outcome_unknown'" if remote_outcome in {"succeeded", "rejected"}
            else "state IN ('pending','outcome_unknown')"
        )
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute(f"""UPDATE oauth_disconnect_operations
                SET state=?,remote_outcome=?,updated_at=?
                WHERE owner_id=? AND provider_id=? AND account_id=?
                  AND credential_version=? AND credential_generation=?
                  AND {allowed_state}""",
                (state, remote_outcome, now, owner, provider, account,
                 expected_version, credential_generation))
            db.execute("COMMIT")
            return cursor.rowcount == 1

    def resolve_disconnect_outcome(self, *, owner_id: str, provider_id: str, account_id: str,
                                   expected_version: int, credential_generation: str,
                                   remote_outcome: str, resolution_reference: str) -> bool:
        """Resolve a locally completed unknown revocation after trusted operator verification.

        The reference must identify the external evidence used to establish the
        outcome. This method is intentionally not exposed through the owner API.
        """
        if remote_outcome not in {"succeeded", "rejected"}:
            raise OAuthCredentialError("invalid_disconnect_resolution")
        if (not isinstance(resolution_reference, str)
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}", resolution_reference)):
            raise OAuthCredentialError("invalid_disconnect_resolution_reference")
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        if type(expected_version) is not int or expected_version < 1:
            raise OAuthCredentialError("invalid_expected_version")
        if not isinstance(credential_generation, str) or not re.fullmatch(r"[0-9a-f]{64}", credential_generation):
            raise OAuthCredentialError("invalid_credential_generation")
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            cursor = db.execute("""UPDATE oauth_disconnect_operations
                SET state=CASE WHEN state='outcome_unknown' THEN 'remote_result_recorded' ELSE state END,
                    remote_outcome=?,resolution_reference=?,updated_at=?
                WHERE owner_id=? AND provider_id=? AND account_id=?
                  AND credential_version=? AND credential_generation=?
                  AND (state='outcome_unknown' OR (state='local_deleted' AND remote_outcome='unknown'))
                  AND remote_outcome='unknown'""",
                (remote_outcome, resolution_reference, now, owner, provider, account,
                 expected_version, credential_generation))
            db.execute("COMMIT")
            return cursor.rowcount == 1

    def finish_disconnect(self, *, owner_id: str, provider_id: str, account_id: str,
                          expected_version: int, credential_generation: str) -> bool:
        """Delete the exact grant only under its durable disconnect operation."""
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        if type(expected_version) is not int or expected_version < 1:
            raise OAuthCredentialError("invalid_expected_version")
        if not isinstance(credential_generation, str) or not re.fullmatch(r"[0-9a-f]{64}", credential_generation):
            raise OAuthCredentialError("invalid_credential_generation")
        now = int(self._clock())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                operation = db.execute("""SELECT state FROM oauth_disconnect_operations
                    WHERE owner_id=? AND provider_id=? AND account_id=?
                      AND credential_version=? AND credential_generation=?
                    ORDER BY rowid DESC LIMIT 1""",
                    (owner, provider, account, expected_version, credential_generation)).fetchone()
                if operation is None or operation[0] != "remote_result_recorded":
                    db.execute("ROLLBACK")
                    return False
                cursor = db.execute("""DELETE FROM oauth_credentials
                    WHERE owner_id=? AND provider_id=? AND account_id=? AND version=?
                      AND credential_generation=? AND refresh_state='uncertain'""",
                    (owner, provider, account, expected_version, credential_generation))
                if cursor.rowcount != 1:
                    db.execute("ROLLBACK")
                    return False
                db.execute("""UPDATE oauth_disconnect_operations SET state='local_deleted',updated_at=?
                    WHERE owner_id=? AND provider_id=? AND account_id=?
                      AND credential_version=? AND credential_generation=?
                      AND state IN ('outcome_unknown','remote_result_recorded')""",
                    (now, owner, provider, account, expected_version, credential_generation))
                db.execute("COMMIT")
                return True
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def discard_unregistered_grant(self, *, owner_id: str, provider_id: str, account_id: str,
                                   expected_version: int, credential_generation: str) -> bool:
        """Compensate only an exact newly-issued grant when no disconnect is unresolved."""
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        if type(expected_version) is not int or expected_version < 1:
            raise OAuthCredentialError("invalid_expected_version")
        if not isinstance(credential_generation, str) or not re.fullmatch(r"[0-9a-f]{64}", credential_generation):
            raise OAuthCredentialError("invalid_credential_generation")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                active = db.execute("""SELECT 1 FROM oauth_disconnect_operations
                    WHERE owner_id=? AND provider_id=? AND account_id=? AND (state <> 'local_deleted' OR remote_outcome='unknown')""",
                    (owner, provider, account)).fetchone()
                if active:
                    raise OAuthCredentialError("disconnect_operation_unresolved")
                cursor = db.execute("""DELETE FROM oauth_credentials
                    WHERE owner_id=? AND provider_id=? AND account_id=? AND version=?
                      AND credential_generation=? AND refresh_state='ready'""",
                    (owner, provider, account, expected_version, credential_generation))
                db.execute("COMMIT")
                return cursor.rowcount == 1
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def disconnect(
        self, *, owner_id: str, provider_id: str, account_id: str,
        expected_version: int | None = None, credential_generation: str | None = None,
    ) -> bool:
        """Delete only when no durable remote-disconnect operation is unresolved.

        Prefer finish_disconnect for owner-initiated revocation and
        discard_unregistered_grant for exact authorization compensation.
        """
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        if expected_version is not None and (type(expected_version) is not int or expected_version < 1):
            raise OAuthCredentialError("invalid_expected_version")
        if credential_generation is not None and not re.fullmatch(r"[0-9a-f]{64}", credential_generation):
            raise OAuthCredentialError("invalid_credential_generation")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                active = db.execute("""SELECT 1 FROM oauth_disconnect_operations
                    WHERE owner_id=? AND provider_id=? AND account_id=? AND (state <> 'local_deleted' OR remote_outcome='unknown')""",
                    (owner, provider, account)).fetchone()
                if active:
                    raise OAuthCredentialError("disconnect_operation_unresolved")
                if expected_version is None and credential_generation is None:
                    cursor = db.execute("""DELETE FROM oauth_credentials
                        WHERE owner_id=? AND provider_id=? AND account_id=? AND refresh_state='ready'""",
                        (owner, provider, account))
                elif expected_version is not None and credential_generation is not None:
                    cursor = db.execute("""DELETE FROM oauth_credentials
                        WHERE owner_id=? AND provider_id=? AND account_id=? AND version=?
                          AND credential_generation=? AND refresh_state='ready'""",
                        (owner, provider, account, expected_version, credential_generation))
                elif credential_generation is not None:
                    cursor = db.execute("""DELETE FROM oauth_credentials
                        WHERE owner_id=? AND provider_id=? AND account_id=?
                          AND credential_generation=? AND refresh_state='ready'""",
                        (owner, provider, account, credential_generation))
                else:
                    cursor = db.execute("""DELETE FROM oauth_credentials
                        WHERE owner_id=? AND provider_id=? AND account_id=?
                          AND version=? AND refresh_state='ready'""",
                        (owner, provider, account, expected_version))
                db.execute("COMMIT")
                return cursor.rowcount == 1
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def list_accounts(self, *, owner_id: str, provider_id: str | None = None) -> list[dict]:
        owner = self._identifier(owner_id, "owner_id")
        if provider_id is not None:
            provider_id = self._identifier(provider_id, "provider_id")
        with self._connect() as db:
            if provider_id is None:
                rows = db.execute("""SELECT provider_id,account_id,expires_at,scopes_json,version,connected_at
                    FROM oauth_credentials WHERE owner_id=? ORDER BY provider_id,account_id""", (owner,)).fetchall()
            else:
                rows = db.execute("""SELECT provider_id,account_id,expires_at,scopes_json,version,connected_at
                    FROM oauth_credentials WHERE owner_id=? AND provider_id=? ORDER BY account_id""",
                    (owner, provider_id)).fetchall()
        result = []
        for provider, account, expiry, scopes_json, version, connected in rows:
            try:
                scopes = self._scopes(json.loads(scopes_json))
            except (TypeError, ValueError):
                raise OAuthCredentialError("invalid_stored_scopes") from None
            result.append({"provider_id": provider, "account_id": account, "expires_at": expiry,
                           "scopes": scopes, "version": version, "connected_at": connected})
        return result

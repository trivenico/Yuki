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
from core.oauth_erasure_state import (
    assert_owner_not_erasing, begin_owner_erasure, complete_owner_erasure,
    ensure_owner_erasure_schema, owner_erasure_state, request_key,
)
import re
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
    refresh_token: str | None = field(default=None, repr=False)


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
        self._work_fence_store = None
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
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
                PRIMARY KEY(owner_id, provider_id, account_id)
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS idx_oauth_credentials_owner ON oauth_credentials(owner_id, provider_id)")
            db.execute("""CREATE TABLE IF NOT EXISTS oauth_owner_key_inventory (
                owner_id TEXT NOT NULL,
                request_digest TEXT NOT NULL,
                key_id TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('pending','destroyed')),
                evidence_ref TEXT,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY(owner_id, request_digest, key_id)
            )""")
            ensure_owner_erasure_schema(db)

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

    def bind_owner_work_fence_store(self, store) -> None:
        """Bind the durable account work fence before enabling OAuth erasure."""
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

    def store(
        self, *, owner_id: str, provider_id: str, account_id: str,
        access_token: str, refresh_token: str | None, expires_at: int,
        scopes,
    ) -> int:
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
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
        with self._owner_work_write_guard(owner):
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    assert_owner_not_erasing(db, owner)
                    row = db.execute(
                        "SELECT version FROM oauth_credentials WHERE owner_id=? AND provider_id=? AND account_id=?",
                        (owner, provider, account),
                    ).fetchone()
                    if row:
                        raise OAuthCredentialError("credential_already_exists")
                    db.execute("""INSERT INTO oauth_credentials
                        (owner_id,provider_id,account_id,access_key_id,access_ciphertext,
                         refresh_key_id,refresh_ciphertext,refresh_digest,expires_at,scopes_json,
                         version,connected_at,updated_at)
                        VALUES (?,?,?,?,?,?,?,?,?,?,1,?,?)""",
                        (owner, provider, account, access_key, sqlite3.Binary(access_cipher),
                         refresh_key, sqlite3.Binary(refresh_cipher) if refresh_cipher else None,
                         self._refresh_digest(refresh), expires_at,
                         json.dumps(normalized_scopes, separators=(",", ":")), now, now))
                    db.execute("COMMIT")
                    return 1
                except Exception:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise
    
    def get(self, *, owner_id: str, provider_id: str, account_id: str) -> StoredOAuthCredential | None:
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        with self._connect() as db:
            row = db.execute("""SELECT access_key_id,access_ciphertext,refresh_key_id,
                refresh_ciphertext,expires_at,scopes_json,version,connected_at
                FROM oauth_credentials WHERE owner_id=? AND provider_id=? AND account_id=?""",
                (owner, provider, account)).fetchone()
        if row is None:
            return None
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
        )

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
        with self._owner_work_write_guard(owner):
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    assert_owner_not_erasing(db, owner)
                    row = db.execute("""SELECT version,refresh_digest FROM oauth_credentials
                        WHERE owner_id=? AND provider_id=? AND account_id=?""",
                        (owner, provider, account)).fetchone()
                    if row is None:
                        raise OAuthCredentialError("credential_not_found")
                    if row[0] != expected_version or row[1] is None or not hmac.compare_digest(row[1], expected_digest):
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
                        version=?,updated_at=? WHERE owner_id=? AND provider_id=? AND account_id=? AND version=?""",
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

    def disconnect(
        self, *, owner_id: str, provider_id: str, account_id: str,
        expected_version: int | None = None,
    ) -> bool:
        owner = self._identifier(owner_id, "owner_id")
        provider = self._identifier(provider_id, "provider_id")
        account = self._identifier(account_id, "account_id")
        if expected_version is not None and (type(expected_version) is not int or expected_version < 1):
            raise OAuthCredentialError("invalid_expected_version")
        with self._owner_work_write_guard(owner):
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    if expected_version is None:
                        cursor = db.execute(
                            "DELETE FROM oauth_credentials WHERE owner_id=? AND provider_id=? AND account_id=?",
                            (owner, provider, account),
                        )
                    else:
                        cursor = db.execute(
                            "DELETE FROM oauth_credentials WHERE owner_id=? AND provider_id=? AND account_id=? AND version=?",
                            (owner, provider, account, expected_version),
                        )
                    db.execute("COMMIT")
                    return cursor.rowcount == 1
                except Exception:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise

    def list_accounts(self, *, owner_id: str, provider_id: str | None = None, limit: int | None = None) -> list[dict]:
        owner = self._identifier(owner_id, "owner_id")
        if provider_id is not None:
            provider_id = self._identifier(provider_id, "provider_id")
        if limit is not None and (type(limit) is not int or not 1 <= limit <= 1001):
            raise OAuthCredentialError("invalid_account_limit")
        with self._connect() as db:
            if provider_id is None:
                query = """SELECT provider_id,account_id,expires_at,scopes_json,version,connected_at
                    FROM oauth_credentials WHERE owner_id=? ORDER BY provider_id,account_id"""
                rows = db.execute(query, (owner,)).fetchall() if limit is None else db.execute(
                    query + " LIMIT ?", (owner, limit)
                ).fetchall()
            else:
                query = """SELECT provider_id,account_id,expires_at,scopes_json,version,connected_at
                    FROM oauth_credentials WHERE owner_id=? AND provider_id=? ORDER BY account_id"""
                rows = db.execute(query, (owner, provider_id)).fetchall() if limit is None else db.execute(
                    query + " LIMIT ?", (owner, provider_id, limit)
                ).fetchall()
        result = []
        for provider, account, expiry, scopes_json, version, connected in rows:
            try:
                scopes = self._scopes(json.loads(scopes_json))
            except (TypeError, ValueError):
                raise OAuthCredentialError("invalid_stored_scopes") from None
            result.append({"provider_id": provider, "account_id": account, "expires_at": expiry,
                           "scopes": scopes, "version": version, "connected_at": connected})
        return result



    def capture_owner_key_references(self, *, owner_id: str, request_id: str) -> int:
        """Persist non-secret key IDs before credential rows are erased."""
        owner = self._identifier(owner_id, "owner_id")
        digest = request_key(request_id)
        if self._work_fence_store is None or self._work_fence_store.is_owner_work_fenced(
            owner_id=owner, request_id=request_id
        ) is not True:
            raise PermissionError("matching_owner_work_fence_required")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                state = owner_erasure_state(db, owner)
                if state is None or state[0] != digest or state[1] not in {"in_progress", "completed"}:
                    raise OAuthCredentialError("oauth_erasure_request_not_active")
                rows = db.execute(
                    "SELECT access_key_id, refresh_key_id FROM oauth_credentials WHERE owner_id=?",
                    (owner,),
                ).fetchall()
                key_ids = sorted({value for row in rows for value in row if value})
                for key_id in key_ids:
                    db.execute(
                        "INSERT OR IGNORE INTO oauth_owner_key_inventory "
                        "(owner_id,request_digest,key_id,status,evidence_ref,updated_at) "
                        "VALUES(?,?,?,'pending',NULL,?)",
                        (owner, digest, key_id, int(self._clock())),
                    )
                db.execute("COMMIT")
                return len(key_ids)
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def destroy_owner_key_references(self, *, owner_id: str, request_id: str) -> dict:
        """Destroy only keys the host provider explicitly proves are owner-scoped.

        A shared/global key or provider without this exact contract is never
        destroyed. Key identifiers are captured before OAuth credential deletion.
        """
        owner = self._identifier(owner_id, "owner_id")
        digest = request_key(request_id)
        if self._work_fence_store is None or self._work_fence_store.is_owner_work_fenced(
            owner_id=owner, request_id=request_id
        ) is not True:
            raise PermissionError("matching_owner_work_fence_required")
        state = self.owner_erasure_state(owner_id=owner)
        if state is None or state[0] != digest or state[1] != "completed":
            raise OAuthCredentialError("oauth_credentials_stage_not_completed")
        with self._connect() as db:
            rows = db.execute(
                "SELECT key_id,status FROM oauth_owner_key_inventory "
                "WHERE owner_id=? AND request_digest=? ORDER BY key_id",
                (owner, digest),
            ).fetchall()
        if not rows:
            return {"verified": True, "keys_destroyed": 0, "keys_remaining": 0}
        owner_scope = getattr(self._cipher, "is_owner_scoped_key", None)
        destroy = getattr(self._cipher, "destroy_owner_key", None)
        verify = getattr(self._cipher, "is_owner_key_destroyed", None)
        if not callable(owner_scope) or not callable(destroy) or not callable(verify):
            raise OAuthCredentialError("owner_scoped_key_destruction_unavailable")
        destroyed = 0
        for key_id, status in rows:
            try:
                scoped = owner_scope(owner, key_id) is True
            except Exception:
                scoped = False
            if not scoped:
                raise OAuthCredentialError("encryption_key_is_shared_or_scope_unverified")
            if status == "destroyed":
                if verify(owner, key_id, request_id) is not True:
                    raise OAuthCredentialError("owner_key_destruction_verification_failed")
                continue
            try:
                result = destroy(owner, key_id, request_id)
                verified = result is True and verify(owner, key_id, request_id) is True
            except Exception:
                verified = False
            if verified is not True:
                raise OAuthCredentialError("owner_key_destruction_unverified")
            evidence = "owner-key-destroyed:" + hashlib.sha256(
                (owner + ":" + digest + ":" + key_id).encode("utf-8")
            ).hexdigest()
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                try:
                    db.execute(
                        "UPDATE oauth_owner_key_inventory SET status='destroyed',evidence_ref=?,updated_at=? "
                        "WHERE owner_id=? AND request_digest=? AND key_id=? AND status='pending'",
                        (evidence, int(self._clock()), owner, digest, key_id),
                    )
                    db.execute("COMMIT")
                except Exception:
                    if db.in_transaction:
                        db.execute("ROLLBACK")
                    raise
            destroyed += 1
        with self._connect() as db:
            remaining = db.execute(
                "SELECT COUNT(*) FROM oauth_owner_key_inventory "
                "WHERE owner_id=? AND request_digest=? AND status!='destroyed'",
                (owner, digest),
            ).fetchone()[0]
        if remaining:
            raise OAuthCredentialError("owner_key_destruction_incomplete")
        return {"verified": True, "keys_destroyed": destroyed, "keys_remaining": remaining}

    def delete_owner(self, *, owner_id: str, request_id: str) -> int:
        """Delete local tokens only inside the exact in-progress erasure request.

        The trusted OAuth erasure service must already have confirmed remote
        provider revocation before invoking this owner-wide local deletion.
        """
        owner = self._identifier(owner_id, "owner_id")
        request = request_key(request_id)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                state = owner_erasure_state(db, owner)
                if state is None or state[0] != request:
                    raise ValueError("oauth_erasure_request_not_active")
                if state[1] == "completed":
                    if db.execute(
                        "SELECT 1 FROM oauth_credentials WHERE owner_id=? LIMIT 1", (owner,)
                    ).fetchone():
                        raise ValueError("oauth_credential_rows_reappeared")
                    db.execute("COMMIT")
                    return 0
                if state[1] != "in_progress":
                    raise ValueError("oauth_erasure_request_not_active")
                cursor = db.execute(
                    "DELETE FROM oauth_credentials WHERE owner_id=?",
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
        with self._connect() as db:
            return owner_erasure_state(db, owner)

    def begin_owner_erasure(self, *, owner_id, request_id):
        owner = self._identifier(owner_id, "owner_id")
        with self._connect() as db:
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
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                state = owner_erasure_state(db, owner)
                if state is None or state[0] != request_key(request_id):
                    raise ValueError("oauth_erasure_request_mismatch")
                if db.execute(
                    "SELECT 1 FROM oauth_credentials WHERE owner_id=? LIMIT 1", (owner,)
                ).fetchone():
                    raise ValueError("oauth_credential_rows_remain")
                complete_owner_erasure(db, owner, request_id)
                db.execute("COMMIT")
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

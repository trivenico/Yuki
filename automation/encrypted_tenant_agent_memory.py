"""Envelope-encrypted tenant memory with fail-closed erasure.

The host supplies an envelope key service. This module never stores plaintext
payloads or key material in SQLite. Key-service operations must be idempotent.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import re
import sqlite3
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from core.sqlite_file_security import prepare_private_sqlite_path
from automation.task_ownership import TaskOwnerContext


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class EncryptedMemoryError(RuntimeError):
    """Invalid, unavailable, or inconsistent encrypted-memory operation."""


class EnvelopeKeyService(Protocol):
    """Trusted KMS adapter; key references are opaque and non-secret."""

    def encrypt(self, *, record_id: str, plaintext: bytes, aad: bytes) -> tuple[bytes, str]:
        """Create a per-record DEK, encrypt, and return ciphertext + opaque key ref."""

    def decrypt(self, *, key_ref: str, ciphertext: bytes, aad: bytes) -> bytes:
        """Decrypt only while the referenced DEK remains active."""

    def destroy(self, *, key_ref: str) -> None:
        """Idempotently destroy/revoke the DEK so ciphertext is unrecoverable."""


@dataclass(frozen=True, slots=True)
class EncryptedMemoryEvent:
    event_id: str
    task_id: str
    event_type: str
    content: str
    content_digest: str
    created_at: str


@dataclass(frozen=True, slots=True)
class ErasureReceipt:
    erasure_id: str
    task_id: str
    status: str
    erased_records: int
    created_at: str


class EncryptedTenantAgentMemoryStore:
    """Encrypted event store with resumable, tenant-scoped cryptographic erasure."""

    MAX_CONTENT_CHARS = 12_000

    def __init__(self, database_path: str | Path, *, key_service: EnvelopeKeyService,
                 authorize, owner: TaskOwnerContext) -> None:
        if not all(callable(getattr(key_service, name, None))
                   for name in ("encrypt", "decrypt", "destroy")):
            raise TypeError("a trusted envelope key service is required")
        if type(owner) is not TaskOwnerContext:
            raise TypeError("trusted TaskOwnerContext is required")
        if not callable(authorize):
            raise TypeError("trusted authorization callback is required")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.key_service = key_service
        self.authorize = authorize
        self.owner = owner
        with self._connection() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS encrypted_memory_events (
                    event_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    ciphertext BLOB NOT NULL,
                    key_ref TEXT NOT NULL,
                    content_digest TEXT NOT NULL CHECK(length(content_digest)=64),
                    created_at TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('active','erasing'))
                );
                CREATE INDEX IF NOT EXISTS idx_encrypted_memory_scope
                ON encrypted_memory_events(tenant_id, owner_principal_id, task_id, state);
                CREATE TABLE IF NOT EXISTS encrypted_memory_erasures (
                    erasure_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending','complete')),
                    erased_records INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    completed_at TEXT
                );
            """)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def _connection(self):
        db = self._connect()
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _id(value: object, field: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise EncryptedMemoryError(f"{field} is invalid")
        return value

    def _allowed(self, actor_id: str, action: str, resource: str) -> bool:
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200:
            return False
        try:
            return self.authorize(actor_id, action, resource) is True
        except Exception:
            return False

    def _aad(self, record_id: str, task_id: str, event_type: str) -> bytes:
        return (f"yuki-memory:v1:{self.owner.tenant_id}:{self.owner.principal_id}:"
                f"{task_id}:{record_id}:{event_type}").encode("utf-8")

    def append_event(self, *, actor_id: str, task_id: str, event_type: str,
                     content: str) -> EncryptedMemoryEvent:
        task_id = self._id(task_id, "task_id")
        if not isinstance(event_type, str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", event_type):
            raise EncryptedMemoryError("event_type is invalid")
        if not isinstance(content, str) or not content.strip() or len(content) > self.MAX_CONTENT_CHARS or "\x00" in content:
            raise EncryptedMemoryError("event content is invalid or exceeds its bound")
        if not self._allowed(actor_id, "memory:append", task_id):
            raise PermissionError("encrypted memory append is not authorized")
        event_id = uuid4().hex
        aad = self._aad(event_id, task_id, event_type)
        created_at = datetime.now(timezone.utc).isoformat()
        digest = ""
        key_ref = None
        try:
            # Hold the write lock across the pending-erasure check, KMS call,
            # and insert so erasure cannot race a newly-created DEK.
            with self._connection() as db:
                db.execute("BEGIN IMMEDIATE")
                pending = db.execute(
                    """SELECT 1 FROM encrypted_memory_erasures
                    WHERE tenant_id=? AND owner_principal_id=? AND task_id=? AND status='pending'
                    LIMIT 1""",
                    (self.owner.tenant_id, self.owner.principal_id, task_id),
                ).fetchone()
                if pending is not None:
                    raise EncryptedMemoryError("memory task is fenced by a pending erasure")
                ciphertext, key_ref = self.key_service.encrypt(
                    record_id=event_id, plaintext=content.encode("utf-8"), aad=aad
                )
                if (not isinstance(ciphertext, bytes) or not ciphertext
                        or len(ciphertext) > self.MAX_CONTENT_CHARS * 4
                        or not isinstance(key_ref, str) or not key_ref.strip() or len(key_ref) > 512):
                    raise EncryptedMemoryError("key service returned an invalid encrypted payload")
                digest = hashlib.sha256(ciphertext).hexdigest()
                db.execute(
                    """INSERT INTO encrypted_memory_events
                    (event_id,tenant_id,owner_principal_id,task_id,event_type,ciphertext,key_ref,
                     content_digest,created_at,state) VALUES(?,?,?,?,?,?,?,?,?,'active')""",
                    (event_id, self.owner.tenant_id, self.owner.principal_id, task_id,
                     event_type, ciphertext, key_ref, digest, created_at),
                )
        except Exception as exc:
            # The database transaction has rolled back. Revoke any DEK created
            # before an insert/commit failure; KMS destroy must be idempotent.
            if isinstance(key_ref, str) and key_ref.strip():
                try:
                    self.key_service.destroy(key_ref=key_ref)
                except Exception:
                    pass
            if isinstance(exc, EncryptedMemoryError):
                raise
            raise EncryptedMemoryError("encrypted memory persistence failed") from exc
        return EncryptedMemoryEvent(event_id, task_id, event_type, content, digest, created_at)

    def read_event(self, *, actor_id: str, event_id: str) -> EncryptedMemoryEvent:
        event_id = self._id(event_id, "event_id")
        if not self._allowed(actor_id, "memory:read", event_id):
            raise PermissionError("encrypted memory read is not authorized")
        # Serialize read/decrypt against erasure's state transition. A read
        # either completes before erasure begins or observes the fenced state.
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT * FROM encrypted_memory_events
                WHERE event_id=? AND tenant_id=? AND owner_principal_id=? AND state='active'""",
                (event_id, self.owner.tenant_id, self.owner.principal_id),
            ).fetchone()
            if row is None:
                raise EncryptedMemoryError("memory event is unavailable")
            aad = self._aad(row["event_id"], row["task_id"], row["event_type"])
            ciphertext = bytes(row["ciphertext"])
            if hashlib.sha256(ciphertext).hexdigest() != row["content_digest"]:
                raise EncryptedMemoryError("memory ciphertext integrity check failed")
            try:
                plaintext = self.key_service.decrypt(
                    key_ref=row["key_ref"], ciphertext=ciphertext, aad=aad
                )
                if not isinstance(plaintext, bytes) or len(plaintext) > self.MAX_CONTENT_CHARS * 4:
                    raise ValueError("decrypted payload is invalid")
                content = plaintext.decode("utf-8")
            except Exception as exc:
                raise EncryptedMemoryError("memory decryption failed") from exc
            return EncryptedMemoryEvent(
                row["event_id"], row["task_id"], row["event_type"], content,
                row["content_digest"], row["created_at"],
            )

    def erase_task(self, *, actor_id: str, task_id: str) -> ErasureReceipt:
        """Erase all task event DEKs; interrupted operations remain inaccessible and resumable."""
        task_id = self._id(task_id, "task_id")
        if not self._allowed(actor_id, "memory:erase", task_id):
            raise PermissionError("encrypted memory erasure is not authorized")
        now = datetime.now(timezone.utc).isoformat()
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                """SELECT * FROM encrypted_memory_erasures
                WHERE tenant_id=? AND owner_principal_id=? AND task_id=? AND status='pending'
                ORDER BY created_at LIMIT 1""",
                (self.owner.tenant_id, self.owner.principal_id, task_id),
            ).fetchone()
            if existing is None:
                erasure_id = uuid4().hex
                db.execute(
                    """INSERT INTO encrypted_memory_erasures
                    (erasure_id,tenant_id,owner_principal_id,task_id,status,created_at)
                    VALUES(?,?,?,?, 'pending', ?)""",
                    (erasure_id, self.owner.tenant_id, self.owner.principal_id, task_id, now),
                )
            else:
                erasure_id = existing["erasure_id"]
            db.execute(
                """UPDATE encrypted_memory_events SET state='erasing'
                WHERE tenant_id=? AND owner_principal_id=? AND task_id=? AND state='active'""",
                (self.owner.tenant_id, self.owner.principal_id, task_id),
            )
            rows = db.execute(
                """SELECT event_id,key_ref FROM encrypted_memory_events
                WHERE tenant_id=? AND owner_principal_id=? AND task_id=? AND state='erasing'""",
                (self.owner.tenant_id, self.owner.principal_id, task_id),
            ).fetchall()
        for row in rows:
            try:
                self.key_service.destroy(key_ref=row["key_ref"])
            except Exception as exc:
                raise EncryptedMemoryError("erasure is pending; key destruction must be retried") from exc
        completed_at = datetime.now(timezone.utc).isoformat()
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            # Key destruction precedes ciphertext deletion. 'erasing' rows are never readable.
            db.execute(
                """DELETE FROM encrypted_memory_events
                WHERE tenant_id=? AND owner_principal_id=? AND task_id=? AND state='erasing'""",
                (self.owner.tenant_id, self.owner.principal_id, task_id),
            )
            db.execute(
                """UPDATE encrypted_memory_erasures SET status='complete',erased_records=?,completed_at=?
                WHERE erasure_id=? AND tenant_id=? AND owner_principal_id=?""",
                (len(rows), completed_at, erasure_id, self.owner.tenant_id, self.owner.principal_id),
            )
        return ErasureReceipt(erasure_id, task_id, "complete", len(rows), now)

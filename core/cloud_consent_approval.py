"""Durable, one-shot owner approval references for cloud data export.

A trusted authenticated UI calls issue() only after an explicit owner action.
CloudConsentGrantService can use consume as its verify_owner_approval callback.
Only hashes of opaque references and owner/task identifiers are persisted.
"""
from __future__ import annotations

from contextlib import closing
import hashlib
import math
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Callable

from core.authorization import Principal
from core.sqlite_file_security import prepare_private_sqlite_path

_HEX = frozenset("0123456789abcdef")


class SQLiteOwnerApprovalReferenceStore:
    """Persist exact-request approvals and atomically consume each reference once.

    This is a verifier/storage primitive, not an authentication mechanism. The
    caller of issue() must already have authenticated the human owner and must
    invoke it only in response to a deliberate approval action in trusted UI.
    """

    def __init__(
        self,
        database_path: str | Path,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not callable(clock):
            raise TypeError("approval_clock_must_be_callable")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._clock = clock
        with closing(self._connect()) as db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS owner_cloud_approvals (
                    approval_hash TEXT PRIMARY KEY,
                    owner_hash TEXT NOT NULL,
                    task_hash TEXT NOT NULL,
                    classification TEXT NOT NULL CHECK (classification = 'public'),
                    prompt_digest TEXT NOT NULL,
                    destination_digest TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    created_at REAL NOT NULL,
                    consumed_at REAL
                )"""
            )
            db.execute(
                """CREATE INDEX IF NOT EXISTS owner_cloud_approvals_expiry_idx
                   ON owner_cloud_approvals(expires_at, consumed_at)"""
            )

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database_path, timeout=10.0, isolation_level=None)
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def _now(self) -> float:
        now = float(self._clock())
        if not math.isfinite(now) or now <= 0:
            raise ValueError("approval_clock_invalid")
        return now

    @staticmethod
    def _digest(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @staticmethod
    def _principal_id(principal: Principal) -> str:
        if not isinstance(principal, Principal) or principal.kind != "human":
            raise PermissionError("authenticated_human_owner_required")
        return principal.principal_id

    @staticmethod
    def _validate_binding(
        owner_id: str,
        task_id: str,
        classification: str,
        prompt_digest: str,
        destination_digest: str,
    ) -> tuple[str, str, str, str, str]:
        if (
            not isinstance(owner_id, str) or not owner_id
            or owner_id != owner_id.strip() or len(owner_id) > 256
        ):
            raise ValueError("approval_owner_invalid")
        if (
            not isinstance(task_id, str) or not task_id
            or task_id != task_id.strip() or len(task_id) > 128
        ):
            raise ValueError("approval_task_invalid")
        if classification != "public":
            raise ValueError("cloud_consent_requires_public_classification")
        for value, label in (
            (prompt_digest, "prompt_digest"),
            (destination_digest, "destination_digest"),
        ):
            if (
                not isinstance(value, str) or len(value) != 64
                or any(character not in _HEX for character in value)
            ):
                raise ValueError(label + "_invalid")
        return owner_id, task_id, classification, prompt_digest, destination_digest

    def issue(
        self,
        *,
        principal: Principal,
        task_id: str,
        classification: str,
        prompt_digest: str,
        destination_digest: str,
        ttl_seconds: int = 300,
    ) -> str:
        """Create a short-lived opaque reference after trusted UI approval."""
        owner_id = self._principal_id(principal)
        binding = self._validate_binding(
            owner_id, task_id, classification, prompt_digest, destination_digest,
        )
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 900:
            raise ValueError("approval_ttl_out_of_range")
        now = self._now()
        reference = secrets.token_urlsafe(32)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                db.execute(
                    """INSERT INTO owner_cloud_approvals
                       (approval_hash, owner_hash, task_hash, classification,
                        prompt_digest, destination_digest, expires_at, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        self._digest(reference),
                        self._digest(binding[0]),
                        self._digest(binding[1]),
                        binding[2], binding[3], binding[4],
                        now + ttl_seconds, now,
                    ),
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
        return reference

    def consume(
        self,
        *,
        principal: Principal,
        approval_reference: str,
        task_id: str,
        classification: str,
        prompt_digest: str,
        destination_digest: str,
    ) -> bool:
        """Verify the exact authenticated request and atomically consume once.

        Invalid, expired, mismatched, already-consumed and non-human approvals
        all fail closed. A mismatch does not consume an otherwise valid record.
        """
        try:
            owner_id = self._principal_id(principal)
            binding = self._validate_binding(
                owner_id, task_id, classification, prompt_digest, destination_digest,
            )
            if (
                not isinstance(approval_reference, str)
                or not approval_reference
                or len(approval_reference) > 256
            ):
                return False
            now = self._now()
        except (TypeError, ValueError, PermissionError):
            return False

        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                cursor = db.execute(
                    """UPDATE owner_cloud_approvals
                       SET consumed_at = ?
                       WHERE approval_hash = ?
                         AND owner_hash = ?
                         AND task_hash = ?
                         AND classification = ?
                         AND prompt_digest = ?
                         AND destination_digest = ?
                         AND consumed_at IS NULL
                         AND expires_at > ?""",
                    (
                        now, self._digest(approval_reference),
                        self._digest(binding[0]), self._digest(binding[1]),
                        binding[2], binding[3], binding[4], now,
                    ),
                )
                accepted = cursor.rowcount == 1
                db.commit()
                return accepted
            except Exception:
                db.rollback()
                raise

    def purge_expired(self, *, limit: int = 1000) -> int:
        """Delete a bounded batch of expired references for storage maintenance."""
        if type(limit) is not int or not 1 <= limit <= 10_000:
            raise ValueError("approval_purge_limit_out_of_range")
        now = self._now()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                cursor = db.execute(
                    """DELETE FROM owner_cloud_approvals
                       WHERE rowid IN (
                           SELECT rowid FROM owner_cloud_approvals
                           WHERE expires_at <= ?
                           ORDER BY expires_at ASC
                           LIMIT ?
                       )""",
                    (now, limit),
                )
                deleted = cursor.rowcount
                db.commit()
                return deleted
            except Exception:
                db.rollback()
                raise

    def revoke(self, *, principal: Principal, approval_reference: str) -> bool:
        """Invalidate an unused approval reference for its authenticated owner."""
        try:
            owner_id = self._principal_id(principal)
        except PermissionError:
            return False
        if (
            not isinstance(approval_reference, str)
            or not approval_reference or len(approval_reference) > 256
        ):
            return False
        now = self._now()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                cursor = db.execute(
                    """UPDATE owner_cloud_approvals SET consumed_at = ?
                       WHERE approval_hash = ? AND owner_hash = ?
                         AND consumed_at IS NULL AND expires_at > ?""",
                    (
                        now, self._digest(approval_reference),
                        self._digest(owner_id), now,
                    ),
                )
                changed = cursor.rowcount == 1
                db.commit()
                return changed
            except Exception:
                db.rollback()
                raise

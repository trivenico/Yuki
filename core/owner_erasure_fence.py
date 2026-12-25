"""Durable owner tombstones and a shared write fence for account erasure.

This module is a narrow authorization primitive, not a complete erasure workflow.
Every owner-data writer and backup/restore path must use owner_write_guard before
it can claim that a tombstone prevents resurrection. The ledger never deletes data.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
from pathlib import Path
import sqlite3
from typing import Iterator

from core.sqlite_file_security import prepare_private_sqlite_path


class OwnerErasureFenceError(RuntimeError):
    """Base error for durable owner-erasure fencing."""


class OwnerErasureTombstoned(OwnerErasureFenceError):
    """The owner has an erasure tombstone; data access is denied."""


class OwnerErasureFence:
    """SQLite-backed permanent tombstones serialized with guarded owner writes.

    Store only a SHA-256 digest of the authenticated owner identifier. The
    caller remains responsible for deriving owner_id from a verified principal.
    """

    def __init__(self, database_path: str | Path):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("erasure_fence_database_path_required")
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                """CREATE TABLE IF NOT EXISTS owner_erasure_tombstones (
                    owner_digest TEXT PRIMARY KEY,
                    request_digest TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )"""
            )

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=10000")
            db.execute("PRAGMA foreign_keys=ON")
            yield db
        finally:
            db.close()

    @staticmethod
    def _digest(value: str, field: str) -> str:
        if (not isinstance(value, str) or not value.strip() or len(value) > 256
                or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError(f"{field}_invalid")
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    def create_tombstone(self, *, owner_id: str, request_id: str) -> bool:
        """Permanently fence an owner; return False for an identical replay."""
        owner = self._digest(owner_id, "owner_id")
        request = self._digest(request_id, "request_id")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT request_digest FROM owner_erasure_tombstones WHERE owner_digest=?",
                    (owner,),
                ).fetchone()
                if row is not None:
                    if row["request_digest"] != request:
                        raise OwnerErasureFenceError("owner_erasure_request_conflict")
                    db.commit()
                    return False
                db.execute(
                    "INSERT INTO owner_erasure_tombstones(owner_digest, request_digest) VALUES (?, ?)",
                    (owner, request),
                )
                db.commit()
                return True
            except Exception:
                db.rollback()
                raise

    def is_tombstoned(self, *, owner_id: str) -> bool:
        owner = self._digest(owner_id, "owner_id")
        with self._connect() as db:
            row = db.execute(
                "SELECT 1 FROM owner_erasure_tombstones WHERE owner_digest=?",
                (owner,),
            ).fetchone()
        return row is not None

    @contextmanager
    def owner_read_guard(self, *, owner_id: str) -> Iterator[None]:
        """Serialize an owner read with tombstone creation and reject erased owners."""
        owner = self._digest(owner_id, "owner_id")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                if db.execute(
                    "SELECT 1 FROM owner_erasure_tombstones WHERE owner_digest=?",
                    (owner,),
                ).fetchone() is not None:
                    raise OwnerErasureTombstoned("owner_erasure_tombstone_blocks_read")
                yield
                db.commit()
            except Exception:
                db.rollback()
                raise

    @contextmanager
    def owner_cleanup_guard(self, *, owner_id: str) -> Iterator[None]:
        """Serialize bounded cleanup with tombstone creation, allowing cleanup.

        This guard does not authorize new owner data. It exists for terminal
        lease/generation bookkeeping that must remain possible after erasure
        starts. Callers must still inspect the tombstone while holding it.
        """
        self._digest(owner_id, "owner_id")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield
                db.commit()
            except Exception:
                db.rollback()
                raise

    @contextmanager
    def owner_write_guard(self, *, owner_id: str) -> Iterator[None]:
        """Hold the ledger write lock across one bounded owner-data operation.

        Tombstone creation takes the same SQLite write lock. Therefore either a
        guarded operation finishes before the tombstone commits, or it observes
        the committed tombstone and is rejected. Do not hold this guard around
        network calls or long-running jobs.
        """
        owner = self._digest(owner_id, "owner_id")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT 1 FROM owner_erasure_tombstones WHERE owner_digest=?",
                    (owner,),
                ).fetchone()
                if row is not None:
                    raise OwnerErasureTombstoned("owner_erasure_tombstone_blocks_write")
                yield
                db.commit()
            except Exception:
                db.rollback()
                raise

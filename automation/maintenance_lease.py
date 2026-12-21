"""SQLite-backed, fenced single-leader leases for private Yuki maintenance workers.

The lease database is shared by application processes on one host/volume. It is
not a distributed consensus system and must not be used across hosts unless the
SQLite file is on a filesystem with reliable SQLite locking semantics.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import math
import secrets
import sqlite3
import time
from contextlib import closing
from typing import Any

from core.sqlite_file_security import prepare_private_sqlite_path


class MaintenanceLeaseError(RuntimeError):
    """A maintenance lease could not be safely acquired or released."""


@dataclass(frozen=True)
class MaintenanceLease:
    name: str
    holder_id: str
    generation: int
    expires_at: float


class SQLiteMaintenanceLeaseStore:
    """Atomically grant one process a renewable lease with a fencing generation."""

    def __init__(self, database_path: str):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path_required")
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS maintenance_leases (
                    lease_name TEXT PRIMARY KEY,
                    holder_hash TEXT NOT NULL,
                    generation INTEGER NOT NULL CHECK(generation > 0),
                    expires_at REAL NOT NULL
                )
            """)
            db.commit()

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        return db

    @staticmethod
    def _is_finite_number(value: int | float) -> bool:
        try:
            return math.isfinite(float(value))
        except (OverflowError, TypeError, ValueError):
            return False

    @staticmethod
    def _validate(name: str, holder_id: str, ttl_seconds: float) -> None:
        if not isinstance(name, str) or not name.strip() or len(name) > 120 or "\x00" in name:
            raise ValueError("lease_name_invalid")
        if not isinstance(holder_id, str) or not holder_id or len(holder_id) > 200 or "\x00" in holder_id:
            raise ValueError("lease_holder_invalid")
        if (
            isinstance(ttl_seconds, bool)
            or not isinstance(ttl_seconds, (int, float))
            or not SQLiteMaintenanceLeaseStore._is_finite_number(ttl_seconds)
            or not 5 <= ttl_seconds <= 86400
        ):
            raise ValueError("lease_ttl_out_of_range")

    @staticmethod
    def _validate_clock(current: float) -> None:
        if (
            isinstance(current, bool)
            or not isinstance(current, (int, float))
            or not SQLiteMaintenanceLeaseStore._is_finite_number(current)
        ):
            raise ValueError("lease_clock_invalid")

    @staticmethod
    def _validate_lease_generation(lease: MaintenanceLease) -> None:
        if type(lease.generation) is not int or lease.generation < 1:
            raise ValueError("lease_generation_invalid")
        if (
            isinstance(lease.expires_at, bool)
            or not isinstance(lease.expires_at, (int, float))
            or not SQLiteMaintenanceLeaseStore._is_finite_number(lease.expires_at)
        ):
            raise ValueError("lease_expiry_invalid")

    @staticmethod
    def _holder_hash(holder_id: str) -> str:
        return hashlib.sha256(holder_id.encode("utf-8")).hexdigest()

    def try_acquire(
        self, name: str, holder_id: str, *, ttl_seconds: float = 900,
        now: float | None = None,
    ) -> MaintenanceLease | None:
        self._validate(name, holder_id, ttl_seconds)
        current = time.time() if now is None else now
        self._validate_clock(current)
        expires = float(current) + float(ttl_seconds)
        if not SQLiteMaintenanceLeaseStore._is_finite_number(expires):
            raise ValueError("lease_clock_invalid")
        holder_hash = self._holder_hash(holder_id)
        with closing(self._connect()) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT holder_hash, generation, expires_at FROM maintenance_leases WHERE lease_name=?",
                    (name,),
                ).fetchone()
                if row is not None and row["expires_at"] > current and row["holder_hash"] != holder_hash:
                    db.rollback()
                    return None
                if row is None:
                    generation = 1
                    db.execute(
                        "INSERT INTO maintenance_leases(lease_name,holder_hash,generation,expires_at) VALUES(?,?,?,?)",
                        (name, holder_hash, generation, expires),
                    )
                else:
                    generation = int(row["generation"])
                    # Every takeover after expiry advances the fencing token,
                    # including reacquisition by the same process identity.
                    if row["expires_at"] <= current or row["holder_hash"] != holder_hash:
                        generation += 1
                    db.execute(
                        "UPDATE maintenance_leases SET holder_hash=?,generation=?,expires_at=? WHERE lease_name=?",
                        (holder_hash, generation, expires, name),
                    )
                db.commit()
                return MaintenanceLease(name, holder_id, generation, expires)
            except Exception:
                db.rollback()
                raise

    def renew(
        self, lease: MaintenanceLease, *, ttl_seconds: float = 900,
        now: float | None = None,
    ) -> MaintenanceLease | None:
        if not isinstance(lease, MaintenanceLease):
            raise TypeError("maintenance_lease_required")
        self._validate(lease.name, lease.holder_id, ttl_seconds)
        self._validate_lease_generation(lease)
        current = time.time() if now is None else now
        self._validate_clock(current)
        expires = float(current) + float(ttl_seconds)
        if not math.isfinite(expires):
            raise ValueError("lease_clock_invalid")
        holder_hash = self._holder_hash(lease.holder_id)
        with closing(self._connect()) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                cursor = db.execute(
                    "UPDATE maintenance_leases SET expires_at=? "
                    "WHERE lease_name=? AND holder_hash=? AND generation=? AND expires_at>?",
                    (expires, lease.name, holder_hash, lease.generation, current),
                )
                if cursor.rowcount != 1:
                    db.rollback()
                    return None
                db.commit()
                return MaintenanceLease(lease.name, lease.holder_id, lease.generation, expires)
            except Exception:
                db.rollback()
                raise

    def is_current(self, lease: MaintenanceLease, *, now: float | None = None) -> bool:
        """Check that a lease generation is still current and unexpired.

        This is an observation, not an atomic fence for writes to another
        database. Callers must not treat it as cross-store transaction safety.
        """
        if not isinstance(lease, MaintenanceLease):
            raise TypeError("maintenance_lease_required")
        self._validate(lease.name, lease.holder_id, 5)
        current = time.time() if now is None else now
        self._validate_lease_generation(lease)
        self._validate_clock(current)
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT holder_hash, generation, expires_at FROM maintenance_leases WHERE lease_name=?",
                (lease.name,),
            ).fetchone()
        return bool(
            row is not None
            and row["holder_hash"] == self._holder_hash(lease.holder_id)
            and row["generation"] == lease.generation
            and row["expires_at"] > current
        )

    def release(self, lease: MaintenanceLease) -> bool:
        if not isinstance(lease, MaintenanceLease):
            raise TypeError("maintenance_lease_required")
        self._validate(lease.name, lease.holder_id, 5)
        self._validate_lease_generation(lease)
        with closing(self._connect()) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                cursor = db.execute(
                    "DELETE FROM maintenance_leases WHERE lease_name=? AND holder_hash=? AND generation=?",
                    (lease.name, self._holder_hash(lease.holder_id), lease.generation),
                )
                db.commit()
                return cursor.rowcount == 1
            except Exception:
                db.rollback()
                raise

    @staticmethod
    def new_holder_id() -> str:
        """Return an unguessable process-local holder identity."""
        return secrets.token_urlsafe(32)

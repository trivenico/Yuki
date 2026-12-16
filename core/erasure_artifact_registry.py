"""Owner-scoped inventory and evidence ledger for derived erasure artifacts.

This registry records exports, logs, backups, snapshots and replicas. It does
not delete remote objects. Only trusted storage adapters may acknowledge
deletion, and every acknowledgement is bound to the owner, request, destination
and artifact digest. Missing inventory or adapter evidence is never success.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import hashlib
import re
import sqlite3
import time
from typing import Callable

from core.sqlite_file_security import prepare_private_sqlite_path


CATEGORIES = frozenset({"export", "log", "backup", "snapshot", "replica", "wal", "journal"})
_STATES = frozenset({"pending", "deleted", "retained"})
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")


class ErasureArtifactError(RuntimeError):
    """Base error for derived-artifact erasure evidence."""


class ErasureArtifactValidationError(ValueError):
    """Invalid inventory or evidence input."""


def _identifier(value: str, name: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ErasureArtifactValidationError(f"{name}_invalid")
    return value


def _digest(value: str, name: str) -> str:
    if not isinstance(value, str) or len(value) > 4096:
        raise ErasureArtifactValidationError(f"{name}_invalid")
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class ErasureArtifactRegistry:
    """Durable inventory for one erasure database; stores digests, not paths/URLs."""

    def __init__(self, database_path: str | Path, *, clock: Callable[[], float] = time.time):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ErasureArtifactValidationError("database_path_required")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._clock = clock
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS erasure_artifacts (
                    owner_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    destination_id TEXT NOT NULL,
                    artifact_digest TEXT NOT NULL,
                    category TEXT NOT NULL CHECK(category IN
                        ('export','log','backup','snapshot','replica','wal','journal')),
                    required INTEGER NOT NULL CHECK(required IN (0,1)),
                    state TEXT NOT NULL CHECK(state IN ('pending','deleted','retained')),
                    retention_until REAL,
                    legal_hold_ref TEXT,
                    evidence_digest TEXT,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(owner_id, request_id, destination_id, artifact_digest)
                );
                CREATE INDEX IF NOT EXISTS idx_erasure_artifacts_request
                    ON erasure_artifacts(owner_id, request_id, state, category);
                CREATE TABLE IF NOT EXISTS erasure_artifact_destinations (
                    owner_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    destination_id TEXT NOT NULL,
                    category TEXT NOT NULL CHECK(category IN
                        ('export','log','backup','snapshot','replica','wal','journal')),
                    inventory_complete INTEGER NOT NULL CHECK(inventory_complete IN (0,1)),
                    inventory_evidence_digest TEXT,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(owner_id, request_id, destination_id)
                );
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA busy_timeout=10000")
            yield db
        finally:
            db.close()

    def register_destination(
        self, *, owner_id: str, request_id: str, destination_id: str,
        category: str, inventory_complete: bool, inventory_evidence: str,
    ) -> dict:
        """Record a trusted scanner's complete inventory for one destination."""
        owner = _identifier(owner_id, "owner_id")
        request = _identifier(request_id, "request_id")
        destination = _identifier(destination_id, "destination_id")
        if category not in CATEGORIES or type(inventory_complete) is not bool:
            raise ErasureArtifactValidationError("destination_inventory_invalid")
        if not inventory_evidence or len(inventory_evidence) > 4096:
            raise ErasureArtifactValidationError("inventory_evidence_required")
        digest = _digest(inventory_evidence, "inventory_evidence")
        now = self._clock()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                prior = db.execute(
                    "SELECT category,inventory_complete,inventory_evidence_digest "
                    "FROM erasure_artifact_destinations WHERE owner_id=? AND request_id=? AND destination_id=?",
                    (owner, request, destination),
                ).fetchone()
                if prior and (prior["category"] != category or
                              prior["inventory_evidence_digest"] != digest):
                    raise ErasureArtifactError("destination_inventory_conflict")
                db.execute(
                    "INSERT INTO erasure_artifact_destinations VALUES(?,?,?,?,?,?,?) "
                    "ON CONFLICT(owner_id,request_id,destination_id) DO UPDATE SET "
                    "inventory_complete=excluded.inventory_complete,updated_at=excluded.updated_at",
                    (owner, request, destination, category, int(inventory_complete), digest, now),
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"destination_id": destination, "inventory_complete": inventory_complete}

    def record_artifact(
        self, *, owner_id: str, request_id: str, destination_id: str,
        category: str, artifact_locator: str, required: bool = True,
        retention_until: float | None = None, legal_hold_ref: str | None = None,
    ) -> dict:
        """Record a discovered object without retaining its raw path, URL or name."""
        owner = _identifier(owner_id, "owner_id")
        request = _identifier(request_id, "request_id")
        destination = _identifier(destination_id, "destination_id")
        if category not in CATEGORIES or type(required) is not bool:
            raise ErasureArtifactValidationError("artifact_policy_invalid")
        if retention_until is not None and (type(retention_until) not in (int, float) or retention_until < 0):
            raise ErasureArtifactValidationError("retention_deadline_invalid")
        if legal_hold_ref is not None:
            legal_hold_ref = _identifier(legal_hold_ref, "legal_hold_ref")
        artifact = _digest(artifact_locator, "artifact_locator")
        now = self._clock()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                destination_row = db.execute(
                    "SELECT category FROM erasure_artifact_destinations "
                    "WHERE owner_id=? AND request_id=? AND destination_id=?",
                    (owner, request, destination),
                ).fetchone()
                if destination_row is None or destination_row["category"] != category:
                    raise ErasureArtifactError("destination_not_registered")
                existing = db.execute(
                    "SELECT category,required,retention_until,legal_hold_ref FROM erasure_artifacts "
                    "WHERE owner_id=? AND request_id=? AND destination_id=? AND artifact_digest=?",
                    (owner, request, destination, artifact),
                ).fetchone()
                if existing:
                    if (existing["category"] != category or bool(existing["required"]) != required
                            or existing["retention_until"] != retention_until
                            or existing["legal_hold_ref"] != legal_hold_ref):
                        raise ErasureArtifactError("artifact_policy_conflict")
                else:
                    db.execute(
                        "INSERT INTO erasure_artifacts VALUES(?,?,?,?,?,?,'retained' if ? else 'pending',?,?,NULL,?)",
                        (owner, request, destination, artifact, category, int(required),
                         bool(legal_hold_ref), retention_until, legal_hold_ref, now),
                    )
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"artifact_digest": artifact, "state": "retained" if legal_hold_ref else "pending"}

    def acknowledge_deleted(
        self, *, owner_id: str, request_id: str, destination_id: str,
        artifact_digest: str, evidence: str,
    ) -> dict:
        """Accept a trusted adapter receipt; never accept a caller's raw assertion."""
        owner = _identifier(owner_id, "owner_id")
        request = _identifier(request_id, "request_id")
        destination = _identifier(destination_id, "destination_id")
        if not isinstance(artifact_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", artifact_digest):
            raise ErasureArtifactValidationError("artifact_digest_invalid")
        evidence_digest = _digest(evidence, "deletion_evidence")
        now = self._clock()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT state,legal_hold_ref FROM erasure_artifacts WHERE owner_id=? AND request_id=? "
                    "AND destination_id=? AND artifact_digest=?",
                    (owner, request, destination, artifact_digest),
                ).fetchone()
                if row is None:
                    raise ErasureArtifactError("artifact_not_in_owner_inventory")
                if row["legal_hold_ref"]:
                    raise ErasureArtifactError("legal_hold_prevents_deletion_acknowledgement")
                if row["state"] == "deleted":
                    db.commit()
                    return {"state": "deleted", "idempotent_replay": True}
                db.execute(
                    "UPDATE erasure_artifacts SET state='deleted',evidence_digest=?,updated_at=? "
                    "WHERE owner_id=? AND request_id=? AND destination_id=? AND artifact_digest=?",
                    (evidence_digest, now, owner, request, destination, artifact_digest),
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"state": "deleted", "idempotent_replay": False}

    def summary(self, *, owner_id: str, request_id: str) -> dict:
        owner = _identifier(owner_id, "owner_id")
        request = _identifier(request_id, "request_id")
        with self._connect() as db:
            destinations = db.execute(
                "SELECT COUNT(*) total, SUM(inventory_complete) complete FROM erasure_artifact_destinations "
                "WHERE owner_id=? AND request_id=?", (owner, request),
            ).fetchone()
            counts = {state: 0 for state in _STATES}
            rows = db.execute(
                "SELECT state,COUNT(*) count FROM erasure_artifacts "
                "WHERE owner_id=? AND request_id=? GROUP BY state", (owner, request),
            ).fetchall()
            counts.update({row["state"]: row["count"] for row in rows})
            required_pending = db.execute(
                "SELECT COUNT(*) FROM erasure_artifacts WHERE owner_id=? AND request_id=? "
                "AND required=1 AND state!='deleted' AND "
                "(legal_hold_ref IS NULL OR retention_until IS NULL OR retention_until>?)",
                (owner, request, self._clock()),
            ).fetchone()[0]
            expired_holds = db.execute(
                "SELECT COUNT(*) FROM erasure_artifacts WHERE owner_id=? AND request_id=? "
                "AND state='retained' AND retention_until IS NOT NULL AND retention_until<=?",
                (owner, request, self._clock()),
            ).fetchone()[0]
        total_destinations = destinations["total"] or 0
        complete_destinations = destinations["complete"] or 0
        inventory_complete = total_destinations > 0 and total_destinations == complete_destinations
        return {
            "inventory_complete": inventory_complete,
            "destinations": total_destinations,
            "destinations_incomplete": total_destinations - complete_destinations,
            **counts,
            "required_pending": required_pending,
            "expired_holds": expired_holds,
            "verified": inventory_complete and required_pending == 0 and expired_holds == 0,
        }

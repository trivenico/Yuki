"""Owner-scoped inventory and evidence ledger for derived erasure artifacts.

This registry records exports, logs, backups, snapshots, WAL files and replicas.
It never deletes remote objects itself. Trusted storage adapters must supply
inventory and deletion evidence while the matching account-erasure work fence
is active. Raw paths, URLs and object names are never persisted.

Destination fence callbacks are security-critical host integrations, not
ordinary receipt validators. They must bind evidence to the exact owner,
request, destination and category; identify a unique, non-reusable monotonic
fence generation; and verify against the provider's authoritative state that
writes are denied for that generation. The status verifier must reject stale,
replayed, superseded, released or ambiguous generations and return literal
True only while the provider-side deny-write control remains effective.
A local registry digest or callback result cannot itself fence a remote writer.
Providers without enforceable generation fencing and authoritative status
readback are unsupported and must remain unregistered.
"""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import hashlib
import math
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
    if (not isinstance(value, str) or not value.strip() or len(value) > 200
            or any(ord(char) < 32 for char in value)):
        raise ErasureArtifactValidationError(f"{name}_invalid")
    return value.strip()


def _safe_id(value: str, name: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ErasureArtifactValidationError(f"{name}_invalid")
    return value


def _digest(value: str, name: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 4096:
        raise ErasureArtifactValidationError(f"{name}_invalid")
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class ErasureArtifactRegistry:
    """Durable artifact inventory bound to the exact owner work-fence store."""

    def __init__(
        self, database_path: str | Path, *, work_fence_store,
        inventory_verifier: Callable[..., bool],
        deletion_receipt_verifier: Callable[..., bool],
        destination_fence_verifier: Callable[..., bool],
        destination_fence_status_verifier: Callable[..., bool],
        clock: Callable[[], float] = time.time,
    ):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ErasureArtifactValidationError("database_path_required")
        if work_fence_store is None or not callable(
            getattr(work_fence_store, "is_owner_work_fenced", None)
        ):
            raise ErasureArtifactValidationError("trusted_work_fence_store_required")
        if (not callable(inventory_verifier) or not callable(deletion_receipt_verifier)
                or not callable(destination_fence_verifier)
                or not callable(destination_fence_status_verifier)):
            raise ErasureArtifactValidationError("trusted_evidence_verifiers_required")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.work_fence_store = work_fence_store
        self.inventory_verifier = inventory_verifier
        self.deletion_receipt_verifier = deletion_receipt_verifier
        self.destination_fence_verifier = destination_fence_verifier
        self.destination_fence_status_verifier = destination_fence_status_verifier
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
                    ON erasure_artifacts(owner_id, request_id, category, state);
                CREATE TABLE IF NOT EXISTS erasure_artifact_expected_destinations (
                    owner_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    destination_id TEXT NOT NULL,
                    category TEXT NOT NULL CHECK(category IN
                        ('export','log','backup','snapshot','replica','wal','journal')),
                    required INTEGER NOT NULL CHECK(required IN (0,1)),
                    PRIMARY KEY(owner_id, request_id, destination_id)
                );
                CREATE TABLE IF NOT EXISTS erasure_artifact_destinations (
                    owner_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    destination_id TEXT NOT NULL,
                    category TEXT NOT NULL CHECK(category IN
                        ('export','log','backup','snapshot','replica','wal','journal')),
                    inventory_complete INTEGER NOT NULL CHECK(inventory_complete IN (0,1)),
                    inventory_evidence_digest TEXT NOT NULL,
                    writer_fence_evidence_digest TEXT,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(owner_id, request_id, destination_id)
                );
                CREATE TABLE IF NOT EXISTS erasure_artifact_category_seals (
                    owner_id TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    category TEXT NOT NULL CHECK(category IN
                        ('export','log','backup','snapshot','replica','wal','journal')),
                    sealed_at REAL NOT NULL,
                    PRIMARY KEY(owner_id, request_id, category)
                );
            """)
            destination_columns = {row["name"] for row in db.execute(
                "PRAGMA table_info(erasure_artifact_destinations)"
            ).fetchall()}
            if "writer_fence_evidence_digest" not in destination_columns:
                db.execute(
                    "ALTER TABLE erasure_artifact_destinations "
                    "ADD COLUMN writer_fence_evidence_digest TEXT"
                )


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

    def _fenced(self, owner: str, request: str) -> None:
        if self.work_fence_store.is_owner_work_fenced(
            owner_id=owner, request_id=request
        ) is not True:
            raise PermissionError("matching_owner_work_fence_required")

    @staticmethod
    def _ensure_categories_open(db, owner: str, request: str, categories) -> None:
        selected = tuple(sorted(set(categories)))
        if not selected:
            raise ErasureArtifactValidationError("categories_invalid")
        marks = ",".join("?" for _ in selected)
        sealed = db.execute(
            f"SELECT category FROM erasure_artifact_category_seals "
            f"WHERE owner_id=? AND request_id=? AND category IN ({marks}) LIMIT 1",
            (owner, request, *selected),
        ).fetchone()
        if sealed is not None:
            raise ErasureArtifactError("artifact_category_inventory_sealed")

    def seal_categories(
        self, *, owner_id: str, request_id: str,
        categories: set[str] | frozenset[str],
    ) -> dict:
        """Atomically freeze verified categories against late inventory mutation."""
        owner = _identifier(owner_id, "owner_id")
        request = _identifier(request_id, "request_id")
        selected = tuple(sorted(set(categories)))
        if not selected or any(category not in CATEGORIES for category in selected):
            raise ErasureArtifactValidationError("categories_invalid")
        self._fenced(owner, request)
        marks = ",".join("?" for _ in selected)
        now = self._clock()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                destinations = db.execute(
                    f"SELECT e.destination_id,e.category,d.inventory_complete,"
                    f"d.writer_fence_evidence_digest FROM erasure_artifact_expected_destinations e "
                    f"LEFT JOIN erasure_artifact_destinations d "
                    f"ON d.owner_id=e.owner_id AND d.request_id=e.request_id "
                    f"AND d.destination_id=e.destination_id "
                    f"WHERE e.owner_id=? AND e.request_id=? AND e.category IN ({marks}) "
                    f"AND e.required=1",
                    (owner, request, *selected),
                ).fetchall()
                covered_categories = {destination["category"] for destination in destinations}
                missing_categories = set(selected) - covered_categories
                if missing_categories:
                    raise ErasureArtifactError("artifact_inventory_not_verified")
                for destination in destinations:
                    fence_digest = destination["writer_fence_evidence_digest"]
                    if (not destination["inventory_complete"] or not fence_digest):
                        raise ErasureArtifactError("artifact_inventory_not_verified")
                    try:
                        current = self.destination_fence_status_verifier(
                            owner, request, destination["destination_id"],
                            destination["category"], fence_digest,
                        ) is True
                    except Exception:
                        current = False
                    if not current:
                        raise ErasureArtifactError("artifact_inventory_not_verified")
                pending = db.execute(
                    f"SELECT COUNT(*) FROM erasure_artifacts WHERE owner_id=? AND request_id=? "
                    f"AND category IN ({marks}) AND required=1 AND state!='deleted'",
                    (owner, request, *selected),
                ).fetchone()[0]
                if pending:
                    raise ErasureArtifactError("artifact_deletion_not_verified")
                db.executemany(
                    "INSERT OR IGNORE INTO erasure_artifact_category_seals "
                    "(owner_id,request_id,category,sealed_at) VALUES(?,?,?,?)",
                    [(owner, request, category, now) for category in selected],
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"sealed_categories": list(selected), "verified": True}

    def expect_destination(
        self, *, owner_id: str, request_id: str, destination_id: str,
        category: str, required: bool = True,
    ) -> dict:
        """Declare a destination from trusted deployment configuration before scanning."""
        owner = _identifier(owner_id, "owner_id")
        request = _identifier(request_id, "request_id")
        destination = _safe_id(destination_id, "destination_id")
        self._fenced(owner, request)
        if category not in CATEGORIES or required is not True:
            raise ErasureArtifactValidationError("every_erasure_destination_must_be_required")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._ensure_categories_open(db, owner, request, {category})
                row = db.execute(
                    "SELECT category,required FROM erasure_artifact_expected_destinations "
                    "WHERE owner_id=? AND request_id=? AND destination_id=?",
                    (owner, request, destination),
                ).fetchone()
                if row and (row["category"] != category or bool(row["required"]) != required):
                    raise ErasureArtifactError("expected_destination_conflict")
                db.execute(
                    "INSERT OR IGNORE INTO erasure_artifact_expected_destinations VALUES(?,?,?,?,?)",
                    (owner, request, destination, category, int(required)),
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"destination_id": destination, "required": required}

    def register_destination(
        self, *, owner_id: str, request_id: str, destination_id: str,
        category: str, inventory_complete: bool, inventory_evidence: str,
        writer_fence_evidence: str,
    ) -> dict:
        """Record a trusted scanner's complete inventory for one destination."""
        owner = _identifier(owner_id, "owner_id")
        request = _identifier(request_id, "request_id")
        destination = _identifier(destination_id, "destination_id")
        self._fenced(owner, request)
        if category not in CATEGORIES or type(inventory_complete) is not bool:
            raise ErasureArtifactValidationError("destination_inventory_invalid")
        digest = _digest(inventory_evidence, "inventory_evidence")
        fence_digest = _digest(writer_fence_evidence, "writer_fence_evidence")
        try:
            writer_fenced = self.destination_fence_verifier(
                owner, request, destination, category, writer_fence_evidence
            ) is True
        except Exception:
            writer_fenced = False
        if not writer_fenced:
            raise ErasureArtifactError("destination_writer_fence_unverified")
        try:
            valid_evidence = self.inventory_verifier(
                owner, request, destination, category, inventory_complete,
                writer_fence_evidence, inventory_evidence
            ) is True
        except Exception:
            valid_evidence = False
        if not valid_evidence:
            raise ErasureArtifactError("inventory_evidence_unverified")
        now = self._clock()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._ensure_categories_open(db, owner, request, {category})
                prior = db.execute(
                    "SELECT category,inventory_evidence_digest,writer_fence_evidence_digest FROM erasure_artifact_destinations "
                    "WHERE owner_id=? AND request_id=? AND destination_id=?",
                    (owner, request, destination),
                ).fetchone()
                expected = db.execute(
                    "SELECT category,required FROM erasure_artifact_expected_destinations "
                    "WHERE owner_id=? AND request_id=? AND destination_id=?",
                    (owner, request, destination),
                ).fetchone()
                if expected is None or expected["category"] != category or expected["required"] != 1:
                    raise ErasureArtifactError("destination_not_expected_by_trusted_inventory")
                if prior and prior["category"] != category:
                    raise ErasureArtifactError("destination_inventory_conflict")
                db.execute(
                    "INSERT INTO erasure_artifact_destinations "
                    "(owner_id,request_id,destination_id,category,inventory_complete,"
                    "inventory_evidence_digest,writer_fence_evidence_digest,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(owner_id,request_id,destination_id) DO UPDATE SET "
                    "inventory_complete=excluded.inventory_complete,"
                    "inventory_evidence_digest=excluded.inventory_evidence_digest,"
                    "writer_fence_evidence_digest=excluded.writer_fence_evidence_digest,"
                    "updated_at=excluded.updated_at",
                    (owner, request, destination, category, int(inventory_complete),
                     digest, fence_digest, now),
                )
                db.commit()
            except Exception:
                db.rollback()
                raise
        return {"destination_id": destination, "inventory_complete": inventory_complete}

    def _destination_fence_current(
        self, owner: str, request: str, destination: str, category: str,
        fence_digest: str | None,
    ) -> bool:
        if not fence_digest:
            return False
        try:
            return self.destination_fence_status_verifier(
                owner, request, destination, category, fence_digest
            ) is True
        except Exception:
            return False

    def record_artifact(
        self, *, owner_id: str, request_id: str, destination_id: str,
        category: str, artifact_locator: str, required: bool = True,
        retention_until: float | None = None, legal_hold_ref: str | None = None,
    ) -> dict:
        """Record a discovered object without retaining its raw path, URL or name."""
        owner = _identifier(owner_id, "owner_id")
        request = _identifier(request_id, "request_id")
        destination = _identifier(destination_id, "destination_id")
        self._fenced(owner, request)
        if category not in CATEGORIES or required is not True:
            raise ErasureArtifactValidationError("every_discovered_artifact_must_be_required")
        if retention_until is not None and (
            type(retention_until) not in (int, float)
            or (type(retention_until) is float and not math.isfinite(retention_until))
            or retention_until < 0
        ):
            raise ErasureArtifactValidationError("retention_deadline_invalid")
        if legal_hold_ref is not None:
            legal_hold_ref = _safe_id(legal_hold_ref, "legal_hold_ref")
            if retention_until is None:
                raise ErasureArtifactValidationError("legal_hold_retention_deadline_required")
        artifact = _digest(artifact_locator, "artifact_locator")
        now = self._clock()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                self._ensure_categories_open(db, owner, request, {category})
                destination_row = db.execute(
                    "SELECT category,inventory_complete,writer_fence_evidence_digest "
                    "FROM erasure_artifact_destinations "
                    "WHERE owner_id=? AND request_id=? AND destination_id=?",
                    (owner, request, destination),
                ).fetchone()
                if destination_row is None or destination_row["category"] != category:
                    raise ErasureArtifactError("destination_not_registered")
                if (
                    not destination_row["inventory_complete"]
                    or not self._destination_fence_current(
                        owner, request, destination, category,
                        destination_row["writer_fence_evidence_digest"],
                    )
                ):
                    raise ErasureArtifactError("destination_writer_fence_inactive")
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
                    state = "retained" if legal_hold_ref else "pending"
                    db.execute(
                        "INSERT INTO erasure_artifacts VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (owner, request, destination, artifact, category, int(required),
                         state, retention_until, legal_hold_ref, None, now),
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
        """Accept a trusted adapter receipt bound to the exact inventory row."""
        owner = _identifier(owner_id, "owner_id")
        request = _identifier(request_id, "request_id")
        destination = _identifier(destination_id, "destination_id")
        self._fenced(owner, request)
        if not isinstance(artifact_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", artifact_digest):
            raise ErasureArtifactValidationError("artifact_digest_invalid")
        with self._connect() as db:
            prior = db.execute(
                "SELECT state,category FROM erasure_artifacts WHERE owner_id=? AND request_id=? "
                "AND destination_id=? AND artifact_digest=?",
                (owner, request, destination, artifact_digest),
            ).fetchone()
        if prior is None:
            raise ErasureArtifactError("artifact_not_in_owner_inventory")
        if prior["state"] == "deleted":
            return {"state": "deleted", "idempotent_replay": True}
        evidence_digest = _digest(evidence, "deletion_evidence")
        try:
            valid_receipt = self.deletion_receipt_verifier(
                owner, request, destination, artifact_digest, evidence
            ) is True
        except Exception:
            valid_receipt = False
        if not valid_receipt:
            raise ErasureArtifactError("deletion_receipt_unverified")
        now = self._clock()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT state,legal_hold_ref,category FROM erasure_artifacts WHERE owner_id=? AND request_id=? "
                    "AND destination_id=? AND artifact_digest=?",
                    (owner, request, destination, artifact_digest),
                ).fetchone()
                if row is None:
                    raise ErasureArtifactError("artifact_not_in_owner_inventory")
                if row["state"] == "deleted":
                    db.commit()
                    return {"state": "deleted", "idempotent_replay": True}
                self._ensure_categories_open(db, owner, request, {prior["category"]})
                destination_row = db.execute(
                    "SELECT inventory_complete,writer_fence_evidence_digest FROM "
                    "erasure_artifact_destinations WHERE owner_id=? AND request_id=? "
                    "AND destination_id=? AND category=?",
                    (owner, request, destination, row["category"]),
                ).fetchone()
                if (
                    destination_row is None
                    or not destination_row["inventory_complete"]
                    or not self._destination_fence_current(
                        owner, request, destination, row["category"],
                        destination_row["writer_fence_evidence_digest"],
                    )
                ):
                    raise ErasureArtifactError("destination_writer_fence_inactive")
                if row["legal_hold_ref"]:
                    hold = db.execute(
                        "SELECT retention_until FROM erasure_artifacts WHERE owner_id=? AND request_id=? "
                        "AND destination_id=? AND artifact_digest=?",
                        (owner, request, destination, artifact_digest),
                    ).fetchone()
                    if hold["retention_until"] is None or hold["retention_until"] > now:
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

    def summary(
        self, *, owner_id: str, request_id: str,
        categories: set[str] | frozenset[str] | None = None,
    ) -> dict:
        owner = _identifier(owner_id, "owner_id")
        request = _identifier(request_id, "request_id")
        selected = tuple(sorted(CATEGORIES if categories is None else categories))
        if not selected or any(category not in CATEGORIES for category in selected):
            raise ErasureArtifactValidationError("categories_invalid")
        marks = ",".join("?" for _ in selected)
        with self._connect() as db:
            destination_rows = db.execute(
                f"SELECT e.destination_id,e.category,d.inventory_complete,"
                f"d.writer_fence_evidence_digest FROM erasure_artifact_expected_destinations e "
                f"LEFT JOIN erasure_artifact_destinations d "
                f"ON d.owner_id=e.owner_id AND d.request_id=e.request_id AND d.destination_id=e.destination_id "
                f"WHERE e.owner_id=? AND e.request_id=? AND e.category IN ({marks}) AND e.required=1",
                (owner, request, *selected),
            ).fetchall()
            counts = {state: 0 for state in _STATES}
            rows = db.execute(
                f"SELECT state,COUNT(*) count FROM erasure_artifacts "
                f"WHERE owner_id=? AND request_id=? AND category IN ({marks}) GROUP BY state",
                (owner, request, *selected),
            ).fetchall()
            counts.update({row["state"]: row["count"] for row in rows})
            required_pending = db.execute(
                f"SELECT COUNT(*) FROM erasure_artifacts WHERE owner_id=? AND request_id=? "
                f"AND category IN ({marks}) AND required=1 AND state!='deleted'",
                (owner, request, *selected),
            ).fetchone()[0]
            expired_holds = db.execute(
                f"SELECT COUNT(*) FROM erasure_artifacts WHERE owner_id=? AND request_id=? "
                f"AND category IN ({marks}) AND state='retained' AND retention_until IS NOT NULL AND retention_until<=?",
                (owner, request, *selected, self._clock()),
            ).fetchone()[0]
            seal_rows = db.execute(
                f"SELECT category FROM erasure_artifact_category_seals "
                f"WHERE owner_id=? AND request_id=? AND category IN ({marks})",
                (owner, request, *selected),
            ).fetchall()
        sealed_categories = sorted(row["category"] for row in seal_rows)
        covered_categories = {row["category"] for row in destination_rows}
        missing_categories = sorted(set(selected) - covered_categories)
        total_destinations = len(destination_rows)
        complete_destinations = 0
        for destination_row in destination_rows:
            fence_digest = destination_row["writer_fence_evidence_digest"]
            if not destination_row["inventory_complete"] or not fence_digest:
                continue
            try:
                fence_current = self.destination_fence_status_verifier(
                    owner, request, destination_row["destination_id"],
                    destination_row["category"], fence_digest
                ) is True
            except Exception:
                fence_current = False
            if fence_current:
                complete_destinations += 1
        inventory_complete = (
            not missing_categories and total_destinations > 0
            and total_destinations == complete_destinations
        )
        return {
            "inventory_complete": inventory_complete,
            "missing_categories": missing_categories,
            "sealed_categories": sealed_categories,
            "destinations": total_destinations,
            "destinations_incomplete": total_destinations - complete_destinations,
            **counts,
            "required_pending": required_pending,
            "expired_holds": expired_holds,
            "verified": inventory_complete and required_pending == 0 and expired_holds == 0,
        }

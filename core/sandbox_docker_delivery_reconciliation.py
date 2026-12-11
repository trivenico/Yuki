"""Operator-reviewed inventory and audit trail for ambiguous Docker evidence receipts.

This module deliberately cannot accept evidence, consume challenges, rewrite receipt
states, or make a delivery ID reusable. Operator decisions are annotations only.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
import sqlite3
from pathlib import Path
from typing import Protocol

from core.sqlite_file_security import prepare_private_sqlite_path

_ZERO = "0" * 64
_SHA = re.compile(r"^[a-f0-9]{64}$")


class DeliveryReconciliationAuthorization(Protocol):
    def authorize(self, *, operator_id: str, action: str) -> bool:
        """Return true only for an authenticated, currently authorized operator."""


@dataclass(frozen=True, slots=True)
class UnresolvedDelivery:
    certificate_sha256: str
    delivery_id: str
    envelope_sha256: str
    status: str
    created_at_unix: int
    updated_at_unix: int


class SQLiteDockerDeliveryReconciliation:
    """Read-only receipt inventory plus append-only, hash-chained operator decisions.

    The authorizer is mandatory and evaluated for every operation. Decisions never
    mutate the delivery receipt or challenge ledger. In particular, this service
    cannot mark a receipt accepted or permit reuse of an ambiguous delivery ID.
    """

    _DECISIONS = frozenset({"keep_unresolved", "recommend_retirement"})

    def __init__(self, *, database_path: str | Path,
                 authorization: DeliveryReconciliationAuthorization):
        if not callable(getattr(authorization, "authorize", None)):
            raise TypeError("delivery_reconciliation_authorization_required")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._authorization = authorization
        with closing(self._connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS sandbox_docker_delivery_review_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                certificate_sha256 TEXT NOT NULL,
                delivery_id_hash TEXT NOT NULL,
                envelope_sha256 TEXT NOT NULL,
                observed_status TEXT NOT NULL CHECK(observed_status IN ('started','unknown')),
                decision TEXT NOT NULL CHECK(decision IN ('keep_unresolved','retire_delivery_id')),
                operator_hash TEXT NOT NULL,
                reason_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                previous_hash TEXT NOT NULL,
                event_hash TEXT NOT NULL
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_sandbox_delivery_review_lookup
                ON sandbox_docker_delivery_review_events(certificate_sha256, delivery_id_hash, event_id)""")

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @staticmethod
    def _digest(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @classmethod
    def _event_hash(cls, event: dict) -> str:
        return cls._digest(json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=True))

    def _authorize(self, operator_id: str, action: str) -> None:
        if (type(operator_id) is not str or not operator_id.strip()
                or len(operator_id) > 256 or "\x00" in operator_id):
            raise PermissionError("delivery_reconciliation_operator_invalid")
        try:
            allowed = self._authorization.authorize(operator_id=operator_id, action=action)
        except Exception:
            raise PermissionError("delivery_reconciliation_authorization_failed") from None
        if allowed is not True:
            raise PermissionError("delivery_reconciliation_forbidden")

    def list_unresolved(self, *, operator_id: str, limit: int = 100) -> tuple[UnresolvedDelivery, ...]:
        self._authorize(operator_id, "sandbox.delivery_receipts.inspect")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("delivery_reconciliation_limit_invalid")
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT certificate_sha256,delivery_id,envelope_sha256,status,
                       created_at_unix,updated_at_unix
                FROM sandbox_docker_delivery_receipts
                WHERE status IN ('started','unknown')
                ORDER BY created_at_unix ASC,certificate_sha256 ASC,delivery_id ASC
                LIMIT ?
            """, (limit,)).fetchall()
        return tuple(UnresolvedDelivery(
            certificate_sha256=row["certificate_sha256"],
            delivery_id=row["delivery_id"],
            envelope_sha256=row["envelope_sha256"],
            status=row["status"],
            created_at_unix=row["created_at_unix"],
            updated_at_unix=row["updated_at_unix"],
        ) for row in rows)

    def get_unresolved(self, *, operator_id: str, certificate_sha256: str,
                       delivery_id: str) -> UnresolvedDelivery | None:
        """Fetch one unresolved receipt without relying on a truncated inventory page."""
        self._authorize(operator_id, "sandbox.delivery_receipts.inspect")
        if type(certificate_sha256) is not str or not _SHA.fullmatch(certificate_sha256):
            raise ValueError("delivery_certificate_fingerprint_invalid")
        if (type(delivery_id) is not str
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{15,127}", delivery_id)):
            raise ValueError("delivery_id_invalid")
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT certificate_sha256,delivery_id,envelope_sha256,status,
                       created_at_unix,updated_at_unix
                FROM sandbox_docker_delivery_receipts
                WHERE certificate_sha256=? AND delivery_id=?
                  AND status IN ('started','unknown')
            """, (certificate_sha256, delivery_id)).fetchone()
        if row is None:
            return None
        return UnresolvedDelivery(
            certificate_sha256=row["certificate_sha256"],
            delivery_id=row["delivery_id"],
            envelope_sha256=row["envelope_sha256"],
            status=row["status"],
            created_at_unix=row["created_at_unix"],
            updated_at_unix=row["updated_at_unix"],
        )

    def record_decision(self, *, operator_id: str, delivery: UnresolvedDelivery,
                        decision: str, reason: str) -> int:
        self._authorize(operator_id, "sandbox.delivery_receipts.reconcile")
        if not isinstance(delivery, UnresolvedDelivery):
            raise TypeError("delivery_reconciliation_snapshot_required")
        if (type(delivery.certificate_sha256) is not str
                or not _SHA.fullmatch(delivery.certificate_sha256)
                or type(delivery.envelope_sha256) is not str
                or not _SHA.fullmatch(delivery.envelope_sha256)
                or type(delivery.delivery_id) is not str
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{15,127}", delivery.delivery_id)
                or delivery.status not in {"started", "unknown"}
                or type(delivery.created_at_unix) is not int
                or type(delivery.updated_at_unix) is not int):
            raise ValueError("delivery_reconciliation_snapshot_invalid")
        if type(decision) is not str or decision not in self._DECISIONS:
            raise ValueError("delivery_reconciliation_decision_invalid")
        if (type(reason) is not str or len(reason.strip()) < 12
                or len(reason) > 2000 or "\x00" in reason):
            raise ValueError("delivery_reconciliation_reason_required")

        created_at = datetime.now(timezone.utc).isoformat()
        certificate = delivery.certificate_sha256
        delivery_hash = self._digest(delivery.delivery_id)
        operator_hash = self._digest(operator_id)
        reason_hash = self._digest(reason.strip())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                current = db.execute("""
                    SELECT envelope_sha256,status,created_at_unix,updated_at_unix
                    FROM sandbox_docker_delivery_receipts
                    WHERE certificate_sha256=? AND delivery_id=?
                """, (certificate, delivery.delivery_id)).fetchone()
                if current is None or (
                    current["envelope_sha256"] != delivery.envelope_sha256
                    or current["status"] != delivery.status
                    or current["created_at_unix"] != delivery.created_at_unix
                    or current["updated_at_unix"] != delivery.updated_at_unix
                ):
                    raise ValueError("delivery_reconciliation_snapshot_stale")
                previous = db.execute("""
                    SELECT event_hash FROM sandbox_docker_delivery_review_events
                    ORDER BY event_id DESC LIMIT 1
                """).fetchone()
                previous_hash = previous["event_hash"] if previous else _ZERO
                event = {
                    "certificate_sha256": certificate,
                    "delivery_id_hash": delivery_hash,
                    "envelope_sha256": delivery.envelope_sha256,
                    "observed_status": delivery.status,
                    "decision": decision,
                    "operator_hash": operator_hash,
                    "reason_hash": reason_hash,
                    "created_at": created_at,
                    "previous_hash": previous_hash,
                }
                event_hash = self._event_hash(event)
                cursor = db.execute("""
                    INSERT INTO sandbox_docker_delivery_review_events
                    (certificate_sha256,delivery_id_hash,envelope_sha256,observed_status,
                     decision,operator_hash,reason_hash,created_at,previous_hash,event_hash)
                    VALUES (?,?,?,?,?,?,?,?,?,?)
                """, (certificate, delivery_hash, delivery.envelope_sha256, delivery.status,
                      decision, operator_hash, reason_hash, created_at, previous_hash, event_hash))
                db.execute("COMMIT")
                return int(cursor.lastrowid)
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def list_decisions(self, *, operator_id: str, certificate_sha256: str,
                       delivery_id: str, limit: int = 100) -> tuple[dict, ...]:
        self._authorize(operator_id, "sandbox.delivery_receipts.inspect")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("delivery_reconciliation_limit_invalid")
        if type(certificate_sha256) is not str or not _SHA.fullmatch(certificate_sha256):
            raise ValueError("delivery_certificate_fingerprint_invalid")
        if (type(delivery_id) is not str
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{15,127}", delivery_id)):
            raise ValueError("delivery_id_invalid")
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT event_id,envelope_sha256,observed_status,decision,
                       operator_hash,reason_hash,created_at,previous_hash,event_hash
                FROM sandbox_docker_delivery_review_events
                WHERE certificate_sha256=? AND delivery_id_hash=?
                ORDER BY event_id DESC LIMIT ?
            """, (certificate_sha256, self._digest(delivery_id), limit)).fetchall()
        keys = ("event_id","envelope_sha256","observed_status","decision",
                "operator_hash","reason_hash","created_at","previous_hash","event_hash")
        return tuple(dict(zip(keys, tuple(row))) for row in reversed(rows))

    def get_verification_evidence(self, *, operator_id: str,
                                   certificate_sha256: str, delivery_id: str) -> dict | None:
        """Return the immutable transaction proof for one successfully accepted delivery."""
        self._authorize(operator_id, "sandbox.delivery_receipts.inspect")
        if type(certificate_sha256) is not str or not _SHA.fullmatch(certificate_sha256):
            raise ValueError("delivery_certificate_fingerprint_invalid")
        if (type(delivery_id) is not str
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{15,127}", delivery_id)):
            raise ValueError("delivery_id_invalid")
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT certificate_sha256,delivery_id,envelope_sha256,
                       challenge_nonce_sha256,owner_id,attempt_id,lifecycle_version,
                       payload_sha256,consumed_at_unix
                FROM sandbox_docker_delivery_verifications
                WHERE certificate_sha256=? AND delivery_id=?
            """, (certificate_sha256, delivery_id)).fetchone()
        if row is None:
            return None
        return dict(row)

    def verify_audit_chain(self, *, operator_id: str) -> bool:
        self._authorize(operator_id, "sandbox.delivery_receipts.inspect")
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT certificate_sha256,delivery_id_hash,envelope_sha256,observed_status,
                       decision,operator_hash,reason_hash,created_at,previous_hash,event_hash
                FROM sandbox_docker_delivery_review_events ORDER BY event_id ASC
            """)
            previous = _ZERO
            for row in rows:
                event = {
                    "certificate_sha256": row["certificate_sha256"],
                    "delivery_id_hash": row["delivery_id_hash"],
                    "envelope_sha256": row["envelope_sha256"],
                    "observed_status": row["observed_status"],
                    "decision": row["decision"],
                    "operator_hash": row["operator_hash"],
                    "reason_hash": row["reason_hash"],
                    "created_at": row["created_at"],
                    "previous_hash": row["previous_hash"],
                }
                if not hmac.compare_digest(row["previous_hash"], previous):
                    return False
                expected = self._event_hash(event)
                if not hmac.compare_digest(expected, row["event_hash"]):
                    return False
                previous = row["event_hash"]
            return True

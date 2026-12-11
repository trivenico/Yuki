"""Durable idempotency receipts for authenticated Docker evidence delivery.

A receipt is keyed by authenticated certificate fingerprint and delivery ID.
Ambiguous interrupted attempts remain unresolved; they are never replayed into
verification automatically because challenge consumption may already have won.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path

from core.sqlite_file_security import prepare_private_sqlite_path

_DELIVERY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{15,127}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")


class DeliveryReceiptConflict(RuntimeError):
    """Delivery ID was reused or a prior attempt has an ambiguous outcome."""


@dataclass(frozen=True, slots=True)
class DeliveryReceipt:
    certificate_sha256: str
    delivery_id: str
    envelope_sha256: str
    status: str
    receipt_json: str | None
    created_at_unix: int
    updated_at_unix: int


class SQLiteDockerEvidenceDeliveryReceipts:
    """Private durable SQLite receipt ledger, colocated with challenge storage."""

    def __init__(self, database_path: str | Path):
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS sandbox_docker_delivery_receipts (
                    certificate_sha256 TEXT NOT NULL,
                    delivery_id TEXT NOT NULL,
                    envelope_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('started','accepted','unknown')),
                    receipt_json TEXT,
                    created_at_unix INTEGER NOT NULL,
                    updated_at_unix INTEGER NOT NULL,
                    PRIMARY KEY(certificate_sha256, delivery_id)
                )
            """)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA foreign_keys=ON")
        return db

    @staticmethod
    def _validate(certificate_sha256: str, delivery_id: str, envelope_sha256: str) -> None:
        if type(certificate_sha256) is not str or not _SHA256.fullmatch(certificate_sha256):
            raise ValueError("delivery_certificate_fingerprint_invalid")
        if type(delivery_id) is not str or not _DELIVERY_ID.fullmatch(delivery_id):
            raise ValueError("delivery_id_invalid")
        if type(envelope_sha256) is not str or not _SHA256.fullmatch(envelope_sha256):
            raise ValueError("delivery_envelope_digest_invalid")

    def begin(self, *, certificate_sha256: str, delivery_id: str, envelope_sha256: str) -> DeliveryReceipt:
        self._validate(certificate_sha256, delivery_id, envelope_sha256)
        now = int(time.time())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM sandbox_docker_delivery_receipts
                WHERE certificate_sha256=? AND delivery_id=?
            """, (certificate_sha256, delivery_id)).fetchone()
            if row is None:
                db.execute("""
                    INSERT INTO sandbox_docker_delivery_receipts
                    (certificate_sha256,delivery_id,envelope_sha256,status,receipt_json,created_at_unix,updated_at_unix)
                    VALUES (?,?,?,'started',NULL,?,?)
                """, (certificate_sha256, delivery_id, envelope_sha256, now, now))
                row = db.execute("""
                    SELECT * FROM sandbox_docker_delivery_receipts
                    WHERE certificate_sha256=? AND delivery_id=?
                """, (certificate_sha256, delivery_id)).fetchone()
                db.commit()
                return self._record(row)
            db.commit()
        record = self._record(row)
        if record.envelope_sha256 != envelope_sha256:
            raise DeliveryReceiptConflict("delivery_id_reused_with_different_envelope")
        if record.status == "accepted":
            return record
        raise DeliveryReceiptConflict("delivery_outcome_unresolved")

    def finish(self, *, certificate_sha256: str, delivery_id: str, envelope_sha256: str, receipt: dict) -> DeliveryReceipt:
        self._validate(certificate_sha256, delivery_id, envelope_sha256)
        if type(receipt) is not dict or set(receipt) != {
            "lifecycle_attempt_id", "lifecycle_version", "payload_digest",
        }:
            raise ValueError("delivery_receipt_schema_invalid")
        if (type(receipt["lifecycle_attempt_id"]) is not str
                or type(receipt["lifecycle_version"]) is not int or receipt["lifecycle_version"] < 0
                or type(receipt["payload_digest"]) is not str or not _SHA256.fullmatch(receipt["payload_digest"])):
            raise ValueError("delivery_receipt_fields_invalid")
        encoded = json.dumps(receipt, sort_keys=True, separators=(",", ":"), allow_nan=False)
        now = int(time.time())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM sandbox_docker_delivery_receipts
                WHERE certificate_sha256=? AND delivery_id=?
            """, (certificate_sha256, delivery_id)).fetchone()
            if row is None or row["envelope_sha256"] != envelope_sha256 or row["status"] != "started":
                db.rollback()
                raise DeliveryReceiptConflict("delivery_receipt_transition_conflict")
            db.execute("""
                UPDATE sandbox_docker_delivery_receipts
                SET status='accepted',receipt_json=?,updated_at_unix=?
                WHERE certificate_sha256=? AND delivery_id=? AND status='started'
            """, (encoded, now, certificate_sha256, delivery_id))
            row = db.execute("""
                SELECT * FROM sandbox_docker_delivery_receipts
                WHERE certificate_sha256=? AND delivery_id=?
            """, (certificate_sha256, delivery_id)).fetchone()
            db.commit()
        return self._record(row)

    def mark_unknown(self, *, certificate_sha256: str, delivery_id: str, envelope_sha256: str) -> None:
        self._validate(certificate_sha256, delivery_id, envelope_sha256)
        with closing(self._connect()) as db:
            db.execute("""
                UPDATE sandbox_docker_delivery_receipts
                SET status='unknown',updated_at_unix=?
                WHERE certificate_sha256=? AND delivery_id=? AND envelope_sha256=? AND status='started'
            """, (int(time.time()), certificate_sha256, delivery_id, envelope_sha256))

    @staticmethod
    def _record(row: sqlite3.Row) -> DeliveryReceipt:
        return DeliveryReceipt(
            certificate_sha256=row["certificate_sha256"], delivery_id=row["delivery_id"],
            envelope_sha256=row["envelope_sha256"], status=row["status"],
            receipt_json=row["receipt_json"], created_at_unix=row["created_at_unix"],
            updated_at_unix=row["updated_at_unix"],
        )

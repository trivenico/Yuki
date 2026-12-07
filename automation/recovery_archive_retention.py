"""Read-only retention monitoring for signed immutable recovery archives.

The monitor verifies each exact archive version through the configured archiver,
then records deduplicated operator alerts in an append-only local ledger. It
never changes provider retention, deletes evidence, restores state, or replays work.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path


class RecoveryArchiveRetentionMonitor:
    def __init__(self, *, archiver, database_path: str, warning_days: int = 30):
        if not callable(getattr(archiver, "verify_archive", None)):
            raise TypeError("recovery_archive_archiver_invalid")
        if not isinstance(database_path, str) or not database_path or not os.path.isabs(database_path):
            raise ValueError("retention_monitor_database_path_must_be_absolute")
        if type(warning_days) is not int or not 1 <= warning_days <= 3650:
            raise ValueError("retention_warning_days_invalid")
        self.archiver = archiver
        self.warning_days = warning_days
        path = Path(database_path)
        if path.is_symlink():
            raise ValueError("retention_monitor_database_must_not_be_symlink")
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = path
        self._initialize()
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            raise ValueError("retention_monitor_database_permissions_unavailable") from None

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        return db

    def _initialize(self):
        with closing(self._connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS recovery_archive_retention_alerts (
                alert_id TEXT PRIMARY KEY,
                dedupe_key TEXT NOT NULL UNIQUE,
                object_key TEXT NOT NULL,
                version_id TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('expiring_soon','expired','verification_failed')),
                retention_until TEXT,
                detected_at TEXT NOT NULL,
                evidence_digest TEXT NOT NULL
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_recovery_retention_alerts
                ON recovery_archive_retention_alerts(detected_at DESC)""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS trg_recovery_retention_alerts_no_update
                BEFORE UPDATE ON recovery_archive_retention_alerts
                BEGIN SELECT RAISE(ABORT, 'recovery_retention_alerts_are_immutable'); END""")
            db.execute("""CREATE TRIGGER IF NOT EXISTS trg_recovery_retention_alerts_no_delete
                BEFORE DELETE ON recovery_archive_retention_alerts
                BEGIN SELECT RAISE(ABORT, 'recovery_retention_alerts_are_immutable'); END""")

    @staticmethod
    def _now(value):
        current = value or datetime.now(timezone.utc)
        if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("retention_monitor_time_must_be_aware")
        return current.astimezone(timezone.utc)

    def scan(self, receipts: list[dict], *, now: datetime | None = None) -> dict:
        current = self._now(now)
        if not isinstance(receipts, list) or not 1 <= len(receipts) <= 500:
            raise ValueError("retention_scan_requires_1_to_500_receipts")
        warning_deadline = current + timedelta(days=self.warning_days)
        emitted, existing, rejected = [], 0, 0
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            for receipt in receipts:
                payload = receipt.get("payload", {}) if isinstance(receipt, dict) else {}
                object_key = payload.get("object_key") if isinstance(payload, dict) else None
                version_id = payload.get("version_id") if isinstance(payload, dict) else None
                if (not isinstance(object_key, str) or not object_key or len(object_key) > 1024
                        or not isinstance(version_id, str) or not version_id or len(version_id) > 512):
                    rejected += 1
                    continue
                try:
                    verified = self.archiver.verify_archive(receipt)
                    if not verified.get("valid"):
                        status = "verification_failed"
                        retention_text = payload.get("retention_until")
                    else:
                        retention = datetime.fromisoformat(verified["retention_until"])
                        if retention.tzinfo is None:
                            raise ValueError("retention_timestamp_naive")
                        retention = retention.astimezone(timezone.utc)
                        retention_text = retention.isoformat()
                        status = "expired" if retention <= current else (
                            "expiring_soon" if retention <= warning_deadline else None
                        )
                except Exception:
                    status = "verification_failed"
                    retention_text = payload.get("retention_until") if isinstance(payload, dict) else None
                if status is None:
                    continue
                evidence = {
                    "object_key": object_key, "version_id": version_id,
                    "status": status, "retention_until": retention_text,
                }
                evidence_digest = hashlib.sha256(json.dumps(
                    evidence, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                ).encode()).hexdigest()
                dedupe = hashlib.sha256((object_key + "\0" + version_id + "\0" + status + "\0" + str(retention_text)).encode()).hexdigest()
                cursor = db.execute(
                    """INSERT OR IGNORE INTO recovery_archive_retention_alerts
                    (alert_id,dedupe_key,object_key,version_id,status,retention_until,detected_at,evidence_digest)
                    VALUES(?,?,?,?,?,?,?,?)""",
                    (str(uuid.uuid4()), dedupe, object_key, version_id, status,
                     retention_text, current.isoformat(), evidence_digest),
                )
                if cursor.rowcount:
                    emitted.append({"object_key": object_key, "version_id": version_id, **evidence})
                else:
                    existing += 1
            db.commit()
        return {
            "scanned": len(receipts), "alerts_created": len(emitted),
            "already_alerted": existing, "invalid_receipts": rejected,
            "alerts": emitted, "read_only_provider": True,
            "provider_retention_modified": False, "archive_deleted": False,
            "automatic_restore_performed": False,
        }

    def list_alerts(self, *, limit: int = 100) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("retention_alert_limit_invalid")
        with closing(self._connect()) as db:
            rows = db.execute(
                """SELECT alert_id,object_key,version_id,status,retention_until,
                          detected_at,evidence_digest
                   FROM recovery_archive_retention_alerts
                   ORDER BY detected_at DESC,alert_id DESC LIMIT ?""", (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

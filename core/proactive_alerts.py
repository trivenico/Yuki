"""Persistent, consent-gated proactive alert deduplication.

This store records bounded operational alert metadata. It does not poll,
schedule work, send notifications, retry tasks, or authorize actions.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
import secrets
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path


_IDENTIFIER = re.compile(r"[a-z][a-z0-9_.:-]{0,63}\Z")
_MAX_HISTORY = 500


class ProactiveAlertStore:
    """Owner-isolated alert history with atomic deduplication and cooldowns."""

    def __init__(self, path: str | Path):
        raw = Path(path).expanduser()
        if raw.is_symlink():
            raise ValueError("proactive alert database must not be a symlink.")
        raw.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = raw.parent.resolve() / raw.name
        if self.path.exists() and (self.path.is_symlink() or not self.path.is_file()):
            raise ValueError("proactive alert database must be a regular file.")
        self._initialize()

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout = 10000")
        db.execute("PRAGMA foreign_keys = ON")
        return db

    def _initialize(self):
        with closing(self._connect()) as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS proactive_alerts (
                    owner_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    category TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    message TEXT NOT NULL,
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    last_notified TEXT,
                    occurrence_count INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY(owner_id, fingerprint)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_proactive_alerts_history
                ON proactive_alerts(owner_id, last_seen DESC)
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(proactive_alerts)")}
            if "acknowledged_at" not in columns:
                db.execute("ALTER TABLE proactive_alerts ADD COLUMN acknowledged_at TEXT")
            if "acknowledged_by" not in columns:
                db.execute("ALTER TABLE proactive_alerts ADD COLUMN acknowledged_by TEXT")
            db.execute("""
                CREATE TABLE IF NOT EXISTS proactive_notification_outbox (
                    notification_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    fingerprint TEXT NOT NULL,
                    category TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending','claimed','delivered','failed')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    lease_token_hash TEXT,
                    lease_expires_at TEXT,
                    delivered_at TEXT,
                    last_error_type TEXT
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_proactive_outbox_pending
                ON proactive_notification_outbox(status, created_at)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS proactive_notification_reconciliation (
                    reconciliation_id TEXT PRIMARY KEY,
                    notification_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    decision TEXT NOT NULL CHECK(decision IN ('confirmed_delivered','confirmed_not_delivered')),
                    evidence_ref TEXT NOT NULL,
                    decided_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_notification_reconciliation_history
                ON proactive_notification_reconciliation(notification_id, decided_at DESC)
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_notification_reconciliation_no_update
                BEFORE UPDATE ON proactive_notification_reconciliation
                BEGIN
                    SELECT RAISE(ABORT, 'notification_reconciliation_is_immutable');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_notification_reconciliation_no_delete
                BEFORE DELETE ON proactive_notification_reconciliation
                BEGIN
                    SELECT RAISE(ABORT, 'notification_reconciliation_is_immutable');
                END
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS proactive_notification_reconciliation_chain (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    reconciliation_id TEXT NOT NULL UNIQUE,
                    canonical_entry TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    entry_hash TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_notification_reconciliation_chain_no_update
                BEFORE UPDATE ON proactive_notification_reconciliation_chain
                BEGIN
                    SELECT RAISE(ABORT, 'notification_reconciliation_chain_is_immutable');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_notification_reconciliation_chain_no_delete
                BEFORE DELETE ON proactive_notification_reconciliation_chain
                BEGIN
                    SELECT RAISE(ABORT, 'notification_reconciliation_chain_is_immutable');
                END
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS proactive_checkpoint_recovery_reviews (
                    review_id TEXT PRIMARY KEY,
                    actor_id TEXT NOT NULL,
                    decision TEXT NOT NULL CHECK(decision IN ('approved_for_manual_recovery','rejected','deferred')),
                    evidence_ref TEXT NOT NULL,
                    recommendation TEXT NOT NULL,
                    candidate_sequence INTEGER,
                    candidate_head_hash TEXT,
                    assessment_sha256 TEXT NOT NULL,
                    reviewed_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_checkpoint_recovery_reviews_history
                ON proactive_checkpoint_recovery_reviews(reviewed_at DESC)
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_checkpoint_recovery_reviews_no_update
                BEFORE UPDATE ON proactive_checkpoint_recovery_reviews
                BEGIN
                    SELECT RAISE(ABORT, 'checkpoint_recovery_reviews_are_immutable');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_checkpoint_recovery_reviews_no_delete
                BEFORE DELETE ON proactive_checkpoint_recovery_reviews
                BEGIN
                    SELECT RAISE(ABORT, 'checkpoint_recovery_reviews_are_immutable');
                END
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS proactive_checkpoint_recovery_gates (
                    gate_id TEXT PRIMARY KEY,
                    review_id TEXT NOT NULL UNIQUE,
                    approver_id TEXT NOT NULL,
                    backup_verification_ref TEXT NOT NULL,
                    rehearsal_evidence_ref TEXT NOT NULL,
                    isolated_environment_ref TEXT NOT NULL,
                    candidate_sequence INTEGER NOT NULL,
                    candidate_head_hash TEXT NOT NULL,
                    assessment_sha256 TEXT NOT NULL,
                    authorized_at TEXT NOT NULL,
                    FOREIGN KEY(review_id) REFERENCES proactive_checkpoint_recovery_reviews(review_id)
                )
            """)
            gate_columns = {row[1] for row in db.execute("PRAGMA table_info(proactive_checkpoint_recovery_gates)")}
            for column, declaration in (
                ("rehearsal_run_id", "TEXT"),
                ("rehearsal_evidence_sha256", "TEXT"),
                ("rehearsal_signer_key_id", "TEXT"),
                ("rehearsal_object_key", "TEXT"),
                ("rehearsal_version_id", "TEXT"),
                ("rehearsal_completed_at", "TEXT"),
            ):
                if column not in gate_columns:
                    db.execute("ALTER TABLE proactive_checkpoint_recovery_gates ADD COLUMN " + column + " " + declaration)
            db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_checkpoint_recovery_gates_rehearsal_run
                ON proactive_checkpoint_recovery_gates(rehearsal_run_id)
                WHERE rehearsal_run_id IS NOT NULL
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_checkpoint_recovery_gates_history
                ON proactive_checkpoint_recovery_gates(authorized_at DESC)
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_checkpoint_recovery_gates_no_update
                BEFORE UPDATE ON proactive_checkpoint_recovery_gates
                BEGIN
                    SELECT RAISE(ABORT, 'checkpoint_recovery_gates_are_immutable');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS trg_checkpoint_recovery_gates_no_delete
                BEFORE DELETE ON proactive_checkpoint_recovery_gates
                BEGIN
                    SELECT RAISE(ABORT, 'checkpoint_recovery_gates_are_immutable');
                END
            """)
            # Backfill pre-chain reconciliation records once, in deterministic order.
            db.execute("BEGIN IMMEDIATE")
            previous_hash = "0" * 64
            existing = db.execute("""
                SELECT r.reconciliation_id, r.notification_id, r.owner_id, r.actor_id,
                       r.decision, r.evidence_ref, r.decided_at,
                       c.entry_hash AS stored_hash
                FROM proactive_notification_reconciliation r
                LEFT JOIN proactive_notification_reconciliation_chain c
                  ON c.reconciliation_id=r.reconciliation_id
                ORDER BY r.decided_at ASC, r.reconciliation_id ASC
            """).fetchall()
            chain_count = db.execute(
                "SELECT COUNT(*) AS count FROM proactive_notification_reconciliation_chain"
            ).fetchone()["count"]
            if chain_count == 0 and existing:
                for row in existing:
                    entry = {key: row[key] for key in (
                        "reconciliation_id", "notification_id", "owner_id", "actor_id",
                        "decision", "evidence_ref", "decided_at",
                    )}
                    canonical = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
                    entry_hash = hashlib.sha256((previous_hash + "\\n" + canonical).encode("utf-8")).hexdigest()
                    db.execute("""
                        INSERT INTO proactive_notification_reconciliation_chain
                            (reconciliation_id, canonical_entry, previous_hash, entry_hash)
                        VALUES (?, ?, ?, ?)
                    """, (row["reconciliation_id"], canonical, previous_hash, entry_hash))
                    previous_hash = entry_hash
            db.commit()
            db.execute("""
                CREATE TABLE IF NOT EXISTS specialist_incident_projection_cursor (
                    projection_name TEXT PRIMARY KEY,
                    after_event_id TEXT,
                    updated_at TEXT NOT NULL
                )
            """)
            outbox_columns = {
                row[1] for row in db.execute("PRAGMA table_info(proactive_notification_outbox)")
            }
            if "next_attempt_at" not in outbox_columns:
                db.execute("ALTER TABLE proactive_notification_outbox ADD COLUMN next_attempt_at TEXT")
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    @staticmethod
    def _validate_text(value, field, maximum):
        if not isinstance(value, str) or not value.strip() or len(value) > maximum:
            raise ValueError(f"{field} must be non-empty bounded text.")
        if "\x00" in value:
            raise ValueError(f"{field} contains invalid characters.")
        return value.strip()

    @staticmethod
    def _parse_now(now):
        value = now or datetime.now(timezone.utc)
        if not isinstance(value, datetime) or value.tzinfo is None:
            raise ValueError("now must be a timezone-aware datetime.")
        return value.astimezone(timezone.utc)

    def observe(
        self, *, owner_id: str, category: str, subject: str, message: str,
        notifications_enabled: bool, cooldown_seconds: int = 900,
        now: datetime | None = None,
    ) -> dict:
        """Record one observation and atomically decide whether it is notify-due.

        A due result means the host may attempt delivery. The timestamp is
        committed before returning, providing at-most-once notification
        attempts across concurrent observers (not guaranteed delivery).
        """
        owner_id = self._validate_text(owner_id, "owner_id", 200)
        category = self._validate_text(category, "category", 64)
        if not _IDENTIFIER.fullmatch(category):
            raise ValueError("category must be a simple lowercase identifier.")
        subject = self._validate_text(subject, "subject", 200)
        message = self._validate_text(message, "message", 500)
        if type(notifications_enabled) is not bool:
            raise ValueError("notifications_enabled must be boolean.")
        if type(cooldown_seconds) is not int or not 0 <= cooldown_seconds <= 604800:
            raise ValueError("cooldown_seconds must be between 0 and 604800.")
        observed_at = self._parse_now(now)
        timestamp = observed_at.isoformat(timespec="seconds")
        fingerprint = hashlib.sha256(
            (category + "\\0" + subject).encode("utf-8")
        ).hexdigest()
        should_notify = False

        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT first_seen, last_notified, occurrence_count
                FROM proactive_alerts
                WHERE owner_id = ? AND fingerprint = ?
            """, (owner_id, fingerprint)).fetchone()
            if row is None:
                first_seen = timestamp
                count = 1
                last_notified = None
            else:
                first_seen = row["first_seen"]
                count = row["occurrence_count"] + 1
                last_notified = row["last_notified"]

            due = notifications_enabled and (
                last_notified is None or
                observed_at >= datetime.fromisoformat(last_notified) +
                timedelta(seconds=cooldown_seconds)
            )
            if due:
                should_notify = True
                last_notified = timestamp

            db.execute("""
                INSERT INTO proactive_alerts
                    (owner_id, fingerprint, category, subject, message,
                     first_seen, last_seen, last_notified, occurrence_count)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(owner_id, fingerprint) DO UPDATE SET
                    message = excluded.message,
                    last_seen = excluded.last_seen,
                    last_notified = excluded.last_notified,
                    occurrence_count = excluded.occurrence_count
            """, (
                owner_id, fingerprint, category, subject, message,
                first_seen, timestamp, last_notified, count,
            ))
            db.execute("""
                DELETE FROM proactive_alerts
                WHERE owner_id = ? AND fingerprint IN (
                    SELECT fingerprint FROM proactive_alerts
                    WHERE owner_id = ?
                    ORDER BY last_seen DESC LIMIT -1 OFFSET ?
                )
            """, (owner_id, owner_id, _MAX_HISTORY))
            if due:
                notification_id = hashlib.sha256(
                    (owner_id + "\\0" + fingerprint + "\\0" + timestamp + "\\0" + str(count)).encode("utf-8")
                ).hexdigest()
                db.execute("""
                    INSERT OR IGNORE INTO proactive_notification_outbox
                        (notification_id, owner_id, fingerprint, category, subject,
                         message, created_at, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')
                """, (
                    notification_id, owner_id, fingerprint, category, subject,
                    message, timestamp,
                ))
            else:
                notification_id = None
            db.execute("""
                DELETE FROM proactive_notification_outbox
                WHERE owner_id = ? AND notification_id IN (
                    SELECT notification_id FROM proactive_notification_outbox
                    WHERE owner_id = ? AND status IN ('delivered', 'failed')
                    ORDER BY created_at DESC LIMIT -1 OFFSET 1000
                )
            """, (owner_id, owner_id))
            db.commit()

        return {
            "notification_id": notification_id,
            "fingerprint": fingerprint,
            "category": category,
            "subject": subject,
            "message": message,
            "first_seen": first_seen,
            "last_seen": timestamp,
            "occurrence_count": count,
            "notification_due": should_notify,
        }


    def claim_notification(
        self, *, owner_id: str, lease_seconds: int = 60,
        max_attempts: int = 5, now: datetime | None = None,
    ) -> dict | None:
        """Lease due pending work; expired claims stay quarantined for reconciliation."""
        owner_id = self._validate_text(owner_id, "owner_id", 200)
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 300:
            raise ValueError("lease_seconds must be between 1 and 300.")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 20:
            raise ValueError("max_attempts must be between 1 and 20.")
        observed_at = self._parse_now(now)
        timestamp = observed_at.isoformat(timespec="seconds")
        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT notification_id, category, subject, message, attempts
                FROM proactive_notification_outbox
                WHERE owner_id = ? AND attempts < ?
                  AND status = 'pending'
                  AND COALESCE(next_attempt_at, created_at) <= ?
                ORDER BY created_at ASC LIMIT 1
            """, (owner_id, max_attempts, timestamp)).fetchone()
            if row is None:
                db.commit()
                return None
            expires = (observed_at + timedelta(seconds=lease_seconds)).isoformat(timespec="seconds")
            attempts = row["attempts"] + 1
            changed = db.execute("""
                UPDATE proactive_notification_outbox
                SET status = 'claimed', attempts = ?, lease_token_hash = ?,
                    lease_expires_at = ?
                WHERE notification_id = ? AND owner_id = ?
            """, (attempts, token_hash, expires, row["notification_id"], owner_id)).rowcount
            if changed != 1:
                db.rollback()
                return None
            db.commit()
        return {
            "notification_id": row["notification_id"],
            "owner_id": owner_id,
            "category": row["category"],
            "subject": row["subject"],
            "message": row["message"],
            "attempt": attempts,
            "lease_token": token,
        }

    def settle_notification(
        self, *, owner_id: str, notification_id: str, lease_token: str,
        delivered: bool, error: BaseException | None = None,
        max_attempts: int = 5, now: datetime | None = None,
    ) -> bool:
        """Settle only the current lease; retryable failures return to pending."""
        owner_id = self._validate_text(owner_id, "owner_id", 200)
        notification_id = self._validate_text(notification_id, "notification_id", 64)
        lease_token = self._validate_text(lease_token, "lease_token", 256)
        if type(delivered) is not bool:
            raise ValueError("delivered must be boolean.")
        if type(max_attempts) is not int or not 1 <= max_attempts <= 20:
            raise ValueError("max_attempts must be between 1 and 20.")
        if error is not None and delivered:
            raise ValueError("a delivered notification cannot include an error.")
        observed_at = self._parse_now(now)
        token_hash = hashlib.sha256(lease_token.encode("utf-8")).hexdigest()
        error_type = None
        if error is not None:
            error_type = re.sub(r"[^A-Za-z0-9_.:-]", "", type(error).__name__)[:64] or "Error"
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT attempts FROM proactive_notification_outbox
                WHERE notification_id = ? AND owner_id = ?
                  AND status = 'claimed' AND lease_token_hash = ?
                  AND lease_expires_at > ?
            """, (
                notification_id, owner_id, token_hash,
                observed_at.isoformat(timespec="seconds"),
            )).fetchone()
            if row is None:
                db.rollback()
                return False
            if delivered:
                db.execute("""
                    UPDATE proactive_notification_outbox
                    SET status = 'delivered', delivered_at = ?,
                        lease_token_hash = NULL, lease_expires_at = NULL,
                        next_attempt_at = NULL, last_error_type = NULL
                    WHERE notification_id = ? AND owner_id = ?
                """, (observed_at.isoformat(timespec="seconds"), notification_id, owner_id))
            else:
                next_status = "pending" if row["attempts"] < max_attempts else "failed"
                retry_at = (
                    (observed_at + timedelta(seconds=min(3600, 600 * (2 ** min(row["attempts"] - 1, 3)))))
                    .isoformat(timespec="seconds")
                    if next_status == "pending" else None
                )
                db.execute("""
                    UPDATE proactive_notification_outbox
                    SET status = ?, lease_token_hash = NULL,
                        lease_expires_at = NULL, next_attempt_at = ?,
                        last_error_type = ?
                    WHERE notification_id = ? AND owner_id = ?
                """, (next_status, retry_at, error_type or "DeliveryFailed", notification_id, owner_id))
            db.commit()
        return True

    def notification_operations(self, *, now: datetime | None = None, max_attempts: int = 5) -> dict:
        """Return aggregate outbox diagnostics without owner or payload data.

        Expired claimed leases are uncertain: the provider may have accepted
        the side effect before the worker lost its lease. This is read-only.
        """
        if type(max_attempts) is not int or not 1 <= max_attempts <= 20:
            raise ValueError("max_attempts must be between 1 and 20.")
        timestamp = self._parse_now(now).isoformat(timespec="seconds")
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT status, COUNT(*) AS count,
                       MIN(created_at) AS oldest_created_at,
                       MIN(CASE WHEN status='pending' AND COALESCE(next_attempt_at,created_at)<=? THEN created_at END) AS oldest_due_pending_at,
                       MIN(CASE WHEN status='claimed' AND lease_expires_at>? THEN lease_expires_at END) AS earliest_active_lease_expiry,
                       MIN(CASE WHEN status='claimed' AND lease_expires_at<=? THEN created_at END) AS oldest_expired_lease_at,
                       SUM(CASE WHEN status='claimed' AND lease_expires_at<=? THEN 1 ELSE 0 END) AS expired_leases,
                       SUM(CASE WHEN status='claimed' AND lease_expires_at>? THEN 1 ELSE 0 END) AS active_leases,
                       SUM(CASE WHEN status='pending' AND COALESCE(next_attempt_at,created_at)<=? THEN 1 ELSE 0 END) AS due_pending,
                       SUM(CASE WHEN status='pending' AND COALESCE(next_attempt_at,created_at)>? THEN 1 ELSE 0 END) AS delayed_pending,
                       SUM(CASE WHEN status='pending' AND attempts>=? THEN 1 ELSE 0 END) AS exhausted_pending
                FROM proactive_notification_outbox GROUP BY status
            """, (timestamp,timestamp,timestamp,timestamp,timestamp,timestamp,timestamp,max_attempts)).fetchall()
        counts = {key: 0 for key in ("pending","claimed","delivered","failed")}
        oldest = {key: None for key in counts}
        result = {"due_pending":0,"delayed_pending":0,"active_leases":0,
                  "expired_leases":0,"exhausted_pending":0,
                  "oldest_due_pending_at":None,"oldest_expired_lease_at":None,
                  "earliest_active_lease_expiry":None}
        for row in rows:
            status=row["status"]
            if status not in counts:
                continue
            counts[status]=row["count"]
            oldest[status]=row["oldest_created_at"]
            if status=="pending":
                for key in ("due_pending","delayed_pending","exhausted_pending"):
                    result[key]=row[key] or 0
                result["oldest_due_pending_at"]=row["oldest_due_pending_at"]
            elif status=="claimed":
                result["active_leases"]=row["active_leases"] or 0
                result["expired_leases"]=row["expired_leases"] or 0
                result["oldest_expired_lease_at"]=row["oldest_expired_lease_at"]
                result["earliest_active_lease_expiry"]=row["earliest_active_lease_expiry"]
        return {"observed_at":timestamp,"max_attempts":max_attempts,
                "counts_by_status":counts,"oldest_created_at_by_status":oldest,
                **result,
                "expired_lease_semantics":"uncertain_provider_outcome"}

    def list_expired_notification_claims(self, *, now: datetime | None = None,
                                        limit: int = 100) -> list[dict]:
        """List expired claims for operator reconciliation; omit message and destination."""
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200.")
        timestamp = self._parse_now(now).isoformat(timespec="seconds")
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT notification_id, category, created_at,
                       attempts, lease_expires_at, last_error_type
                FROM proactive_notification_outbox
                WHERE status='claimed' AND lease_expires_at <= ?
                ORDER BY lease_expires_at ASC LIMIT ?
            """, (timestamp, limit)).fetchall()
        return [dict(row) for row in rows]

    def reconcile_expired_notification(self, *, notification_id: str, actor_id: str,
                                       decision: str, evidence_ref: str,
                                       now: datetime | None = None) -> dict:
        """Record an explicit provider-reconciliation decision for one expired claim.

        The operator is responsible for verifying provider state. No provider call
        occurs here. A confirmed non-delivery decision returns the item to pending.
        """
        notification_id = self._validate_text(notification_id, "notification_id", 64)
        actor_id = self._validate_text(actor_id, "actor_id", 200)
        evidence_ref = self._validate_text(evidence_ref, "evidence_ref", 300)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/#-]{0,299}", evidence_ref):
            raise ValueError("evidence_ref must be a bounded non-secret reference identifier.")
        if decision not in {"confirmed_delivered", "confirmed_not_delivered"}:
            raise ValueError("decision must confirm delivered or not delivered.")
        observed_at = self._parse_now(now)
        timestamp = observed_at.isoformat(timespec="seconds")
        reconciliation_id = str(uuid.uuid4())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT owner_id, lease_expires_at, attempts
                FROM proactive_notification_outbox
                WHERE notification_id=? AND status='claimed'
            """, (notification_id,)).fetchone()
            if row is None or row["lease_expires_at"] is None or row["lease_expires_at"] > timestamp:
                db.rollback()
                raise ValueError("notification_not_expired_or_not_claimed")
            db.execute("""
                INSERT INTO proactive_notification_reconciliation
                    (reconciliation_id, notification_id, owner_id, actor_id,
                     decision, evidence_ref, decided_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (reconciliation_id, notification_id, row["owner_id"], actor_id,
                  decision, evidence_ref, timestamp))
            previous = db.execute("""
                SELECT entry_hash FROM proactive_notification_reconciliation_chain
                ORDER BY sequence DESC LIMIT 1
            """).fetchone()
            previous_hash = "0" * 64 if previous is None else previous["entry_hash"]
            entry = {
                "reconciliation_id": reconciliation_id,
                "notification_id": notification_id,
                "owner_id": row["owner_id"],
                "actor_id": actor_id,
                "decision": decision,
                "evidence_ref": evidence_ref,
                "decided_at": timestamp,
            }
            canonical = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            entry_hash = hashlib.sha256((previous_hash + "\\n" + canonical).encode("utf-8")).hexdigest()
            db.execute("""
                INSERT INTO proactive_notification_reconciliation_chain
                    (reconciliation_id, canonical_entry, previous_hash, entry_hash)
                VALUES (?, ?, ?, ?)
            """, (reconciliation_id, canonical, previous_hash, entry_hash))
            if decision == "confirmed_delivered":
                db.execute("""
                    UPDATE proactive_notification_outbox
                    SET status='delivered', delivered_at=?, lease_token_hash=NULL,
                        lease_expires_at=NULL, next_attempt_at=NULL,
                        last_error_type=NULL
                    WHERE notification_id=? AND status='claimed'
                """, (timestamp, notification_id))
            else:
                db.execute("""
                    UPDATE proactive_notification_outbox
                    SET status='pending', lease_token_hash=NULL,
                        lease_expires_at=NULL, next_attempt_at=?,
                        last_error_type='OperatorConfirmedNotDelivered'
                    WHERE notification_id=? AND status='claimed'
                """, (timestamp, notification_id))
            db.commit()
        return {"reconciliation_id": reconciliation_id,
                "notification_id": notification_id, "decision": decision,
                "actor_id": actor_id, "evidence_ref": evidence_ref,
                "decided_at": timestamp}

    def verify_notification_reconciliation_chain(self) -> dict:
        """Verify sequence continuity, canonical records, and the SHA-256 hash chain."""
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT sequence, reconciliation_id, canonical_entry, previous_hash, entry_hash
                FROM proactive_notification_reconciliation_chain ORDER BY sequence ASC
            """).fetchall()
            source = {
                row["reconciliation_id"]: dict(row)
                for row in db.execute("""
                    SELECT reconciliation_id, notification_id, owner_id, actor_id,
                           decision, evidence_ref, decided_at
                    FROM proactive_notification_reconciliation
                """).fetchall()
            }
        previous_hash = "0" * 64
        verified = 0
        for expected_sequence, row in enumerate(rows, start=1):
            if row["sequence"] != expected_sequence:
                return {"valid": False, "verified_entries": verified, "failure": "sequence_gap"}
            if row["previous_hash"] != previous_hash:
                return {"valid": False, "verified_entries": verified, "failure": "previous_hash_mismatch"}
            try:
                entry = json.loads(row["canonical_entry"])
            except (TypeError, ValueError):
                return {"valid": False, "verified_entries": verified, "failure": "canonical_entry_invalid"}
            if source.get(row["reconciliation_id"]) != entry:
                return {"valid": False, "verified_entries": verified, "failure": "source_record_mismatch"}
            if not isinstance(entry, dict) or set(entry) != {
                "reconciliation_id", "notification_id", "owner_id", "actor_id",
                "decision", "evidence_ref", "decided_at",
            }:
                return {"valid": False, "verified_entries": verified, "failure": "canonical_entry_invalid"}
            canonical = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            if canonical != row["canonical_entry"]:
                return {"valid": False, "verified_entries": verified, "failure": "canonical_entry_invalid"}
            expected_hash = hashlib.sha256(
                (previous_hash + "\\n" + canonical).encode("utf-8")
            ).hexdigest()
            if not secrets.compare_digest(expected_hash, row["entry_hash"]):
                return {"valid": False, "verified_entries": verified, "failure": "entry_hash_mismatch"}
            previous_hash = row["entry_hash"]
            verified += 1
        if verified != len(source):
            return {"valid": False, "verified_entries": verified, "failure": "chain_entry_count_mismatch"}
        return {
            "valid": True, "verified_entries": verified,
            "head_hash": previous_hash,
        }

    def create_notification_reconciliation_checkpoint(
        self, *, signing_key: bytes, key_id: str,
        now: datetime | None = None,
    ) -> dict:
        """Create a portable HMAC checkpoint; caller must store it outside this database."""
        if not isinstance(signing_key, bytes) or len(signing_key) < 32:
            raise ValueError("checkpoint_signing_key_must_be_at_least_32_bytes")
        key_id = self._validate_text(key_id, "key_id", 100)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", key_id):
            raise ValueError("checkpoint_key_id_invalid")
        timestamp = self._parse_now(now).isoformat(timespec="seconds")
        integrity = self.verify_notification_reconciliation_chain()
        if not integrity["valid"]:
            raise ValueError("notification_reconciliation_chain_invalid")
        payload = {
            "version": 1,
            "algorithm": "HMAC-SHA256",
            "key_id": key_id,
            "generated_at": timestamp,
            "sequence": integrity["verified_entries"],
            "head_hash": integrity["head_hash"],
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        signature = hmac.new(signing_key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
        return {"payload": payload, "signature": signature}

    @staticmethod
    def verify_notification_reconciliation_checkpoint(
        checkpoint: dict, *, signing_key: bytes,
    ) -> bool:
        """Verify a portable checkpoint using the host-managed shared secret."""
        if not isinstance(signing_key, bytes) or len(signing_key) < 32:
            raise ValueError("checkpoint_signing_key_must_be_at_least_32_bytes")
        if not isinstance(checkpoint, dict) or set(checkpoint) != {"payload", "signature"}:
            return False
        payload, signature = checkpoint.get("payload"), checkpoint.get("signature")
        if not isinstance(payload, dict) or set(payload) != {
            "version", "algorithm", "key_id", "generated_at", "sequence", "head_hash",
        }:
            return False
        if payload.get("version") != 1 or payload.get("algorithm") != "HMAC-SHA256":
            return False
        if not isinstance(payload.get("key_id"), str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", payload["key_id"],
        ):
            return False
        if not isinstance(payload.get("generated_at"), str):
            return False
        try:
            generated_at = datetime.fromisoformat(payload["generated_at"])
        except ValueError:
            return False
        if generated_at.tzinfo is None or generated_at.utcoffset() is None:
            return False
        if type(payload.get("sequence")) is not int or payload["sequence"] < 0:
            return False
        if not isinstance(payload.get("head_hash"), str) or not re.fullmatch(r"[a-f0-9]{64}", payload["head_hash"]):
            return False
        if not isinstance(signature, str) or not re.fullmatch(r"[a-f0-9]{64}", signature):
            return False
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        expected = hmac.new(signing_key, canonical.encode("utf-8"), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature)

    def verify_notification_reconciliation_checkpoint_against_store(
        self, checkpoint: dict, *, signing_key: bytes,
    ) -> dict:
        """Verify both the checkpoint signature and its referenced local chain prefix."""
        if not self.verify_notification_reconciliation_checkpoint(
            checkpoint, signing_key=signing_key,
        ):
            return {"valid": False, "reason": "checkpoint_signature_invalid"}
        payload = checkpoint["payload"]
        integrity = self.verify_notification_reconciliation_chain()
        if not integrity["valid"]:
            return {"valid": False, "reason": "local_chain_invalid"}
        sequence = payload["sequence"]
        if sequence > integrity["verified_entries"]:
            return {"valid": False, "reason": "checkpoint_ahead_of_local_chain"}
        if sequence == 0:
            local_hash = "0" * 64
        else:
            with closing(self._connect()) as db:
                row = db.execute(
                    "SELECT entry_hash FROM proactive_notification_reconciliation_chain WHERE sequence=?",
                    (sequence,),
                ).fetchone()
            if row is None:
                return {"valid": False, "reason": "checkpoint_sequence_missing"}
            local_hash = row["entry_hash"]
        if not hmac.compare_digest(local_hash, payload["head_hash"]):
            return {"valid": False, "reason": "checkpoint_chain_prefix_mismatch"}
        return {
            "valid": True,
            "reason": None,
            "checkpoint_sequence": sequence,
            "local_chain_entries": integrity["verified_entries"],
            "checkpoint_is_current_head": sequence == integrity["verified_entries"],
        }

    def record_checkpoint_recovery_review(
        self, *, actor_id: str, decision: str, evidence_ref: str,
        assessment: dict, now: datetime | None = None,
    ) -> dict:
        """Append an operator decision; this never restores or promotes data."""
        actor_id = self._validate_text(actor_id, "actor_id", 200)
        evidence_ref = self._validate_text(evidence_ref, "evidence_ref", 300)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/#-]{0,299}", evidence_ref):
            raise ValueError("evidence_ref_invalid")
        if decision not in {"approved_for_manual_recovery", "rejected", "deferred"}:
            raise ValueError("recovery_review_decision_invalid")
        if not isinstance(assessment, dict) or assessment.get("read_only") is not True:
            raise ValueError("recovery_assessment_invalid")
        if assessment.get("automatic_restore_performed") is not False:
            raise ValueError("recovery_assessment_must_be_read_only")
        recommendation = assessment.get("recommendation")
        if not isinstance(recommendation, str) or not re.fullmatch(r"[a-z0-9_]{1,100}", recommendation):
            raise ValueError("recovery_recommendation_invalid")
        candidate = assessment.get("candidate")
        candidate_sequence = candidate_head_hash = None
        if candidate is not None:
            if not isinstance(candidate, dict) or candidate.get("signature_verified") is not True:
                raise ValueError("recovery_candidate_not_authenticated")
            candidate_sequence = candidate.get("checkpoint_sequence")
            candidate_head_hash = candidate.get("checkpoint_head_hash")
            if type(candidate_sequence) is not int or candidate_sequence < 0:
                raise ValueError("recovery_candidate_sequence_invalid")
            if not isinstance(candidate_head_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", candidate_head_hash):
                raise ValueError("recovery_candidate_hash_invalid")
        if decision == "approved_for_manual_recovery" and (
            candidate is None or assessment.get("conflicting_signed_sequences")
        ):
            raise ValueError("manual_recovery_approval_requires_unconflicted_authenticated_candidate")
        canonical = json.dumps(
            assessment, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        )
        assessment_sha256 = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        reviewed_at = self._parse_now(now).isoformat(timespec="seconds")
        review_id = str(uuid.uuid4())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                INSERT INTO proactive_checkpoint_recovery_reviews
                    (review_id, actor_id, decision, evidence_ref, recommendation,
                     candidate_sequence, candidate_head_hash, assessment_sha256, reviewed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (review_id, actor_id, decision, evidence_ref, recommendation,
                  candidate_sequence, candidate_head_hash, assessment_sha256, reviewed_at))
            db.commit()
        return {
            "review_id": review_id, "actor_id": actor_id, "decision": decision,
            "evidence_ref": evidence_ref, "recommendation": recommendation,
            "candidate_sequence": candidate_sequence, "candidate_head_hash": candidate_head_hash,
            "assessment_sha256": assessment_sha256, "reviewed_at": reviewed_at,
            "automatic_restore_performed": False,
        }

    def list_checkpoint_recovery_reviews(self, *, limit: int = 50) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit_must_be_between_1_and_100")
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT review_id, actor_id, decision, evidence_ref, recommendation,
                       candidate_sequence, candidate_head_hash, assessment_sha256, reviewed_at
                FROM proactive_checkpoint_recovery_reviews
                ORDER BY reviewed_at DESC, review_id DESC LIMIT ?
            """, (limit,)).fetchall()
        return [dict(row) for row in rows]

    def get_checkpoint_recovery_review(self, *, review_id: str) -> dict | None:
        review_id = self._validate_text(review_id, "review_id", 64)
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT review_id, actor_id, decision, candidate_sequence,
                       candidate_head_hash, assessment_sha256, reviewed_at
                FROM proactive_checkpoint_recovery_reviews WHERE review_id=?
            """, (review_id,)).fetchone()
        return None if row is None else dict(row)

    def authorize_checkpoint_recovery_gate(
        self, *, review_id: str, approver_id: str, verified_evidence,
        now: datetime | None = None,
    ) -> dict:
        """Record four-eyes authorization bound to independently verified rehearsal evidence."""
        from automation.recovery_rehearsal_evidence import VerifiedRecoveryRehearsalEvidence

        review_id = self._validate_text(review_id, "review_id", 64)
        approver_id = self._validate_text(approver_id, "approver_id", 200)
        if not isinstance(verified_evidence, VerifiedRecoveryRehearsalEvidence):
            raise ValueError("verified_rehearsal_evidence_required")
        if verified_evidence.review_id != review_id:
            raise ValueError("rehearsal_review_binding_mismatch")
        authorized_at = self._parse_now(now).isoformat(timespec="seconds")
        gate_id = str(uuid.uuid4())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            review = db.execute("""
                SELECT actor_id, decision, candidate_sequence, candidate_head_hash, assessment_sha256
                FROM proactive_checkpoint_recovery_reviews WHERE review_id=?
            """, (review_id,)).fetchone()
            if review is None:
                raise ValueError("recovery_review_not_found")
            if review["decision"] != "approved_for_manual_recovery":
                raise ValueError("recovery_review_not_approved")
            if review["actor_id"] == approver_id:
                raise ValueError("independent_approver_required")
            if review["candidate_sequence"] is None or not review["candidate_head_hash"]:
                raise ValueError("authenticated_recovery_candidate_required")
            if (
                verified_evidence.candidate_sequence != review["candidate_sequence"]
                or verified_evidence.candidate_head_hash != review["candidate_head_hash"]
                or verified_evidence.assessment_sha256 != review["assessment_sha256"]
            ):
                raise ValueError("rehearsal_candidate_binding_mismatch")
            db.execute("""
                INSERT INTO proactive_checkpoint_recovery_gates
                    (gate_id, review_id, approver_id, backup_verification_ref,
                     rehearsal_evidence_ref, isolated_environment_ref, candidate_sequence,
                     candidate_head_hash, assessment_sha256, authorized_at,
                     rehearsal_run_id, rehearsal_evidence_sha256, rehearsal_signer_key_id,
                     rehearsal_object_key, rehearsal_version_id, rehearsal_completed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                gate_id, review_id, approver_id, verified_evidence.backup_verification_ref,
                verified_evidence.evidence_object_key, verified_evidence.isolated_environment_ref,
                review["candidate_sequence"], review["candidate_head_hash"],
                review["assessment_sha256"], authorized_at, verified_evidence.run_id,
                verified_evidence.evidence_sha256, verified_evidence.signer_key_id,
                verified_evidence.evidence_object_key, verified_evidence.evidence_version_id,
                verified_evidence.completed_at,
            ))
            db.commit()
        return {
            "gate_id": gate_id, "review_id": review_id, "approver_id": approver_id,
            "backup_verification_ref": verified_evidence.backup_verification_ref,
            "rehearsal_evidence_ref": verified_evidence.evidence_object_key,
            "isolated_environment_ref": verified_evidence.isolated_environment_ref,
            "candidate_sequence": review["candidate_sequence"],
            "candidate_head_hash": review["candidate_head_hash"],
            "assessment_sha256": review["assessment_sha256"],
            "rehearsal_run_id": verified_evidence.run_id,
            "rehearsal_evidence_sha256": verified_evidence.evidence_sha256,
            "rehearsal_signer_key_id": verified_evidence.signer_key_id,
            "rehearsal_object_key": verified_evidence.evidence_object_key,
            "rehearsal_version_id": verified_evidence.evidence_version_id,
            "rehearsal_completed_at": verified_evidence.completed_at,
            "authorized_at": authorized_at, "manual_recovery_authorized": True,
            "automatic_restore_performed": False,
        }

    def list_checkpoint_recovery_gates(self, *, limit: int = 50) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit_must_be_between_1_and_100")
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT gate_id, review_id, approver_id, backup_verification_ref,
                       rehearsal_evidence_ref, isolated_environment_ref,
                       candidate_sequence, candidate_head_hash, assessment_sha256, authorized_at,
                       rehearsal_run_id, rehearsal_evidence_sha256, rehearsal_signer_key_id,
                       rehearsal_object_key, rehearsal_version_id, rehearsal_completed_at
                FROM proactive_checkpoint_recovery_gates
                ORDER BY authorized_at DESC, gate_id DESC LIMIT ?
            """, (limit,)).fetchall()
        return [dict(row) for row in rows]

    def notification_reconciliation_history(self, *, notification_id: str) -> list[dict]:
        notification_id = self._validate_text(notification_id, "notification_id", 64)
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT reconciliation_id, notification_id, actor_id, decision,
                       evidence_ref, decided_at
                FROM proactive_notification_reconciliation
                WHERE notification_id=? ORDER BY decided_at ASC
            """, (notification_id,)).fetchall()
        return [dict(row) for row in rows]

    def notification_history(self, *, owner_id: str, limit: int = 50) -> list[dict]:
        owner_id = self._validate_text(owner_id, "owner_id", 200)
        if type(limit) is not int or not 1 <= limit <= _MAX_HISTORY:
            raise ValueError("limit must be between 1 and 500.")
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT notification_id, category, subject, created_at, status,
                       attempts, delivered_at, last_error_type
                FROM proactive_notification_outbox
                WHERE owner_id = ? ORDER BY created_at DESC LIMIT ?
            """, (owner_id, limit)).fetchall()
        return [dict(row) for row in rows]


    def enqueue_incident_event(self, *, owner_id: str, event: dict,
                               now: datetime | None = None) -> bool:
        """Insert one incident event per owner; event identity is the dedupe key."""
        owner_id = self._validate_text(owner_id, "owner_id", 200)
        event_id = self._validate_text(event.get("event_id"), "event_id", 64)
        agent_id = self._validate_text(event.get("agent_id"), "agent_id", 80)
        transition = self._validate_text(event.get("transition"), "transition", 32)
        severity = self._validate_text(event.get("severity"), "severity", 32)
        if transition not in {"opened", "severity_changed", "recovered"}:
            raise ValueError("incident_transition_invalid")
        if severity not in {"degradation", "severe_degradation"}:
            raise ValueError("incident_severity_invalid")
        timestamp = self._parse_now(now).isoformat(timespec="seconds")
        notification_id = hashlib.sha256(
            (owner_id + "\\0specialist-incident\\0" + event_id).encode("utf-8")
        ).hexdigest()
        fingerprint = hashlib.sha256(
            ("specialist_incident\\0" + event_id).encode("utf-8")
        ).hexdigest()
        subject = f"{agent_id}:{transition}"
        message = f"Specialist {agent_id} incident {transition.replace('_', ' ')} (severity: {severity})."
        with closing(self._connect()) as db:
            changed = db.execute("""
                INSERT OR IGNORE INTO proactive_notification_outbox
                    (notification_id, owner_id, fingerprint, category, subject,
                     message, created_at, status)
                VALUES (?, ?, ?, 'specialist_incident', ?, ?, ?, 'pending')
            """, (notification_id, owner_id, fingerprint, subject, message, timestamp)).rowcount
        return changed == 1

    def projection_cursor(self, *, projection_name: str) -> str | None:
        projection_name = self._validate_text(projection_name, "projection_name", 100)
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT after_event_id FROM specialist_incident_projection_cursor
                WHERE projection_name=?
            """, (projection_name,)).fetchone()
        return None if row is None else row["after_event_id"]

    def advance_projection_cursor(self, *, projection_name: str,
                                  after_event_id: str, now: datetime | None = None) -> None:
        projection_name = self._validate_text(projection_name, "projection_name", 100)
        after_event_id = self._validate_text(after_event_id, "after_event_id", 64)
        timestamp = self._parse_now(now).isoformat(timespec="seconds")
        with closing(self._connect()) as db:
            db.execute("""
                INSERT INTO specialist_incident_projection_cursor
                    (projection_name, after_event_id, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(projection_name) DO UPDATE SET
                    after_event_id=excluded.after_event_id, updated_at=excluded.updated_at
            """, (projection_name, after_event_id, timestamp))

    def acknowledge(
        self, *, owner_id: str, fingerprint: str, actor_id: str,
        now: datetime | None = None,
    ) -> dict | None:
        """Acknowledge one alert within its owner's namespace; never changes provider state."""
        owner_id = self._validate_text(owner_id, "owner_id", 200)
        actor_id = self._validate_text(actor_id, "actor_id", 200)
        fingerprint = self._validate_text(fingerprint, "fingerprint", 64)
        if not re.fullmatch(r"[a-f0-9]{64}", fingerprint):
            raise ValueError("fingerprint must be a SHA-256 hex digest.")
        timestamp = self._parse_now(now).isoformat(timespec="seconds")
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("""
                UPDATE proactive_alerts
                SET acknowledged_at = COALESCE(acknowledged_at, ?),
                    acknowledged_by = COALESCE(acknowledged_by, ?)
                WHERE owner_id = ? AND fingerprint = ?
            """, (timestamp, actor_id, owner_id, fingerprint)).rowcount
            if changed != 1:
                db.rollback()
                return None
            row = db.execute("""
                SELECT category, subject, message, first_seen, last_seen,
                       occurrence_count, acknowledged_at, acknowledged_by
                FROM proactive_alerts WHERE owner_id = ? AND fingerprint = ?
            """, (owner_id, fingerprint)).fetchone()
            db.commit()
        return dict(row)

    def recent(self, *, owner_id: str, limit: int = 50) -> list[dict]:
        owner_id = self._validate_text(owner_id, "owner_id", 200)
        if type(limit) is not int or not 1 <= limit <= _MAX_HISTORY:
            raise ValueError("limit must be between 1 and 500.")
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT fingerprint, category, subject, message, first_seen, last_seen,
                       last_notified, occurrence_count, acknowledged_at, acknowledged_by
                FROM proactive_alerts WHERE owner_id = ?
                ORDER BY last_seen DESC LIMIT ?
            """, (owner_id, limit)).fetchall()
        return [dict(row) for row in rows]

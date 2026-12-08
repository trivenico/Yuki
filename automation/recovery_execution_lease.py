"""Durable, fail-closed single-execution lease for recovery rehearsals.

SQLite is intentionally single-host/local-filesystem only. Expired leases are
quarantined and never reassigned automatically because the previous process may
still be executing outside the database transaction.
"""
from __future__ import annotations

import os
import re
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator


class RecoveryExecutionLeaseStore:
    def __init__(self, database_path: str, *, max_prepared_records: int = 1000, max_receipt_bytes: int = 262144):
        if not isinstance(database_path, str) or not database_path:
            raise ValueError("recovery_lease_database_path_required")
        if database_path != ":memory:" and not os.path.isabs(database_path):
            raise ValueError("recovery_lease_database_path_must_be_absolute")
        if type(max_prepared_records) is not int or not 1 <= max_prepared_records <= 100000:
            raise ValueError("recovery_prepared_record_limit_invalid")
        if type(max_receipt_bytes) is not int or not 1024 <= max_receipt_bytes <= 1048576:
            raise ValueError("recovery_receipt_size_limit_invalid")
        self.max_prepared_records = max_prepared_records
        self.max_receipt_bytes = max_receipt_bytes
        self.database_path = database_path
        if database_path != ":memory:":
            path = Path(database_path)
            path.parent.mkdir(parents=True, exist_ok=True)
            existed = path.exists()
            with self._connect() as connection:
                self._initialize(connection)
            os.chmod(path, 0o600)
        else:
            self._memory_connection = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
            self._memory_connection.row_factory = sqlite3.Row
            self._initialize(self._memory_connection)

    @contextmanager
    def _connect(self):
        if self.database_path == ":memory:":
            yield self._memory_connection
            return
        connection = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
        finally:
            connection.close()

    @staticmethod
    def _initialize(connection):
        connection.execute("""
            CREATE TABLE IF NOT EXISTS recovery_execution_lease (
                singleton_id INTEGER PRIMARY KEY CHECK(singleton_id=1),
                lease_token TEXT NOT NULL,
                worker_host_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('active','quarantined','released')),
                acquired_at TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                last_heartbeat_at TEXT NOT NULL,
                quarantine_reason TEXT
            )
        """)
        connection.execute("""
            CREATE TABLE IF NOT EXISTS recovery_execution_lease_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                lease_token TEXT NOT NULL,
                event_type TEXT NOT NULL CHECK(event_type IN
                    ('acquired','heartbeat','quarantined','released','operator_cleared')),
                actor_id TEXT NOT NULL,
                evidence_ref TEXT,
                occurred_at TEXT NOT NULL
            )
        """)
        columns = {row[1] for row in connection.execute("PRAGMA table_info(recovery_execution_lease)")}
        if "run_id" not in columns:
            connection.execute("ALTER TABLE recovery_execution_lease ADD COLUMN run_id TEXT NOT NULL DEFAULT 'legacy-unbound'")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS recovery_execution_prepared_evidence (
                run_id TEXT PRIMARY KEY,
                worker_host_id TEXT NOT NULL,
                lease_token_sha256 TEXT NOT NULL,
                receipt_json TEXT NOT NULL,
                receipt_sha256 TEXT NOT NULL,
                evidence_ref TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                persisted_at TEXT NOT NULL
            )
        """)
        connection.executescript("""
            CREATE TRIGGER IF NOT EXISTS recovery_execution_prepared_evidence_no_update
            BEFORE UPDATE ON recovery_execution_prepared_evidence BEGIN
                SELECT RAISE(ABORT, 'recovery_prepared_evidence_immutable');
            END;
            CREATE TRIGGER IF NOT EXISTS recovery_execution_prepared_evidence_no_delete
            BEFORE DELETE ON recovery_execution_prepared_evidence BEGIN
                SELECT RAISE(ABORT, 'recovery_prepared_evidence_immutable');
            END;
        """)
        connection.executescript("""
            CREATE TRIGGER IF NOT EXISTS recovery_execution_lease_events_no_update
            BEFORE UPDATE ON recovery_execution_lease_events BEGIN
                SELECT RAISE(ABORT, 'recovery_lease_events_append_only');
            END;
            CREATE TRIGGER IF NOT EXISTS recovery_execution_lease_events_no_delete
            BEFORE DELETE ON recovery_execution_lease_events BEGIN
                SELECT RAISE(ABORT, 'recovery_lease_events_append_only');
            END;
        """)

    @staticmethod
    def _now(value):
        if value is None:
            value = datetime.now(timezone.utc)
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("recovery_lease_time_must_be_timezone_aware")
        return value.astimezone(timezone.utc)

    @staticmethod
    def _worker_id(value):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", value):
            raise ValueError("recovery_lease_worker_id_invalid")
        return value

    def acquire(self, *, worker_host_id: str, run_id: str | None = None, lease_seconds: int = 3600, now=None) -> dict:
        worker = self._worker_id(worker_host_id)
        run_id = run_id or ("run-" + secrets.token_hex(16))
        if not isinstance(run_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", run_id):
            raise ValueError("recovery_lease_run_id_invalid")
        if type(lease_seconds) is not int or not 60 <= lease_seconds <= 86400:
            raise ValueError("recovery_lease_duration_out_of_range")
        current = self._now(now)
        expires = current + timedelta(seconds=lease_seconds)
        token = secrets.token_urlsafe(32)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM recovery_execution_lease WHERE singleton_id=1").fetchone()
            if row and row["state"] == "active":
                old_expiry = self._now(datetime.fromisoformat(row["expires_at"]))
                if old_expiry <= current:
                    db.execute("UPDATE recovery_execution_lease SET state='quarantined', quarantine_reason='lease_expired' WHERE singleton_id=1")
                    db.execute("INSERT INTO recovery_execution_lease_events(lease_token,event_type,actor_id,evidence_ref,occurred_at) VALUES(?,?,?,?,?)",
                               (row["lease_token"], "quarantined", worker, None, current.isoformat()))
                    db.commit()
                    raise RuntimeError("recovery_execution_lease_quarantined")
                db.rollback()
                raise RuntimeError("recovery_execution_already_active")
            if row and row["state"] == "quarantined":
                db.rollback()
                raise RuntimeError("recovery_execution_lease_quarantined")
            db.execute("""
                INSERT INTO recovery_execution_lease
                (singleton_id,lease_token,worker_host_id,run_id,state,acquired_at,expires_at,last_heartbeat_at,quarantine_reason)
                VALUES(1,?,?,?, 'active',?,?,?,NULL)
                ON CONFLICT(singleton_id) DO UPDATE SET
                    lease_token=excluded.lease_token, worker_host_id=excluded.worker_host_id,
                    run_id=excluded.run_id, state='active', acquired_at=excluded.acquired_at, expires_at=excluded.expires_at,
                    last_heartbeat_at=excluded.last_heartbeat_at, quarantine_reason=NULL
            """, (token, worker, run_id, current.isoformat(), expires.isoformat(), current.isoformat()))
            db.execute("INSERT INTO recovery_execution_lease_events(lease_token,event_type,actor_id,evidence_ref,occurred_at) VALUES(?,?,?,?,?)",
                       (token, "acquired", worker, None, current.isoformat()))
            db.commit()
        return {"lease_token": token, "worker_host_id": worker, "run_id": run_id, "expires_at": expires.isoformat()}

    def heartbeat(self, *, lease_token: str, lease_seconds: int = 3600, now=None) -> dict:
        if not isinstance(lease_token, str) or len(lease_token) < 32:
            raise ValueError("recovery_lease_token_invalid")
        if type(lease_seconds) is not int or not 60 <= lease_seconds <= 86400:
            raise ValueError("recovery_lease_duration_out_of_range")
        current = self._now(now)
        expiry = current + timedelta(seconds=lease_seconds)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM recovery_execution_lease WHERE singleton_id=1").fetchone()
            if not row or row["lease_token"] != lease_token or row["state"] != "active":
                db.rollback()
                raise RuntimeError("recovery_execution_lease_not_owned")
            if self._now(datetime.fromisoformat(row["expires_at"])) <= current:
                db.execute("UPDATE recovery_execution_lease SET state='quarantined',quarantine_reason='lease_expired' WHERE singleton_id=1")
                db.execute("INSERT INTO recovery_execution_lease_events(lease_token,event_type,actor_id,evidence_ref,occurred_at) VALUES(?,?,?,?,?)",
                           (lease_token, "quarantined", row["worker_host_id"], None, current.isoformat()))
                db.commit()
                raise RuntimeError("recovery_execution_lease_quarantined")
            db.execute("UPDATE recovery_execution_lease SET expires_at=?,last_heartbeat_at=? WHERE singleton_id=1",
                       (expiry.isoformat(), current.isoformat()))
            db.execute("INSERT INTO recovery_execution_lease_events(lease_token,event_type,actor_id,evidence_ref,occurred_at) VALUES(?,?,?,?,?)",
                       (lease_token, "heartbeat", row["worker_host_id"], None, current.isoformat()))
            db.commit()
        return {"state": "active", "expires_at": expiry.isoformat()}

    def quarantine(self, *, lease_token: str, reason: str = "execution_outcome_uncertain", now=None) -> dict:
        if not isinstance(lease_token, str) or len(lease_token) < 32:
            raise ValueError("recovery_lease_token_invalid")
        if reason not in ("execution_outcome_uncertain", "worker_shutdown", "worker_health_lost"):
            raise ValueError("recovery_lease_quarantine_reason_invalid")
        current = self._now(now)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM recovery_execution_lease WHERE singleton_id=1").fetchone()
            if not row or row["lease_token"] != lease_token or row["state"] != "active":
                db.rollback()
                raise RuntimeError("recovery_execution_lease_not_owned")
            db.execute("UPDATE recovery_execution_lease SET state='quarantined',quarantine_reason=? WHERE singleton_id=1", (reason,))
            db.execute("INSERT INTO recovery_execution_lease_events(lease_token,event_type,actor_id,evidence_ref,occurred_at) VALUES(?,?,?,?,?)",
                       (lease_token, "quarantined", row["worker_host_id"], reason, current.isoformat()))
            db.commit()
        return {"state": "quarantined", "reason": reason}

    def release(self, *, lease_token: str, now=None) -> dict:
        current = self._now(now)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM recovery_execution_lease WHERE singleton_id=1").fetchone()
            if not row or row["lease_token"] != lease_token or row["state"] == "released":
                db.rollback()
                raise RuntimeError("recovery_execution_lease_not_owned")
            # Normal producer completion may release only its still-active lease.
            # Quarantined executions require signed, operator-approved termination.
            if row["state"] != "active":
                db.rollback()
                raise RuntimeError("quarantined_execution_requires_operator_clearance")
            db.execute("UPDATE recovery_execution_lease SET state='released',quarantine_reason=NULL WHERE singleton_id=1")
            db.execute("INSERT INTO recovery_execution_lease_events(lease_token,event_type,actor_id,evidence_ref,occurred_at) VALUES(?,?,?,?,?)",
                       (lease_token, "released", row["worker_host_id"], None, current.isoformat()))
            db.commit()
        return {"state": "released"}

    def clear_quarantine(self, *, actor_id: str, termination_evidence, now=None) -> dict:
        from automation.recovery_sandbox_termination import VerifiedSandboxTermination
        if not isinstance(actor_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:@-]{0,99}", actor_id):
            raise ValueError("recovery_lease_actor_invalid")
        if not isinstance(termination_evidence, VerifiedSandboxTermination):
            raise TypeError("verified_sandbox_termination_required")
        current = self._now(now)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM recovery_execution_lease WHERE singleton_id=1").fetchone()
            if not row or row["state"] != "quarantined":
                db.rollback()
                raise RuntimeError("recovery_execution_lease_not_quarantined")
            token_hash = __import__("hashlib").sha256(row["lease_token"].encode()).hexdigest()
            if (termination_evidence.worker_host_id != row["worker_host_id"]
                    or termination_evidence.lease_token_sha256 != token_hash
                    or termination_evidence.run_id != row["run_id"]):
                db.rollback()
                raise ValueError("termination_receipt_lease_binding_mismatch")
            # Clearance is bound to the exact immutable receipt prepared for this
            # quarantined run, not merely to a caller-constructed typed object.
            import hashlib
            import json
            prepared = db.execute(
                "SELECT worker_host_id,lease_token_sha256,receipt_json,receipt_sha256,evidence_ref,observed_at "
                "FROM recovery_execution_prepared_evidence WHERE run_id=?",
                (row["run_id"],),
            ).fetchone()
            if not prepared:
                db.rollback()
                raise ValueError("persisted_prepared_recovery_evidence_required")
            if (prepared["worker_host_id"] != row["worker_host_id"]
                    or prepared["lease_token_sha256"] != token_hash
                    or prepared["evidence_ref"] != termination_evidence.evidence_ref
                    or prepared["observed_at"] != termination_evidence.observed_at
                    or prepared["receipt_sha256"] != termination_evidence.receipt_sha256):
                db.rollback()
                raise ValueError("persisted_prepared_recovery_evidence_mismatch")
            try:
                stored_receipt = json.loads(prepared["receipt_json"])
                stored_payload = stored_receipt.get("payload")
                stored_canonical = json.dumps(
                    stored_payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
                )
                stored_digest = hashlib.sha256(stored_canonical.encode("utf-8")).hexdigest()
            except (TypeError, ValueError, AttributeError):
                db.rollback()
                raise ValueError("persisted_prepared_recovery_evidence_corrupt") from None
            if not isinstance(stored_payload, dict) or stored_digest != prepared["receipt_sha256"]:
                db.rollback()
                raise ValueError("persisted_prepared_recovery_evidence_corrupt")
            db.execute("UPDATE recovery_execution_lease SET state='released',quarantine_reason=NULL WHERE singleton_id=1")
            db.execute("INSERT INTO recovery_execution_lease_events(lease_token,event_type,actor_id,evidence_ref,occurred_at) VALUES(?,?,?,?,?)",
                       (row["lease_token"], "operator_cleared", actor_id,
                        termination_evidence.evidence_ref + "#" + termination_evidence.receipt_sha256,
                        current.isoformat()))
            db.commit()
        return {"state": "released", "previous_worker_host_id": row["worker_host_id"],
                "termination_receipt_sha256": termination_evidence.receipt_sha256}

    def quarantine_if_expired(self, now=None) -> dict:
        current = self._now(now)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM recovery_execution_lease WHERE singleton_id=1").fetchone()
            if row and row["state"] == "active" and self._now(datetime.fromisoformat(row["expires_at"])) <= current:
                db.execute("UPDATE recovery_execution_lease SET state='quarantined',quarantine_reason='lease_expired' WHERE singleton_id=1")
                db.execute("INSERT INTO recovery_execution_lease_events(lease_token,event_type,actor_id,evidence_ref,occurred_at) VALUES(?,?,?,?,?)",
                           (row["lease_token"], "quarantined", row["worker_host_id"], "lease_expired", current.isoformat()))
                db.commit()
                return {"state": "quarantined"}
            db.commit()
            return {"state": row["state"] if row else "idle"}

    def persist_prepared_recovery(self, *, termination_evidence, receipt: dict, now=None) -> dict:
        from automation.recovery_sandbox_termination import VerifiedSandboxTermination
        import hashlib
        import json
        if not isinstance(termination_evidence, VerifiedSandboxTermination):
            raise TypeError("verified_sandbox_termination_required")
        if not isinstance(receipt, dict):
            raise ValueError("recovery_termination_receipt_invalid")
        payload = receipt.get("payload") if isinstance(receipt, dict) else None
        if not isinstance(payload, dict):
            raise ValueError("recovery_termination_receipt_invalid")
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        digest = hashlib.sha256(canonical.encode()).hexdigest()
        receipt_json = json.dumps(receipt, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        if len(receipt_json.encode("utf-8")) > self.max_receipt_bytes:
            raise ValueError("recovery_termination_receipt_too_large")
        if digest != termination_evidence.receipt_sha256:
            raise ValueError("recovery_termination_receipt_digest_mismatch")
        current = self._now(now)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM recovery_execution_lease WHERE singleton_id=1").fetchone()
            if not row or row["state"] != "quarantined":
                db.rollback()
                raise RuntimeError("recovery_execution_lease_not_quarantined")
            token_hash = hashlib.sha256(row["lease_token"].encode()).hexdigest()
            if (row["worker_host_id"] != termination_evidence.worker_host_id
                    or row["run_id"] != termination_evidence.run_id
                    or token_hash != termination_evidence.lease_token_sha256):
                db.rollback()
                raise ValueError("prepared_recovery_lease_binding_mismatch")
            existing = db.execute("SELECT * FROM recovery_execution_prepared_evidence WHERE run_id=?", (row["run_id"],)).fetchone()
            if existing:
                if existing["receipt_sha256"] != digest or existing["lease_token_sha256"] != token_hash:
                    db.rollback()
                    raise RuntimeError("prepared_recovery_evidence_conflict")
                db.commit()
                return {"run_id": row["run_id"], "receipt_sha256": digest, "persisted": False}
            count = db.execute("SELECT COUNT(*) FROM recovery_execution_prepared_evidence").fetchone()[0]
            if count >= self.max_prepared_records:
                db.rollback()
                raise RuntimeError("recovery_prepared_evidence_capacity_reached")
            db.execute(
                "INSERT INTO recovery_execution_prepared_evidence(run_id,worker_host_id,lease_token_sha256,receipt_json,receipt_sha256,evidence_ref,observed_at,persisted_at) VALUES(?,?,?,?,?,?,?,?)",
                (row["run_id"], row["worker_host_id"], token_hash, receipt_json, digest,
                 termination_evidence.evidence_ref, termination_evidence.observed_at, current.isoformat()),
            )
            db.commit()
        return {"run_id": termination_evidence.run_id, "receipt_sha256": digest, "persisted": True}

    def verify_prepared_evidence_integrity(self) -> dict:
        import hashlib
        import json
        checked = 0
        with self._connect() as db:
            rows = db.execute("SELECT run_id,receipt_json,receipt_sha256 FROM recovery_execution_prepared_evidence ORDER BY run_id").fetchall()
        for row in rows:
            receipt = json.loads(row["receipt_json"])
            payload = receipt.get("payload") if isinstance(receipt, dict) else None
            if not isinstance(payload, dict):
                return {"valid": False, "checked_records": checked, "failed_run_id": row["run_id"]}
            canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            if hashlib.sha256(canonical.encode()).hexdigest() != row["receipt_sha256"]:
                return {"valid": False, "checked_records": checked, "failed_run_id": row["run_id"]}
            checked += 1
        return {"valid": True, "checked_records": checked}

    def export_prepared_evidence_archive(self, *, limit: int = 100, after: dict | None = None) -> dict:
        """Return a bounded, token-free page for immutable archival."""
        import hashlib
        import json
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("recovery_archive_export_limit_invalid")
        if after is not None:
            if (not isinstance(after, dict) or set(after) != {"persisted_at", "run_id"}
                    or not isinstance(after["persisted_at"], str)
                    or not isinstance(after["run_id"], str) or not after["run_id"]):
                raise ValueError("recovery_archive_cursor_invalid")
        with self._connect() as db:
            if after is None:
                rows = db.execute(
                    "SELECT run_id,worker_host_id,lease_token_sha256,receipt_json,receipt_sha256,evidence_ref,observed_at,persisted_at "
                    "FROM recovery_execution_prepared_evidence ORDER BY persisted_at,run_id LIMIT ?",
                    (limit + 1,),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT run_id,worker_host_id,lease_token_sha256,receipt_json,receipt_sha256,evidence_ref,observed_at,persisted_at "
                    "FROM recovery_execution_prepared_evidence WHERE persisted_at>? OR (persisted_at=? AND run_id>?) "
                    "ORDER BY persisted_at,run_id LIMIT ?",
                    (after["persisted_at"], after["persisted_at"], after["run_id"], limit + 1),
                ).fetchall()
        has_more = len(rows) > limit
        rows = rows[:limit]
        records = [{
            "run_id": row["run_id"], "worker_host_id": row["worker_host_id"],
            "lease_token_sha256": row["lease_token_sha256"], "receipt": json.loads(row["receipt_json"]),
            "receipt_sha256": row["receipt_sha256"], "evidence_ref": row["evidence_ref"],
            "observed_at": row["observed_at"], "persisted_at": row["persisted_at"],
        } for row in rows]
        body = json.dumps(records, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        next_cursor = None
        if rows and has_more:
            next_cursor = {"persisted_at": rows[-1]["persisted_at"], "run_id": rows[-1]["run_id"]}
        return {"version": 1, "record_count": len(records), "records": records,
                "records_sha256": hashlib.sha256(body.encode()).hexdigest(),
                "has_more": has_more, "after": after, "next_cursor": next_cursor}

    def prepared_evidence_inventory(self) -> dict:
        """Return a bounded-identity inventory for archive coverage reconciliation."""
        import hashlib
        import json
        with self._connect() as db:
            rows = db.execute(
                "SELECT run_id,worker_host_id,lease_token_sha256,receipt_sha256,persisted_at "
                "FROM recovery_execution_prepared_evidence ORDER BY persisted_at,run_id LIMIT ?",
                (self.max_prepared_records + 1,),
            ).fetchall()
        if len(rows) > self.max_prepared_records:
            raise RuntimeError("recovery_prepared_evidence_inventory_over_capacity")
        entries = [{"run_id": row["run_id"], "worker_host_id": row["worker_host_id"],
                    "lease_token_sha256": row["lease_token_sha256"],
                    "receipt_sha256": row["receipt_sha256"], "persisted_at": row["persisted_at"]}
                   for row in rows]
        canonical = json.dumps(entries, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return {"record_count": len(entries), "entries": entries,
                "inventory_sha256": hashlib.sha256(canonical.encode()).hexdigest()}

    def load_prepared_recovery(self) -> dict:
        import hashlib
        import json
        with self._connect() as db:
            row = db.execute("SELECT * FROM recovery_execution_lease WHERE singleton_id=1").fetchone()
            if not row or row["state"] != "quarantined":
                raise RuntimeError("recovery_execution_lease_not_quarantined")
            token_hash = hashlib.sha256(row["lease_token"].encode()).hexdigest()
            evidence = db.execute("SELECT * FROM recovery_execution_prepared_evidence WHERE run_id=?", (row["run_id"],)).fetchone()
        if not evidence:
            raise LookupError("prepared_recovery_evidence_not_found")
        if (evidence["worker_host_id"] != row["worker_host_id"]
                or evidence["lease_token_sha256"] != token_hash):
            raise ValueError("prepared_recovery_evidence_binding_mismatch")
        receipt = json.loads(evidence["receipt_json"])
        payload = receipt.get("payload") if isinstance(receipt, dict) else None
        if not isinstance(payload, dict):
            raise ValueError("prepared_recovery_evidence_corrupt")
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        if hashlib.sha256(canonical.encode()).hexdigest() != evidence["receipt_sha256"]:
            raise ValueError("prepared_recovery_evidence_corrupt")
        return {
            "receipt": receipt, "worker_host_id": evidence["worker_host_id"],
            "run_id": evidence["run_id"], "evidence_ref": evidence["evidence_ref"],
            "observed_at": evidence["observed_at"],
            "receipt_sha256": evidence["receipt_sha256"],
        }

    def quarantined_execution_identity_for_host_supervisor(self) -> dict:
        """Return secret execution binding only to the trusted host supervisor."""
        with self._connect() as db:
            row = db.execute("SELECT lease_token,worker_host_id,run_id,state FROM recovery_execution_lease WHERE singleton_id=1").fetchone()
        if not row or row["state"] != "quarantined":
            raise RuntimeError("recovery_execution_lease_not_quarantined")
        return {
            "lease_token": row["lease_token"],
            "worker_host_id": row["worker_host_id"],
            "run_id": row["run_id"],
        }

    def health(self) -> dict:
        with self._connect() as db:
            row = db.execute("SELECT state,worker_host_id,expires_at,quarantine_reason FROM recovery_execution_lease WHERE singleton_id=1").fetchone()
        if not row:
            return {"state": "idle"}
        return dict(row)

    def list_events(self, limit: int = 100) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("recovery_lease_event_limit_invalid")
        with self._connect() as db:
            rows = db.execute("SELECT event_id,event_type,actor_id,evidence_ref,occurred_at FROM recovery_execution_lease_events ORDER BY event_id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(row) for row in rows]

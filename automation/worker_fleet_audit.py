"""Bounded append-only hash-chained audit storage for worker fleet lifecycle.

The chain is tamper-evident, not immutable: an attacker able to rewrite the
entire database can recompute it. SQLite storage is single-host only.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
import uuid
from typing import Any

from core.agent_results import validate_agent_result
from core.sqlite_file_security import prepare_private_sqlite_path

_OPERATIONS = frozenset({"start", "stop"})
_OUTCOMES = frozenset({
    "started", "failed_rolled_back", "failed_with_unresolved",
    "stopped", "shutdown_incomplete",
})
_HASH = re.compile(r"^[a-f0-9]{64}$")
_MAX_PAYLOAD_BYTES = 32_000
_DEFAULT_MAX_ENTRIES = 100_000


class WorkerFleetAuditCapacityError(RuntimeError):
    """Audit ledger is full; new lifecycle evidence cannot be persisted."""


class WorkerFleetAuditStore:
    """Persist bounded lifecycle events in a transactional SHA-256 chain."""

    def __init__(self, database_path: str, *, max_entries: int = _DEFAULT_MAX_ENTRIES):
        if type(max_entries) is not int or not 1 <= max_entries <= 1_000_000:
            raise ValueError("worker_fleet_audit_capacity_invalid")
        self.max_entries = max_entries
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._db() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS worker_fleet_audit (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    operation TEXT NOT NULL CHECK(operation IN ('start','stop')),
                    outcome TEXT NOT NULL CHECK(outcome IN (
                        'started','failed_rolled_back','failed_with_unresolved',
                        'stopped','shutdown_incomplete'
                    )),
                    occurred_at TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    entry_hash TEXT NOT NULL UNIQUE
                )
            """)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @contextmanager
    def _db(self):
        db = self._connect()
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _canonical(value: Any) -> str:
        return json.dumps(
            value, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True, allow_nan=False,
        )

    @classmethod
    def _entry_hash(
        cls, *, sequence: int, event_id: str, operation: str,
        outcome: str, occurred_at: str, payload_json: str,
        previous_hash: str,
    ) -> str:
        material = cls._canonical({
            "sequence": sequence, "event_id": event_id, "operation": operation,
            "outcome": outcome, "occurred_at": occurred_at,
            "payload_json": payload_json, "previous_hash": previous_hash,
        })
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def append(
        self, *, operation: str, outcome: str, payload: dict,
        occurred_at: str | None = None,
    ) -> dict:
        if (not isinstance(operation, str) or operation not in _OPERATIONS
                or not isinstance(outcome, str) or outcome not in _OUTCOMES):
            raise ValueError("worker_fleet_audit_event_invalid")
        if type(payload) is not dict:
            raise ValueError("worker_fleet_audit_payload_invalid")
        try:
            detached = validate_agent_result(
                payload, max_bytes=_MAX_PAYLOAD_BYTES, max_depth=6, max_nodes=500,
            )
        except ValueError as exc:
            # Keep the audit API's stable, machine-readable capacity error even
            # when the shared validator rejects an oversized string/key before
            # canonical serialization reaches the explicit byte-count check.
            if "exceeds the size limit" in str(exc):
                raise ValueError("worker_fleet_audit_payload_too_large") from exc
            raise
        payload_json = self._canonical(detached)
        if len(payload_json.encode("utf-8")) > _MAX_PAYLOAD_BYTES:
            raise ValueError("worker_fleet_audit_payload_too_large")
        timestamp = occurred_at or datetime.now(timezone.utc).isoformat()
        if not isinstance(timestamp, str) or not timestamp or len(timestamp) > 64 or "\x00" in timestamp:
            raise ValueError("worker_fleet_audit_timestamp_invalid")
        try:
            parsed_timestamp = datetime.fromisoformat(timestamp)
        except ValueError as exc:
            raise ValueError("worker_fleet_audit_timestamp_invalid") from exc
        if parsed_timestamp.tzinfo is None:
            raise ValueError("worker_fleet_audit_timestamp_must_be_aware")

        event_id = str(uuid.uuid4())
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT sequence, entry_hash FROM worker_fleet_audit "
                "ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            sequence = 1 if previous is None else previous["sequence"] + 1
            if sequence > self.max_entries:
                raise WorkerFleetAuditCapacityError("worker_fleet_audit_capacity_reached")
            previous_hash = "0" * 64 if previous is None else previous["entry_hash"]
            entry_hash = self._entry_hash(
                sequence=sequence, event_id=event_id, operation=operation,
                outcome=outcome, occurred_at=timestamp, payload_json=payload_json,
                previous_hash=previous_hash,
            )
            db.execute("""
                INSERT INTO worker_fleet_audit(
                    sequence,event_id,operation,outcome,occurred_at,
                    payload_json,previous_hash,entry_hash
                ) VALUES(?,?,?,?,?,?,?,?)
            """, (
                sequence, event_id, operation, outcome, timestamp,
                payload_json, previous_hash, entry_hash,
            ))
        return {
            "sequence": sequence, "event_id": event_id, "operation": operation,
            "outcome": outcome, "occurred_at": timestamp,
            "previous_hash": previous_hash, "entry_hash": entry_hash,
        }

    def list_events(self, *, after_sequence: int = 0, limit: int = 100) -> tuple[dict, ...]:
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("after_sequence_invalid")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit_out_of_range")
        with self._db() as db:
            rows = db.execute("""
                SELECT sequence,event_id,operation,outcome,occurred_at,
                       payload_json,previous_hash,entry_hash
                FROM worker_fleet_audit WHERE sequence > ?
                ORDER BY sequence ASC LIMIT ?
            """, (after_sequence, limit)).fetchall()
        return tuple({
            "sequence": row["sequence"], "event_id": row["event_id"],
            "operation": row["operation"], "outcome": row["outcome"],
            "occurred_at": row["occurred_at"],
            "payload": json.loads(row["payload_json"]),
            "previous_hash": row["previous_hash"], "entry_hash": row["entry_hash"],
        } for row in rows)

    def get_status(self) -> dict:
        with self._db() as db:
            row = db.execute(
                "SELECT COUNT(*) AS entries, MAX(sequence) AS last_sequence "
                "FROM worker_fleet_audit"
            ).fetchone()
        entries = row["entries"]
        return {
            "entries": entries, "capacity": self.max_entries,
            "remaining": max(0, self.max_entries - entries),
            "capacity_reached": entries >= self.max_entries,
            "last_sequence": row["last_sequence"] or 0,
        }

    def verify_integrity(self) -> dict:
        """Verify the complete local chain; cannot detect full-chain rewrites."""
        with self._db() as db:
            rows = db.execute("""
                SELECT sequence,event_id,operation,outcome,occurred_at,
                       payload_json,previous_hash,entry_hash
                FROM worker_fleet_audit ORDER BY sequence ASC
            """).fetchall()
        previous = "0" * 64
        for expected, row in enumerate(rows, start=1):
            if row["sequence"] != expected or row["previous_hash"] != previous:
                return {
                    "valid": False, "verified_entries": expected - 1,
                    "failed_sequence": row["sequence"], "reason": "chain_link_invalid",
                }
            try:
                payload = json.loads(row["payload_json"])
                if self._canonical(payload) != row["payload_json"]:
                    raise ValueError("payload_not_canonical")
                digest = self._entry_hash(
                    sequence=row["sequence"], event_id=row["event_id"],
                    operation=row["operation"], outcome=row["outcome"],
                    occurred_at=row["occurred_at"], payload_json=row["payload_json"],
                    previous_hash=row["previous_hash"],
                )
            except (TypeError, ValueError, json.JSONDecodeError):
                return {
                    "valid": False, "verified_entries": expected - 1,
                    "failed_sequence": row["sequence"], "reason": "entry_invalid",
                }
            if not _HASH.fullmatch(row["entry_hash"]) or row["entry_hash"] != digest:
                return {
                    "valid": False, "verified_entries": expected - 1,
                    "failed_sequence": row["sequence"], "reason": "entry_hash_invalid",
                }
            previous = row["entry_hash"]
        return {
            "valid": True, "verified_entries": len(rows),
            "last_sequence": len(rows), "last_hash": previous,
        }

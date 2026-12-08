"""Append-only, hash-chained audit storage for worker fleet lifecycle reports.

The chain is tamper-evident, not immutable: an attacker able to rewrite the
entire database can recompute it. Use external signed/immutable retention for
stronger forensic guarantees. SQLite storage is single-host only.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
from contextlib import closing
import uuid
from typing import Any

from core.sqlite_file_security import prepare_private_sqlite_path

_OPERATIONS = frozenset({"start", "stop"})
_OUTCOMES = frozenset({
    "started", "failed_rolled_back", "failed_with_unresolved",
    "stopped", "shutdown_incomplete",
})
_HASH = re.compile(r"^[a-f0-9]{64}$")
_MAX_PAYLOAD_BYTES = 32_000


class WorkerFleetAuditStore:
    """Persist lifecycle events in a transactional SHA-256 hash chain."""

    def __init__(self, database_path: str):
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(self._connect()) as db, db:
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

    @staticmethod
    def _canonical(value: Any) -> str:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)

    @classmethod
    def _entry_hash(cls, *, sequence: int, event_id: str, operation: str,
                    outcome: str, occurred_at: str, payload_json: str,
                    previous_hash: str) -> str:
        material = cls._canonical({
            "sequence": sequence, "event_id": event_id, "operation": operation,
            "outcome": outcome, "occurred_at": occurred_at,
            "payload_json": payload_json, "previous_hash": previous_hash,
        })
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def append(self, *, operation: str, outcome: str, payload: dict,
               occurred_at: str | None = None) -> dict:
        if operation not in _OPERATIONS or outcome not in _OUTCOMES:
            raise ValueError("worker_fleet_audit_event_invalid")
        if not isinstance(payload, dict):
            raise ValueError("worker_fleet_audit_payload_invalid")
        payload_json = self._canonical(payload)
        if len(payload_json.encode("utf-8")) > _MAX_PAYLOAD_BYTES:
            raise ValueError("worker_fleet_audit_payload_too_large")
        timestamp = occurred_at or datetime.now(timezone.utc).isoformat()
        if not isinstance(timestamp, str) or not timestamp or len(timestamp) > 64:
            raise ValueError("worker_fleet_audit_timestamp_invalid")
        event_id = str(uuid.uuid4())
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute(
                "SELECT sequence, entry_hash FROM worker_fleet_audit ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            sequence = 1 if previous is None else previous["sequence"] + 1
            previous_hash = "0" * 64 if previous is None else previous["entry_hash"]
            entry_hash = self._entry_hash(
                sequence=sequence, event_id=event_id, operation=operation,
                outcome=outcome, occurred_at=timestamp, payload_json=payload_json,
                previous_hash=previous_hash,
            )
            db.execute("""
                INSERT INTO worker_fleet_audit(
                    sequence, event_id, operation, outcome, occurred_at,
                    payload_json, previous_hash, entry_hash
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (sequence, event_id, operation, outcome, timestamp,
                  payload_json, previous_hash, entry_hash))
        return {
            "sequence": sequence, "event_id": event_id, "operation": operation,
            "outcome": outcome, "occurred_at": timestamp,
            "previous_hash": previous_hash, "entry_hash": entry_hash,
        }

    def list_events(self, *, after_sequence: int = 0, limit: int = 100) -> tuple[dict, ...]:
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("after_sequence_invalid")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit_out_of_range")
        with closing(self._connect()) as db, db:
            rows = db.execute("""
                SELECT sequence, event_id, operation, outcome, occurred_at,
                       payload_json, previous_hash, entry_hash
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

    def verify_integrity(self) -> dict:
        """Verify the complete local chain; this cannot detect full-chain rewrites."""
        with closing(self._connect()) as db, db:
            rows = db.execute("""
                SELECT sequence, event_id, operation, outcome, occurred_at,
                       payload_json, previous_hash, entry_hash
                FROM worker_fleet_audit ORDER BY sequence ASC
            """).fetchall()
        expected_previous = "0" * 64
        for expected_sequence, row in enumerate(rows, start=1):
            if row["sequence"] != expected_sequence or row["previous_hash"] != expected_previous:
                return {"valid": False, "verified_entries": expected_sequence - 1,
                        "failed_sequence": row["sequence"], "reason": "chain_link_invalid"}
            try:
                payload = json.loads(row["payload_json"])
                if self._canonical(payload) != row["payload_json"]:
                    raise ValueError("noncanonical")
                expected_hash = self._entry_hash(
                    sequence=row["sequence"], event_id=row["event_id"],
                    operation=row["operation"], outcome=row["outcome"],
                    occurred_at=row["occurred_at"], payload_json=row["payload_json"],
                    previous_hash=row["previous_hash"],
                )
            except (TypeError, ValueError, json.JSONDecodeError):
                return {"valid": False, "verified_entries": expected_sequence - 1,
                        "failed_sequence": row["sequence"], "reason": "entry_invalid"}
            if not _HASH.fullmatch(row["entry_hash"]) or row["entry_hash"] != expected_hash:
                return {"valid": False, "verified_entries": expected_sequence - 1,
                        "failed_sequence": row["sequence"], "reason": "entry_hash_invalid"}
            expected_previous = row["entry_hash"]
        return {"valid": True, "verified_entries": len(rows),
                "last_sequence": len(rows), "last_hash": expected_previous}

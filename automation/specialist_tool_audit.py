"""Bounded, append-only, hash-chained audit ledger for specialist tool calls.

The ledger refuses new writes at its configured capacity rather than pruning
history and silently breaking the verification chain. SQLite is single-host.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import math
import hashlib
import json
import re
import sqlite3
import uuid
from typing import Any

from core.sqlite_file_security import prepare_private_sqlite_path

_HASH = re.compile(r"^[a-f0-9]{64}$")
_EVENTS = frozenset({"invocation_started", "invocation_completed", "invocation_failed",
                     "invocation_denied", "tool_authorization", "tool_execution"})
_OUTCOMES = frozenset({"started", "completed", "failed", "denied", "allowed"})
_MAX_PAYLOAD_BYTES = 8_000
_DEFAULT_MAX_ENTRIES = 100_000


class SpecialistToolAuditCapacityError(RuntimeError):
    """The audit ledger reached its fixed capacity; operations fail closed."""


class SpecialistToolAuditStore:
    """Persist bounded specialist-tool events in a transactional SHA-256 chain."""

    def __init__(self, database_path: str, *, max_entries: int = _DEFAULT_MAX_ENTRIES):
        if type(max_entries) is not int or not 1 <= max_entries <= 1_000_000:
            raise ValueError("specialist_tool_audit_capacity_invalid")
        self.max_entries = max_entries
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(self._connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS specialist_tool_audit (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT NOT NULL UNIQUE,
                    correlation_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    outcome TEXT NOT NULL,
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
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)

    @staticmethod
    def _validate_payload(value: Any, *, depth: int = 0, active: set[int] | None = None,
                          budget: list[int] | None = None) -> None:
        active = set() if active is None else active
        budget = [512] if budget is None else budget
        budget[0] -= 1
        if budget[0] < 0 or depth > 8:
            raise ValueError("specialist_tool_audit_payload_too_complex")
        if value is None or type(value) in (bool, int, str):
            return
        if type(value) is float:
            if not math.isfinite(value):
                raise ValueError("specialist_tool_audit_payload_invalid")
            return
        if type(value) not in (dict, list):
            raise ValueError("specialist_tool_audit_payload_invalid")
        identity = id(value)
        if identity in active:
            raise ValueError("specialist_tool_audit_payload_invalid")
        active.add(identity)
        try:
            if type(value) is dict:
                for key, item in value.items():
                    if not isinstance(key, str):
                        raise ValueError("specialist_tool_audit_payload_invalid")
                    SpecialistToolAuditStore._validate_payload(
                        item, depth=depth + 1, active=active, budget=budget,
                    )
            else:
                for item in value:
                    SpecialistToolAuditStore._validate_payload(
                        item, depth=depth + 1, active=active, budget=budget,
                    )
        finally:
            active.remove(identity)

    @classmethod
    def _entry_hash(cls, *, sequence: int, event_id: str, correlation_id: str,
                    event_type: str, outcome: str, occurred_at: str,
                    payload_json: str, previous_hash: str) -> str:
        material = cls._canonical({
            "sequence": sequence, "event_id": event_id,
            "correlation_id": correlation_id, "event_type": event_type,
            "outcome": outcome, "occurred_at": occurred_at,
            "payload_json": payload_json, "previous_hash": previous_hash,
        })
        return hashlib.sha256(material.encode("utf-8")).hexdigest()

    def append(self, *, correlation_id: str, event_type: str, outcome: str,
               payload: dict, occurred_at: str | None = None) -> dict:
        try:
            parsed_id = uuid.UUID(correlation_id)
        except (TypeError, ValueError, AttributeError) as exc:
            raise ValueError("specialist_tool_audit_correlation_id_invalid") from exc
        if (str(parsed_id) != correlation_id or not isinstance(event_type, str)
                or event_type not in _EVENTS or not isinstance(outcome, str)
                or outcome not in _OUTCOMES):
            raise ValueError("specialist_tool_audit_event_invalid")
        if not isinstance(payload, dict):
            raise ValueError("specialist_tool_audit_payload_invalid")
        self._validate_payload(payload)
        try:
            payload_json = self._canonical(payload)
            if len(payload_json.encode("utf-8")) > _MAX_PAYLOAD_BYTES:
                raise ValueError("specialist_tool_audit_payload_too_large")
        except (TypeError, RecursionError, UnicodeError) as exc:
            raise ValueError("specialist_tool_audit_payload_invalid") from exc
        timestamp = occurred_at or datetime.now(timezone.utc).isoformat()
        if not isinstance(timestamp, str) or not timestamp or len(timestamp) > 64:
            raise ValueError("specialist_tool_audit_timestamp_invalid")
        try:
            parsed_timestamp = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("specialist_tool_audit_timestamp_invalid") from exc
        if parsed_timestamp.tzinfo is None:
            raise ValueError("specialist_tool_audit_timestamp_invalid")
        timestamp = parsed_timestamp.astimezone(timezone.utc).isoformat()
        event_id = str(uuid.uuid4())
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            last = db.execute(
                "SELECT sequence, entry_hash FROM specialist_tool_audit ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            sequence = 1 if last is None else last["sequence"] + 1
            if sequence > self.max_entries:
                raise SpecialistToolAuditCapacityError("specialist_tool_audit_capacity_reached")
            previous_hash = "0" * 64 if last is None else last["entry_hash"]
            entry_hash = self._entry_hash(
                sequence=sequence, event_id=event_id, correlation_id=correlation_id,
                event_type=event_type, outcome=outcome, occurred_at=timestamp,
                payload_json=payload_json, previous_hash=previous_hash,
            )
            db.execute("""
                INSERT INTO specialist_tool_audit(
                    sequence,event_id,correlation_id,event_type,outcome,occurred_at,
                    payload_json,previous_hash,entry_hash
                ) VALUES(?,?,?,?,?,?,?,?,?)
            """, (sequence,event_id,correlation_id,event_type,outcome,timestamp,
                  payload_json,previous_hash,entry_hash))
        return {"sequence":sequence,"event_id":event_id,"correlation_id":correlation_id,
                "event_type":event_type,"outcome":outcome,"occurred_at":timestamp,
                "previous_hash":previous_hash,"entry_hash":entry_hash}

    def list_events(self, *, after_sequence: int = 0, limit: int = 100,
                    agent_id: str | None = None,
                    correlation_id: str | None = None) -> tuple[dict, ...]:
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("after_sequence_invalid")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit_out_of_range")
        if agent_id is not None and (
            not isinstance(agent_id, str) or
            re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", agent_id) is None
        ):
            raise ValueError("agent_id_invalid")
        if correlation_id is not None:
            try:
                parsed = uuid.UUID(correlation_id)
            except (TypeError, ValueError, AttributeError) as exc:
                raise ValueError("correlation_id_invalid") from exc
            if str(parsed) != correlation_id:
                raise ValueError("correlation_id_invalid")
        clauses, values = ["sequence > ?"], [after_sequence]
        if correlation_id is not None:
            clauses.append("correlation_id = ?")
            values.append(correlation_id)
        if agent_id is not None:
            # Payloads are canonical JSON objects; JSON1 extracts the exact
            # agent_id field rather than performing a lossy substring match.
            clauses.append("json_extract(payload_json, '$.agent_id') = ?")
            values.append(agent_id)
        values.append(limit)
        with closing(self._connect()) as db:
            rows = db.execute(
                "SELECT sequence,event_id,correlation_id,event_type,outcome,occurred_at,"
                "payload_json,previous_hash,entry_hash FROM specialist_tool_audit WHERE "
                + " AND ".join(clauses) + " ORDER BY sequence ASC LIMIT ?", values,
            ).fetchall()
        return tuple({
            "sequence":row["sequence"],"event_id":row["event_id"],
            "correlation_id":row["correlation_id"],"event_type":row["event_type"],
            "outcome":row["outcome"],"occurred_at":row["occurred_at"],
            "payload":json.loads(row["payload_json"]),
            "previous_hash":row["previous_hash"],"entry_hash":row["entry_hash"],
        } for row in rows)

    def get_status(self) -> dict:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT COUNT(*) AS entries, COALESCE(MAX(sequence), 0) AS last_sequence "
                "FROM specialist_tool_audit"
            ).fetchone()
        entries = int(row["entries"])
        return {
            "entries": entries,
            "capacity": self.max_entries,
            "remaining": max(0, self.max_entries - entries),
            "capacity_reached": entries >= self.max_entries,
            "last_sequence": int(row["last_sequence"]),
        }

    @staticmethod
    def _reliability_now(value: datetime | None) -> datetime:
        current = value or datetime.now(timezone.utc)
        if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("reliability_datetime_must_be_aware")
        return current.astimezone(timezone.utc)

    def get_reliability_metrics(
        self, *, window_seconds: int = 86_400, sample_limit: int = 5_000,
        now: datetime | None = None,
    ) -> dict:
        """Return exact invocation counts and bounded latency samples per specialist."""
        if type(window_seconds) is not int or not 60 <= window_seconds <= 604_800:
            raise ValueError("reliability_window_out_of_range")
        if type(sample_limit) is not int or not 1 <= sample_limit <= 5_000:
            raise ValueError("reliability_sample_limit_out_of_range")
        current = self._reliability_now(now)
        cutoff = (current - timedelta(seconds=window_seconds)).isoformat()
        with closing(self._connect()) as db:
            grouped = db.execute("""
                SELECT json_extract(payload_json, '$.agent_id') AS agent_id,
                       event_type, COUNT(*) AS event_count
                FROM specialist_tool_audit
                WHERE occurred_at >= ? AND event_type IN
                    ('invocation_started','invocation_completed','invocation_failed','invocation_denied')
                GROUP BY agent_id, event_type
            """, (cutoff,)).fetchall()
            total = db.execute("""
                SELECT COUNT(*) FROM specialist_tool_audit
                WHERE occurred_at >= ? AND event_type IN
                    ('invocation_started','invocation_completed','invocation_failed','invocation_denied')
            """, (cutoff,)).fetchone()[0]
            agent_count = db.execute("""
                SELECT COUNT(DISTINCT json_extract(payload_json, '$.agent_id'))
                FROM specialist_tool_audit
                WHERE occurred_at >= ? AND event_type IN
                    ('invocation_started','invocation_completed','invocation_failed','invocation_denied')
            """, (cutoff,)).fetchone()[0]
            if agent_count > _MAX_RELIABILITY_AGENTS:
                raise ValueError("reliability_agent_count_exceeds_limit")
            terminal_rows = db.execute("""
                SELECT payload_json FROM specialist_tool_audit
                WHERE occurred_at >= ? AND event_type IN ('invocation_completed','invocation_failed')
                ORDER BY sequence DESC LIMIT ?
            """, (cutoff, sample_limit + 1)).fetchall()
        agents = {}
        for row in grouped:
            agent_id = row["agent_id"]
            if not isinstance(agent_id, str) or re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", agent_id
            ) is None:
                continue
            item = agents.setdefault(agent_id, {
                "agent_id": agent_id, "started": 0, "completed": 0,
                "failed": 0, "denied": 0, "terminal_events": 0,
                "failure_rate": None, "latency_samples": 0,
                "latency_min_ms": None, "latency_max_ms": None,
                "latency_avg_ms": None,
            })
            key = {
                "invocation_started": "started",
                "invocation_completed": "completed",
                "invocation_failed": "failed",
                "invocation_denied": "denied",
            }[row["event_type"]]
            item[key] = row["event_count"]
        latency_values = {agent_id: [] for agent_id in agents}
        terminal_sample = terminal_rows[:sample_limit]
        for row in terminal_sample:
            try:
                payload = json.loads(row["payload_json"])
            except (TypeError, ValueError, json.JSONDecodeError):
                continue
            agent_id, duration = payload.get("agent_id"), payload.get("duration_ms")
            if (isinstance(agent_id, str) and agent_id in latency_values
                    and type(duration) is int and 0 <= duration <= 86_400_000):
                latency_values[agent_id].append(duration)
        for agent_id, item in agents.items():
            terminal = item["completed"] + item["failed"] + item["denied"]
            item["terminal_events"] = terminal
            item["failure_rate"] = round((item["failed"] + item["denied"]) / terminal, 4) if terminal else None
            values = latency_values[agent_id]
            if values:
                item["latency_samples"] = len(values)
                item["latency_min_ms"] = min(values)
                item["latency_max_ms"] = max(values)
                item["latency_avg_ms"] = round(sum(values) / len(values), 2)
        return {
            "window_started_at": cutoff,
            "window_ended_at": current.isoformat(),
            "window_seconds": window_seconds,
            "event_count": total,
            "terminal_event_sample_count": len(terminal_sample),
            "sample_limit": sample_limit,
            "sample_truncated": len(terminal_rows) > sample_limit,
            "agents": [agents[key] for key in sorted(agents)],
        }

    def get_reliability_trends(
        self, *, days: int = 7, minimum_terminal_events: int = 5,
        now: datetime | None = None,
    ) -> dict:
        """Return exact daily invocation counts with conservative sample thresholds."""
        if type(days) is not int or not 2 <= days <= 30:
            raise ValueError("reliability_trend_days_out_of_range")
        if type(minimum_terminal_events) is not int or not 3 <= minimum_terminal_events <= 100:
            raise ValueError("reliability_minimum_terminal_events_out_of_range")
        current = self._reliability_now(now)
        start = (current - timedelta(days=days - 1)).date().isoformat()
        end = current.date().isoformat()
        start_at, end_at = start + "T00:00:00", end + "T23:59:59.999999"
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT substr(occurred_at, 1, 10) AS day,
                       json_extract(payload_json, '$.agent_id') AS agent_id,
                       event_type, COUNT(*) AS event_count
                FROM specialist_tool_audit
                WHERE occurred_at >= ? AND occurred_at <= ? AND event_type IN
                    ('invocation_started','invocation_completed','invocation_failed','invocation_denied')
                GROUP BY day, agent_id, event_type ORDER BY day ASC, agent_id ASC
            """, (start_at, end_at)).fetchall()
            total = db.execute("""
                SELECT COUNT(*) FROM specialist_tool_audit
                WHERE occurred_at >= ? AND occurred_at <= ? AND event_type IN
                    ('invocation_started','invocation_completed','invocation_failed','invocation_denied')
            """, (start_at, end_at)).fetchone()[0]
            agent_count = db.execute("""
                SELECT COUNT(DISTINCT json_extract(payload_json, '$.agent_id'))
                FROM specialist_tool_audit
                WHERE occurred_at >= ? AND occurred_at <= ? AND event_type IN
                    ('invocation_started','invocation_completed','invocation_failed','invocation_denied')
            """, (start_at, end_at)).fetchone()[0]
            if agent_count > _MAX_RELIABILITY_AGENTS:
                raise ValueError("reliability_agent_count_exceeds_limit")
        agents = {}
        for row in rows:
            agent_id = row["agent_id"]
            if not isinstance(agent_id, str) or re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", agent_id
            ) is None:
                continue
            by_day = agents.setdefault(agent_id, {})
            counts = by_day.setdefault(row["day"], {
                "started": 0, "completed": 0, "failed": 0, "denied": 0,
            })
            counts[{
                "invocation_started": "started",
                "invocation_completed": "completed",
                "invocation_failed": "failed",
                "invocation_denied": "denied",
            }[row["event_type"]]] = row["event_count"]
        output = []
        for agent_id in sorted(agents):
            daily = []
            for day in sorted(agents[agent_id]):
                counts = agents[agent_id][day]
                terminal = counts["completed"] + counts["failed"] + counts["denied"]
                failures = counts["failed"] + counts["denied"]
                raw_rate = failures / terminal if terminal else None
                rate = round(raw_rate, 4) if raw_rate is not None else None
                if terminal < minimum_terminal_events:
                    signal = "insufficient_data"
                elif raw_rate >= 0.5:
                    signal = "severe_degradation"
                elif raw_rate >= 0.2:
                    signal = "degradation"
                else:
                    signal = "within_threshold"
                daily.append({
                    "date": day, **counts, "terminal_events": terminal,
                    "failure_rate": rate, "signal": signal,
                })
            output.append({"agent_id": agent_id, "days": daily})
        return {
            "window_started_date": start, "window_ended_date": end,
            "days": days, "minimum_terminal_events": minimum_terminal_events,
            "event_count": total, "sampled": False, "agents": output,
            "signal_policy": {
                "insufficient_data_below": minimum_terminal_events,
                "degradation_failure_rate": 0.2,
                "severe_degradation_failure_rate": 0.5,
                "denied_counts_as_failure": True,
            },
        }

    def verify_integrity(self) -> dict:
        # Iterate the cursor rather than fetchall(): the configured ledger can
        # contain up to one million entries, so verification must stay bounded.
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT sequence,event_id,correlation_id,event_type,outcome,occurred_at,
                       payload_json,previous_hash,entry_hash
                FROM specialist_tool_audit ORDER BY sequence ASC
            """)
            previous = "0" * 64
            verified = 0
            for expected, row in enumerate(rows, start=1):
                if row["sequence"] != expected or row["previous_hash"] != previous:
                    return {"valid": False, "verified_entries": expected - 1,
                            "failed_sequence": row["sequence"], "reason": "chain_link_invalid"}
                try:
                    payload = json.loads(row["payload_json"])
                    if self._canonical(payload) != row["payload_json"]:
                        raise ValueError("noncanonical")
                    digest = self._entry_hash(
                        sequence=row["sequence"], event_id=row["event_id"],
                        correlation_id=row["correlation_id"], event_type=row["event_type"],
                        outcome=row["outcome"], occurred_at=row["occurred_at"],
                        payload_json=row["payload_json"], previous_hash=row["previous_hash"],
                    )
                except (TypeError, ValueError, json.JSONDecodeError, RecursionError):
                    return {"valid": False, "verified_entries": expected - 1,
                            "failed_sequence": row["sequence"], "reason": "entry_invalid"}
                if not _HASH.fullmatch(row["entry_hash"]) or row["entry_hash"] != digest:
                    return {"valid": False, "verified_entries": expected - 1,
                            "failed_sequence": row["sequence"], "reason": "entry_hash_invalid"}
                previous = row["entry_hash"]
                verified = expected
        return {"valid": True, "verified_entries": verified, "last_sequence": verified,
                "last_hash": previous}

"""Bounded, append-only, hash-chained audit ledger for specialist tool calls.

The ledger refuses new writes at its configured capacity rather than pruning
history and silently breaking the verification chain. SQLite is single-host.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
import sqlite3
from contextlib import closing
import uuid
from typing import Any

from core.sqlite_file_security import prepare_private_sqlite_path

_HASH = re.compile(r"^[a-f0-9]{64}$")
_EVENTS = frozenset({"invocation_started", "invocation_completed", "invocation_failed",
                     "invocation_denied", "tool_authorization", "tool_execution", "memory_management"})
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
                CREATE TABLE IF NOT EXISTS specialist_tool_incidents (
                    incident_id TEXT PRIMARY KEY,
                    agent_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('open','recovered')),
                    severity TEXT NOT NULL CHECK(severity IN ('degradation','severe_degradation')),
                    failure_rate REAL NOT NULL,
                    terminal_events INTEGER NOT NULL,
                    first_detected_at TEXT NOT NULL,
                    last_observed_at TEXT NOT NULL,
                    recovered_at TEXT,
                    evidence_json TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS specialist_one_open_incident
                ON specialist_tool_incidents(agent_id) WHERE status = 'open'
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS specialist_incident_transitions (
                    event_id TEXT PRIMARY KEY,
                    incident_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    transition TEXT NOT NULL CHECK(transition IN ('opened','severity_changed','recovered')),
                    severity TEXT NOT NULL CHECK(severity IN ('degradation','severe_degradation')),
                    occurred_at TEXT NOT NULL,
                    UNIQUE(incident_id, transition, severity, occurred_at)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS specialist_incident_transitions_agent
                ON specialist_incident_transitions(agent_id, occurred_at DESC)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS specialist_incident_scan_schedule (
                    schedule_id INTEGER PRIMARY KEY CHECK(schedule_id = 1),
                    enabled INTEGER NOT NULL CHECK(enabled IN (0,1)),
                    interval_seconds INTEGER NOT NULL CHECK(interval_seconds BETWEEN 60 AND 604800),
                    next_run_at TEXT,
                    last_run_at TEXT,
                    lease_token TEXT,
                    lease_expires_at TEXT,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0
                )
            """)
            db.execute("""
                INSERT OR IGNORE INTO specialist_incident_scan_schedule(
                    schedule_id, enabled, interval_seconds, next_run_at,
                    last_run_at, lease_token, lease_expires_at, consecutive_failures
                ) VALUES(1,0,3600,NULL,NULL,NULL,NULL,0)
            """)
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
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)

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
        if str(parsed_id) != correlation_id or event_type not in _EVENTS or outcome not in _OUTCOMES:
            raise ValueError("specialist_tool_audit_event_invalid")
        if not isinstance(payload, dict):
            raise ValueError("specialist_tool_audit_payload_invalid")
        payload_json = self._canonical(payload)
        if len(payload_json.encode("utf-8")) > _MAX_PAYLOAD_BYTES:
            raise ValueError("specialist_tool_audit_payload_too_large")
        timestamp = occurred_at or datetime.now(timezone.utc).isoformat()
        if not isinstance(timestamp, str) or not timestamp or len(timestamp) > 64:
            raise ValueError("specialist_tool_audit_timestamp_invalid")
        event_id = str(uuid.uuid4())
        with closing(self._connect()) as db, db:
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
        if agent_id is not None and (not isinstance(agent_id, str) or
                not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", agent_id)):
            raise ValueError("agent_id_invalid")
        if correlation_id is not None:
            try:
                parsed = uuid.UUID(correlation_id)
            except (TypeError, ValueError, AttributeError) as exc:
                raise ValueError("correlation_id_invalid") from exc
            if str(parsed) != correlation_id:
                raise ValueError("correlation_id_invalid")
        clauses, params = ["sequence > ?"], [after_sequence]
        if agent_id is not None:
            clauses.append("json_extract(payload_json, '$.agent_id') = ?")
            params.append(agent_id)
        if correlation_id is not None:
            clauses.append("correlation_id = ?")
            params.append(correlation_id)
        params.append(limit)
        with closing(self._connect()) as db, db:
            rows = db.execute("""
                SELECT sequence,event_id,correlation_id,event_type,outcome,occurred_at,
                       payload_json,previous_hash,entry_hash
                FROM specialist_tool_audit WHERE """ + " AND ".join(clauses) +
                " ORDER BY sequence ASC LIMIT ?", params).fetchall()
        return tuple({
            "sequence":row["sequence"],"event_id":row["event_id"],
            "correlation_id":row["correlation_id"],"event_type":row["event_type"],
            "outcome":row["outcome"],"occurred_at":row["occurred_at"],
            "payload":json.loads(row["payload_json"]),
            "previous_hash":row["previous_hash"],"entry_hash":row["entry_hash"],
        } for row in rows)

    def get_status(self) -> dict:
        """Return bounded capacity metadata without exposing audit payloads."""
        with closing(self._connect()) as db, db:
            row = db.execute(
                "SELECT COUNT(*) AS entries, MAX(sequence) AS last_sequence "
                "FROM specialist_tool_audit"
            ).fetchone()
        entries = row["entries"]
        return {
            "entries": entries,
            "capacity": self.max_entries,
            "remaining": max(0, self.max_entries - entries),
            "capacity_reached": entries >= self.max_entries,
            "last_sequence": row["last_sequence"] or 0,
        }

    def get_reliability_metrics(self, *, window_seconds: int = 86_400,
                                sample_limit: int = 5_000) -> dict:
        """Summarize invocation reliability over a bounded event-time window.

        Counts are exact for the window. Latency statistics use the newest
        bounded terminal-event sample and are explicitly marked when truncated.
        """
        if type(window_seconds) is not int or not 60 <= window_seconds <= 604_800:
            raise ValueError("window_seconds_out_of_range")
        if type(sample_limit) is not int or not 1 <= sample_limit <= 5_000:
            raise ValueError("sample_limit_out_of_range")
        now = datetime.now(timezone.utc)
        window_start = now - timedelta(seconds=window_seconds)
        cutoff = window_start.isoformat()
        with closing(self._connect()) as db, db:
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
            rows = db.execute("""
                SELECT sequence, event_type, payload_json
                FROM specialist_tool_audit
                WHERE occurred_at >= ? AND event_type IN
                    ('invocation_completed','invocation_failed')
                ORDER BY sequence DESC LIMIT ?
            """, (cutoff, sample_limit + 1)).fetchall()
        agents = {}
        for row in grouped:
            agent_id = row["agent_id"]
            if not isinstance(agent_id, str) or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", agent_id
            ):
                continue
            item = agents.setdefault(agent_id, {
                "agent_id": agent_id, "started": 0, "completed": 0, "failed": 0, "denied": 0,
                "latency_samples": 0, "latency_min_ms": None,
                "latency_max_ms": None, "latency_avg_ms": None,
            })
            key = {"invocation_started": "started",
                   "invocation_completed": "completed",
                   "invocation_failed": "failed",
                   "invocation_denied": "denied"}[row["event_type"]]
            item[key] = row["event_count"]
        latency_values = {agent_id: [] for agent_id in agents}
        terminal_rows = rows[:sample_limit]
        for row in terminal_rows:
            payload = json.loads(row["payload_json"])
            agent_id, duration = payload.get("agent_id"), payload.get("duration_ms")
            if (isinstance(agent_id, str) and agent_id in latency_values
                    and type(duration) is int and 0 <= duration <= 86_400_000):
                latency_values[agent_id].append(duration)
        for agent_id, values in latency_values.items():
            if values:
                agents[agent_id]["latency_samples"] = len(values)
                agents[agent_id]["latency_min_ms"] = min(values)
                agents[agent_id]["latency_max_ms"] = max(values)
                agents[agent_id]["latency_avg_ms"] = round(sum(values) / len(values), 2)
        return {
            "window_started_at": cutoff,
            "window_ended_at": now.isoformat(),
            "window_seconds": window_seconds,
            "event_count": total,
            "terminal_event_sample_count": len(terminal_rows),
            "sample_limit": sample_limit,
            "sample_truncated": len(rows) > sample_limit,
            "agents": [agents[key] for key in sorted(agents)],
        }

    def get_reliability_trends(self, *, days: int = 7,
                               minimum_terminal_events: int = 5,
                               now: datetime | None = None) -> dict:
        """Return exact daily invocation counts and conservative degradation signals."""
        if type(days) is not int or not 2 <= days <= 30:
            raise ValueError("trend_days_out_of_range")
        if type(minimum_terminal_events) is not int or not 3 <= minimum_terminal_events <= 100:
            raise ValueError("minimum_terminal_events_out_of_range")
        now = self._schedule_now(now)
        start = (now - timedelta(days=days - 1)).date().isoformat()
        end = now.date().isoformat()
        with closing(self._connect()) as db, db:
            rows = db.execute("""
                SELECT substr(occurred_at, 1, 10) AS day,
                       json_extract(payload_json, '$.agent_id') AS agent_id,
                       event_type, COUNT(*) AS event_count
                FROM specialist_tool_audit
                WHERE occurred_at >= ? AND occurred_at <= ?
                  AND event_type IN ('invocation_started','invocation_completed',
                                     'invocation_failed','invocation_denied')
                GROUP BY day, agent_id, event_type
                ORDER BY day ASC, agent_id ASC
            """, (start + "T00:00:00", end + "T23:59:59.999999")).fetchall()
            total = db.execute("""
                SELECT COUNT(*) FROM specialist_tool_audit
                WHERE occurred_at >= ? AND occurred_at <= ?
                  AND event_type IN ('invocation_started','invocation_completed',
                                     'invocation_failed','invocation_denied')
            """, (start + "T00:00:00", end + "T23:59:59.999999")).fetchone()[0]
        agents = {}
        for row in rows:
            agent_id = row["agent_id"]
            if not isinstance(agent_id, str) or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9_.-]{0,79}", agent_id
            ):
                continue
            agent = agents.setdefault(agent_id, {})
            day = agent.setdefault(row["day"], {
                "started": 0, "completed": 0, "failed": 0, "denied": 0,
            })
            key = {
                "invocation_started": "started",
                "invocation_completed": "completed",
                "invocation_failed": "failed",
                "invocation_denied": "denied",
            }[row["event_type"]]
            day[key] = row["event_count"]
        output = []
        for agent_id in sorted(agents):
            daily = []
            for day in sorted(agents[agent_id]):
                counts = agents[agent_id][day]
                terminal = counts["completed"] + counts["failed"] + counts["denied"]
                failures = counts["failed"] + counts["denied"]
                rate = round(failures / terminal, 4) if terminal else None
                if terminal < minimum_terminal_events:
                    signal = "insufficient_data"
                elif rate >= 0.5:
                    signal = "severe_degradation"
                elif rate >= 0.2:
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

    @staticmethod
    def _schedule_now(value: datetime | None) -> datetime:
        current = value or datetime.now(timezone.utc)
        if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("incident_schedule_datetime_must_be_aware")
        return current.astimezone(timezone.utc)

    def get_incident_scan_schedule(self) -> dict:
        with closing(self._connect()) as db, db:
            row = db.execute(
                "SELECT * FROM specialist_incident_scan_schedule WHERE schedule_id=1"
            ).fetchone()
        return {
            "enabled": bool(row["enabled"]),
            "interval_seconds": row["interval_seconds"],
            "next_run_at": row["next_run_at"],
            "last_run_at": row["last_run_at"],
            "lease_expires_at": row["lease_expires_at"],
            "consecutive_failures": row["consecutive_failures"],
        }

    def configure_incident_scan_schedule(
        self, *, enabled: bool, interval_seconds: int,
        now: datetime | None = None,
    ) -> dict:
        if not isinstance(enabled, bool):
            raise ValueError("incident_schedule_enabled_invalid")
        if type(interval_seconds) is not int or not 60 <= interval_seconds <= 604800:
            raise ValueError("incident_schedule_interval_out_of_range")
        current = self._schedule_now(now)
        next_run = current.isoformat() if enabled else None
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                UPDATE specialist_incident_scan_schedule
                SET enabled=?, interval_seconds=?, next_run_at=?,
                    lease_token=NULL, lease_expires_at=NULL,
                    consecutive_failures=0
                WHERE schedule_id=1
            """, (int(enabled), interval_seconds, next_run))
        return self.get_incident_scan_schedule()

    def claim_due_incident_scan(
        self, *, worker_id: str, now: datetime | None = None,
        lease_seconds: int = 60,
    ) -> dict | None:
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("incident_schedule_worker_id_invalid")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("incident_schedule_lease_invalid")
        current = self._schedule_now(now)
        timestamp = current.isoformat()
        token = str(uuid.uuid4())
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM specialist_incident_scan_schedule WHERE schedule_id=1"
            ).fetchone()
            if not row["enabled"] or not row["next_run_at"] or row["next_run_at"] > timestamp:
                return None
            if row["lease_expires_at"] and row["lease_expires_at"] > timestamp:
                return None
            expires = (current + timedelta(seconds=lease_seconds)).isoformat()
            changed = db.execute("""
                UPDATE specialist_incident_scan_schedule
                SET lease_token=?, lease_expires_at=?
                WHERE schedule_id=1 AND enabled=1
            """, (token, expires)).rowcount
            if changed != 1:
                return None
        return {"worker_id": worker_id.strip(), "lease_token": token,
                "claimed_at": timestamp, "lease_expires_at": expires}

    def complete_incident_scan(
        self, *, lease_token: str, now: datetime | None = None,
    ) -> dict:
        if not isinstance(lease_token, str) or not lease_token:
            raise ValueError("incident_schedule_lease_token_invalid")
        current = self._schedule_now(now)
        timestamp = current.isoformat()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT interval_seconds, enabled FROM specialist_incident_scan_schedule "
                "WHERE schedule_id=1 AND lease_token=?", (lease_token,)
            ).fetchone()
            if row is None:
                raise RuntimeError("incident_schedule_lease_lost")
            next_run = (current + timedelta(seconds=row["interval_seconds"])).isoformat() if row["enabled"] else None
            db.execute("""
                UPDATE specialist_incident_scan_schedule
                SET last_run_at=?, next_run_at=?, lease_token=NULL,
                    lease_expires_at=NULL, consecutive_failures=0
                WHERE schedule_id=1 AND lease_token=?
            """, (timestamp, next_run, lease_token))
        return self.get_incident_scan_schedule()

    def fail_incident_scan(
        self, *, lease_token: str, now: datetime | None = None,
    ) -> dict:
        if not isinstance(lease_token, str) or not lease_token:
            raise ValueError("incident_schedule_lease_token_invalid")
        current = self._schedule_now(now)
        timestamp = current.isoformat()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT interval_seconds, consecutive_failures, enabled "
                "FROM specialist_incident_scan_schedule WHERE schedule_id=1 AND lease_token=?",
                (lease_token,),
            ).fetchone()
            if row is None:
                raise RuntimeError("incident_schedule_lease_lost")
            failures = row["consecutive_failures"] + 1
            delay = min(row["interval_seconds"], 60 * (2 ** min(failures - 1, 10)))
            next_run = (current + timedelta(seconds=delay)).isoformat() if row["enabled"] else None
            db.execute("""
                UPDATE specialist_incident_scan_schedule
                SET next_run_at=?, lease_token=NULL, lease_expires_at=NULL,
                    consecutive_failures=?
                WHERE schedule_id=1 AND lease_token=?
            """, (next_run, failures, lease_token))
        return self.get_incident_scan_schedule()

    def evaluate_reliability_incidents(
        self, *, minimum_terminal_events: int = 5, now: datetime | None = None,
    ) -> dict:
        """Idempotently manage incidents using repeated daily degradation or a severe spike."""
        if type(minimum_terminal_events) is not int or not 3 <= minimum_terminal_events <= 100:
            raise ValueError("minimum_terminal_events_out_of_range")
        current = self._schedule_now(now)
        trends = self.get_reliability_trends(
            days=3, minimum_terminal_events=minimum_terminal_events, now=current,
        )
        today = current.date().isoformat()
        now = current.isoformat()
        observed = {}
        for agent in trends["agents"]:
            days = agent["days"]
            today_row = next((item for item in days if item["date"] == today), None)
            degraded = [item for item in days
                        if item["signal"] in ("degradation", "severe_degradation")]
            if today_row and today_row["signal"] == "within_threshold":
                observed[agent["agent_id"]] = {
                    "signal": "within_threshold", "today": today_row, "history": days[-3:],
                }
            elif today_row and today_row["signal"] == "severe_degradation":
                observed[agent["agent_id"]] = {
                    "signal": "severe_degradation", "today": today_row, "history": days[-3:],
                }
            elif len(degraded) >= 2:
                severe_days = sum(item["signal"] == "severe_degradation" for item in degraded)
                observed[agent["agent_id"]] = {
                    "signal": "severe_degradation" if severe_days >= 2 else "degradation",
                    "today": today_row, "history": days[-3:],
                }
        created, updated, recovered = [], [], []
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")

            def record_transition(incident_id, agent_id, transition, severity):
                db.execute("""
                    INSERT INTO specialist_incident_transitions
                        (event_id, incident_id, agent_id, transition, severity, occurred_at)
                    VALUES(?,?,?,?,?,?)
                """, (str(uuid.uuid4()), incident_id, agent_id, transition, severity, now))

            for agent_id, evidence in observed.items():
                existing = db.execute("""
                    SELECT incident_id, severity FROM specialist_tool_incidents
                    WHERE agent_id = ? AND status = 'open'
                """, (agent_id,)).fetchone()
                if evidence["signal"] == "within_threshold":
                    if existing:
                        db.execute("""
                            UPDATE specialist_tool_incidents
                            SET status='recovered', recovered_at=?, last_observed_at=?,
                                evidence_json=?
                            WHERE incident_id=?
                        """, (now, now, self._canonical(evidence), existing["incident_id"]))
                        record_transition(
                            existing["incident_id"], agent_id, "recovered",
                            # Preserve the incident's last severity in the transition record.
                            db.execute(
                                "SELECT severity FROM specialist_tool_incidents WHERE incident_id=?",
                                (existing["incident_id"],),
                            ).fetchone()["severity"],
                        )
                        recovered.append(existing["incident_id"])
                    continue
                severity = evidence["signal"]
                today_row = evidence["today"]
                representative = (
                    today_row if today_row and today_row["signal"] in
                    ("degradation", "severe_degradation") else next(
                        item for item in reversed(evidence["history"])
                        if item["signal"] in ("degradation", "severe_degradation")
                    )
                )
                rate = representative["failure_rate"]
                terminal = representative["terminal_events"]
                evidence_json = self._canonical(evidence)
                if existing:
                    db.execute("""
                        UPDATE specialist_tool_incidents
                        SET severity=?, failure_rate=?, terminal_events=?,
                            last_observed_at=?, evidence_json=?
                        WHERE incident_id=?
                    """, (severity, rate, terminal, now, evidence_json, existing["incident_id"]))
                    if existing["severity"] != severity:
                        record_transition(
                            existing["incident_id"], agent_id, "severity_changed", severity,
                        )
                    updated.append(existing["incident_id"])
                else:
                    incident_id = str(uuid.uuid4())
                    db.execute("""
                        INSERT INTO specialist_tool_incidents(
                            incident_id,agent_id,status,severity,failure_rate,
                            terminal_events,first_detected_at,last_observed_at,
                            recovered_at,evidence_json
                        ) VALUES(?,?,'open',?,?,?,?,?,NULL,?)
                    """, (incident_id, agent_id, severity, rate, terminal,
                          now, now, evidence_json))
                    record_transition(incident_id, agent_id, "opened", severity)
                    created.append(incident_id)
        return {"created": created, "updated": updated, "recovered": recovered,
                "evaluated_at": now, "window_days": 3, "window_date": today,
                "minimum_terminal_events": minimum_terminal_events,
                "detection_policy": {
                    "severe_current_day_opens_immediately": True,
                    "otherwise_degraded_days_required": 2,
                    "history_window_days": 3,
                    "recovery_requires_current_day_within_threshold": True,
                }}


    def list_incident_transitions(self, *, after_event_id: str | None = None,
                                  limit: int = 100) -> tuple[dict, ...]:
        """Return bounded durable incident lifecycle events in chronological order."""
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("incident_transition_limit_out_of_range")
        if after_event_id is not None:
            try:
                uuid.UUID(after_event_id)
            except (ValueError, TypeError, AttributeError):
                raise ValueError("incident_transition_cursor_invalid") from None
        with closing(self._connect()) as db, db:
            if after_event_id is None:
                rows = db.execute("""
                    SELECT event_id, incident_id, agent_id, transition, severity, occurred_at
                    FROM specialist_incident_transitions
                    ORDER BY rowid ASC LIMIT ?
                """, (limit,)).fetchall()
            else:
                cursor = db.execute("""
                    SELECT rowid AS insertion_sequence FROM specialist_incident_transitions
                    WHERE event_id=?
                """, (after_event_id,)).fetchone()
                if cursor is None:
                    raise ValueError("incident_transition_cursor_unknown")
                rows = db.execute("""
                    SELECT event_id, incident_id, agent_id, transition, severity, occurred_at
                    FROM specialist_incident_transitions
                    WHERE rowid > ?
                    ORDER BY rowid ASC LIMIT ?
                """, (cursor["insertion_sequence"], limit)).fetchall()
        return tuple(dict(row) for row in rows)

    def list_reliability_incidents(self, *, status: str = "open",
                                   limit: int = 100) -> tuple[dict, ...]:
        if status not in ("open", "recovered", "all"):
            raise ValueError("incident_status_invalid")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("incident_limit_out_of_range")
        where = "" if status == "all" else "WHERE status = ?"
        params = () if status == "all" else (status,)
        with closing(self._connect()) as db, db:
            rows = db.execute(f"""
                SELECT incident_id,agent_id,status,severity,failure_rate,
                       terminal_events,first_detected_at,last_observed_at,
                       recovered_at,evidence_json
                FROM specialist_tool_incidents {where}
                ORDER BY last_observed_at DESC LIMIT ?
            """, (*params, limit)).fetchall()
        return tuple({
            "incident_id": row["incident_id"], "agent_id": row["agent_id"],
            "status": row["status"], "severity": row["severity"],
            "failure_rate": row["failure_rate"], "terminal_events": row["terminal_events"],
            "first_detected_at": row["first_detected_at"],
            "last_observed_at": row["last_observed_at"],
            "recovered_at": row["recovered_at"],
            "evidence": json.loads(row["evidence_json"]),
        } for row in rows)

    def verify_integrity(self) -> dict:
        with closing(self._connect()) as db, db:
            rows = db.execute("""
                SELECT sequence,event_id,correlation_id,event_type,outcome,occurred_at,
                       payload_json,previous_hash,entry_hash
                FROM specialist_tool_audit ORDER BY sequence ASC
            """).fetchall()
        previous = "0" * 64
        for expected, row in enumerate(rows, start=1):
            if row["sequence"] != expected or row["previous_hash"] != previous:
                return {"valid":False,"verified_entries":expected-1,
                        "failed_sequence":row["sequence"],"reason":"chain_link_invalid"}
            try:
                payload = json.loads(row["payload_json"])
                if self._canonical(payload) != row["payload_json"]:
                    raise ValueError("noncanonical")
                digest = self._entry_hash(
                    sequence=row["sequence"],event_id=row["event_id"],
                    correlation_id=row["correlation_id"],event_type=row["event_type"],
                    outcome=row["outcome"],occurred_at=row["occurred_at"],
                    payload_json=row["payload_json"],previous_hash=row["previous_hash"],
                )
            except (TypeError, ValueError, json.JSONDecodeError):
                return {"valid":False,"verified_entries":expected-1,
                        "failed_sequence":row["sequence"],"reason":"entry_invalid"}
            if not _HASH.fullmatch(row["entry_hash"]) or row["entry_hash"] != digest:
                return {"valid":False,"verified_entries":expected-1,
                        "failed_sequence":row["sequence"],"reason":"entry_hash_invalid"}
            previous = row["entry_hash"]
        return {"valid":True,"verified_entries":len(rows),"last_sequence":len(rows),
                "last_hash":previous}

"""Provider availability, task outcomes, and circuit-breaker state.

This store is intentionally separate from worker heartbeats: a live worker does
not prove that its model provider is reachable. It records bounded telemetry
only; callers remain responsible for capability/permission checks and safe
execution semantics.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import math
import re
import sqlite3
from contextlib import contextmanager

from core.sqlite_file_security import prepare_private_sqlite_path

_PROVIDER_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")
_ERROR_CODE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class ProviderHealthStore:
    """Private SQLite provider probes, outcome metrics, and circuit breakers."""

    def __init__(self, database_path: str, *, failure_threshold: int = 5,
                 cooldown_seconds: int = 60, probe_ttl_seconds: int = 90,
                 outcome_window: int = 100):
        if type(failure_threshold) is not int or not 1 <= failure_threshold <= 100:
            raise ValueError("failure_threshold_out_of_range")
        if type(cooldown_seconds) is not int or not 5 <= cooldown_seconds <= 3600:
            raise ValueError("cooldown_seconds_out_of_range")
        if type(probe_ttl_seconds) is not int or not 5 <= probe_ttl_seconds <= 3600:
            raise ValueError("probe_ttl_seconds_out_of_range")
        if type(outcome_window) is not int or not 5 <= outcome_window <= 1000:
            raise ValueError("outcome_window_out_of_range")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.failure_threshold = failure_threshold
        self.cooldown_seconds = cooldown_seconds
        self.probe_ttl_seconds = probe_ttl_seconds
        self.outcome_window = outcome_window
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS provider_health (
                    provider_id TEXT PRIMARY KEY,
                    probe_available INTEGER NOT NULL CHECK(probe_available IN (0,1)),
                    probed_at TEXT NOT NULL,
                    consecutive_failures INTEGER NOT NULL DEFAULT 0,
                    circuit_opened_at TEXT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS provider_task_outcomes (
                    outcome_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    provider_id TEXT NOT NULL,
                    agent_id TEXT NOT NULL,
                    succeeded INTEGER NOT NULL CHECK(succeeded IN (0,1)),
                    latency_ms REAL NOT NULL,
                    error_code TEXT,
                    created_at TEXT NOT NULL
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_provider_outcomes_recent ON provider_task_outcomes(provider_id, outcome_id DESC)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_agent_outcomes_recent ON provider_task_outcomes(agent_id, outcome_id DESC)")

    @contextmanager
    def _connect(self):
        """Yield a configured connection and always release its file handle.

        sqlite3.Connection's context-manager protocol commits or rolls back;
        it does not close the connection. Explicit closure is required for
        deterministic cleanup, especially on Windows where open SQLite handles
        prevent temporary-directory removal and database replacement.
        """
        db = sqlite3.connect(self.database_path, timeout=5.0)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA synchronous=FULL")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _validate_provider(provider_id: str) -> None:
        if not isinstance(provider_id, str) or not _PROVIDER_ID.fullmatch(provider_id):
            raise ValueError("provider_id_invalid")

    @staticmethod
    def _validate_agent(agent_id: str) -> None:
        if not isinstance(agent_id, str) or not _PROVIDER_ID.fullmatch(agent_id):
            raise ValueError("agent_id_invalid")

    def record_probe(self, *, provider_id: str, available: bool) -> None:
        """Persist an explicit provider probe; a successful probe closes the breaker."""
        self._validate_provider(provider_id)
        if type(available) is not bool:
            raise ValueError("probe_availability_invalid")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT consecutive_failures, circuit_opened_at FROM provider_health WHERE provider_id=?",
                (provider_id,),
            ).fetchone()
            failures = row["consecutive_failures"] if row else 0
            opened_at = row["circuit_opened_at"] if row else None
            if available:
                failures, opened_at = 0, None
            else:
                failures = max(failures, self.failure_threshold)
                opened_at = now
            db.execute("""
                INSERT INTO provider_health(provider_id, probe_available, probed_at,
                    consecutive_failures, circuit_opened_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(provider_id) DO UPDATE SET
                    probe_available=excluded.probe_available, probed_at=excluded.probed_at,
                    consecutive_failures=excluded.consecutive_failures,
                    circuit_opened_at=excluded.circuit_opened_at
            """, (provider_id, int(available), now, failures, opened_at))

    def record_outcome(self, *, provider_id: str, agent_id: str,
                       succeeded: bool, latency_ms: float,
                       error_code: str | None = None) -> None:
        """Record one completed attempt; never retries or replays the task."""
        self._validate_provider(provider_id)
        self._validate_agent(agent_id)
        if type(succeeded) is not bool:
            raise ValueError("outcome_state_invalid")
        if isinstance(latency_ms, bool) or not isinstance(latency_ms, (int, float)) or not math.isfinite(latency_ms) or not 0 <= latency_ms <= 3_600_000:
            raise ValueError("latency_ms_out_of_range")
        if error_code is not None and (not isinstance(error_code, str) or not _ERROR_CODE.fullmatch(error_code)):
            raise ValueError("error_code_invalid")
        if succeeded and error_code is not None:
            raise ValueError("successful_outcome_cannot_have_error")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                INSERT INTO provider_task_outcomes(provider_id, agent_id, succeeded,
                    latency_ms, error_code, created_at) VALUES (?, ?, ?, ?, ?, ?)
            """, (provider_id, agent_id, int(succeeded), float(latency_ms), error_code, now))
            current = db.execute(
                "SELECT consecutive_failures, circuit_opened_at, probe_available, probed_at "
                "FROM provider_health WHERE provider_id=?",
                (provider_id,),
            ).fetchone()
            failures = (current["consecutive_failures"] if current else 0)
            opened_at = current["circuit_opened_at"] if current else None
            probe_available = current["probe_available"] if current else 0
            probed_at = current["probed_at"] if current else now
            # Task success may reset a closed circuit's consecutive-failure
            # counter, but it must never substitute for an explicit probe to
            # recover an open circuit.
            if succeeded and opened_at is None:
                failures = 0
            elif not succeeded:
                failures += 1
                if opened_at is not None:
                    try:
                        opened = datetime.fromisoformat(opened_at)
                        if opened.tzinfo is not None and datetime.now(timezone.utc) - opened >= timedelta(seconds=self.cooldown_seconds):
                            opened_at = now
                    except ValueError:
                        opened_at = now
            if failures >= self.failure_threshold:
                opened_at = opened_at or now
                probe_available = 0
            db.execute("""
                INSERT INTO provider_health(provider_id, probe_available, probed_at,
                    consecutive_failures, circuit_opened_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(provider_id) DO UPDATE SET
                    probe_available=excluded.probe_available,
                    consecutive_failures=excluded.consecutive_failures,
                    circuit_opened_at=excluded.circuit_opened_at
            """, (provider_id, probe_available, probed_at, failures, opened_at))
            db.execute("""
                DELETE FROM provider_task_outcomes
                WHERE provider_id=? AND outcome_id NOT IN (
                    SELECT outcome_id FROM provider_task_outcomes
                    WHERE provider_id=? ORDER BY outcome_id DESC LIMIT ?
                )
            """, (provider_id, provider_id, self.outcome_window))

    def _circuit_state(self, row, now: datetime) -> str:
        if row["circuit_opened_at"] is None:
            return "closed"
        try:
            opened = datetime.fromisoformat(row["circuit_opened_at"])
        except (TypeError, ValueError):
            return "open"
        if opened.tzinfo is None:
            return "open"
        return "half_open" if now - opened >= timedelta(seconds=self.cooldown_seconds) else "open"

    def snapshot(self) -> tuple[dict, ...]:
        """Return provider health and bounded rolling outcome statistics."""
        now = datetime.now(timezone.utc)
        with self._connect() as db:
            providers = db.execute("SELECT * FROM provider_health ORDER BY provider_id").fetchall()
            result = []
            for row in providers:
                # Corrupt or timezone-naive timestamps must never make a
                # provider appear healthy. Treat them as stale and fail closed.
                try:
                    probed_at = datetime.fromisoformat(row["probed_at"])
                    age = now - probed_at
                    fresh = (
                        probed_at.tzinfo is not None
                        and row["probe_available"] == 1
                        and timedelta(0) <= age <= timedelta(seconds=self.probe_ttl_seconds)
                    )
                except (TypeError, ValueError, OverflowError):
                    fresh = False
                circuit = self._circuit_state(row, now)
                outcomes = db.execute("""
                    SELECT succeeded, latency_ms FROM provider_task_outcomes
                    WHERE provider_id=? ORDER BY outcome_id DESC LIMIT ?
                """, (row["provider_id"], self.outcome_window)).fetchall()
                count = len(outcomes)
                successes = sum(item["succeeded"] == 1 for item in outcomes)
                latencies = sorted(item["latency_ms"] for item in outcomes)
                median = None if not latencies else (
                    latencies[(count - 1) // 2] if count % 2 else
                    (latencies[count // 2 - 1] + latencies[count // 2]) / 2
                )
                result.append({
                    "provider_id": row["provider_id"],
                    "circuit_state": circuit,
                    "probe_fresh": fresh,
                    "available": fresh and circuit == "closed",
                    "consecutive_failures": row["consecutive_failures"],
                    "outcome_count": count,
                    "success_rate": None if not count else successes / count,
                    "median_latency_ms": median,
                })
        return tuple(result)

    def agent_metrics(self, agent_id: str) -> dict:
        """Return bounded rolling success/latency metrics for one agent."""
        self._validate_agent(agent_id)
        with self._connect() as db:
            rows = db.execute("""
                SELECT succeeded, latency_ms FROM provider_task_outcomes
                WHERE agent_id=? ORDER BY outcome_id DESC LIMIT ?
            """, (agent_id, self.outcome_window)).fetchall()
        count = len(rows)
        successes = sum(row["succeeded"] == 1 for row in rows)
        latencies = sorted(row["latency_ms"] for row in rows)
        median = None if not latencies else (
            latencies[(count - 1) // 2] if count % 2 else
            (latencies[count // 2 - 1] + latencies[count // 2]) / 2
        )
        return {
            "agent_id": agent_id,
            "outcome_count": count,
            "success_rate": None if not count else successes / count,
            "median_latency_ms": median,
        }

    def provider_available(self, provider_id: str) -> bool:
        """Fail closed unless a fresh positive probe and closed breaker are present."""
        self._validate_provider(provider_id)
        return next((item["available"] for item in self.snapshot()
                     if item["provider_id"] == provider_id), False)

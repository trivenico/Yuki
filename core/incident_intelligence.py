"""Bounded, privacy-conscious memory for recurring operational incidents.

Only registered health-check names and normalized statuses are stored. Check
details, exception messages, credentials, and user content are never persisted.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
import sqlite3
from threading import RLock

from core.resilience import HealthReport


class IncidentIntelligenceStore:
    """Aggregate recurring check failures without retaining sensitive diagnostics."""

    MAX_INCIDENTS = 10000
    _FAILURE_STATUSES = frozenset({"unhealthy", "error"})

    def __init__(self, path: str | Path, *, max_incidents: int = 2000) -> None:
        if isinstance(max_incidents, bool) or not isinstance(max_incidents, int) or not 100 <= max_incidents <= self.MAX_INCIDENTS:
            raise ValueError("max_incidents must be between 100 and 10000.")
        self.path = Path(path)
        self.max_incidents = max_incidents
        self._lock = RLock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS incident_memory ("
                    "fingerprint TEXT PRIMARY KEY, check_name TEXT NOT NULL, "
                    "first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, "
                    "occurrence_count INTEGER NOT NULL, resolution_count INTEGER NOT NULL DEFAULT 0, "
                    "last_status TEXT NOT NULL, active INTEGER NOT NULL)"
                )
                db.execute("CREATE INDEX IF NOT EXISTS incident_memory_last_seen_idx ON incident_memory(last_seen)")

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=2.0)
        db.execute("PRAGMA busy_timeout = 2000")
        return db

    @staticmethod
    def _fingerprint(check_name: str, status: str) -> str:
        return sha256(f"yuki-incident-v1\0{check_name}\0{status}".encode("utf-8")).hexdigest()

    def observe(self, report: HealthReport) -> dict[str, int]:
        if not isinstance(report, HealthReport):
            raise TypeError("report must be a HealthReport.")
        now = datetime.now(timezone.utc).isoformat()
        observed = resolved = 0
        with self._lock, closing(self._connect()) as db:
            with db:
                for check in report.checks:
                    if check.status in self._FAILURE_STATUSES:
                        fingerprint = self._fingerprint(check.name, check.status)
                        row = db.execute(
                            "SELECT active FROM incident_memory WHERE fingerprint = ?",
                            (fingerprint,),
                        ).fetchone()
                        db.execute(
                            "INSERT INTO incident_memory "
                            "(fingerprint, check_name, first_seen, last_seen, occurrence_count, "
                            "resolution_count, last_status, active) VALUES (?, ?, ?, ?, 1, 0, ?, 1) "
                            "ON CONFLICT(fingerprint) DO UPDATE SET "
                            "last_seen=excluded.last_seen, occurrence_count=occurrence_count+1, "
                            "last_status=excluded.last_status, active=1",
                            (fingerprint, check.name, now, now, check.status),
                        )
                        observed += 1
                    elif check.status == "healthy":
                        rows = db.execute(
                            "SELECT fingerprint FROM incident_memory WHERE check_name = ? AND active = 1",
                            (check.name,),
                        ).fetchall()
                        if rows:
                            db.executemany(
                                "UPDATE incident_memory SET active=0, resolution_count=resolution_count+1, "
                                "last_seen=?, last_status='healthy' WHERE fingerprint=?",
                                [(now, row[0]) for row in rows],
                            )
                            resolved += len(rows)
                db.execute(
                    "DELETE FROM incident_memory WHERE fingerprint NOT IN "
                    "(SELECT fingerprint FROM incident_memory ORDER BY last_seen DESC LIMIT ?)",
                    (self.max_incidents,),
                )
        return {"failures_observed": observed, "incidents_resolved": resolved}

    def recent(self, limit: int = 50) -> list[dict[str, object]]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
            raise ValueError("limit must be between 1 and 200.")
        with self._lock, closing(self._connect()) as db:
            rows = db.execute(
                "SELECT fingerprint, check_name, first_seen, last_seen, occurrence_count, "
                "resolution_count, last_status, active FROM incident_memory "
                "ORDER BY last_seen DESC LIMIT ?", (limit,),
            ).fetchall()
        return [
            {"fingerprint": row[0], "check_name": row[1], "first_seen": row[2],
             "last_seen": row[3], "occurrence_count": row[4], "resolution_count": row[5],
             "last_status": row[6], "active": bool(row[7])}
            for row in rows
        ]

    def summary(self) -> dict[str, int]:
        with self._lock, closing(self._connect()) as db:
            total, active, occurrences, resolutions = db.execute(
                "SELECT COUNT(*), COALESCE(SUM(active), 0), "
                "COALESCE(SUM(occurrence_count), 0), COALESCE(SUM(resolution_count), 0) "
                "FROM incident_memory"
            ).fetchone()
        return {"incident_fingerprints": total, "active_incidents": active,
                "observations": occurrences, "resolutions": resolutions}

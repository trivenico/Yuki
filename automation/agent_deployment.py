"""Desired-state reconciliation for explicitly activated specialist agents.

This controller never launches processes, activates manifests, or replays tasks.
It compares operator-declared desired state with activation pins and worker
heartbeats, returning bounded actions for a host process manager/operator.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import re
import sqlite3

from automation.agent_activation import AgentActivationConflict, AgentActivationRegistry
from automation.agent_health import AgentHealthStore
from core.sqlite_file_security import prepare_private_sqlite_path

_AGENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
_VERSION = re.compile(r"^(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})\.(0|[1-9][0-9]{0,4})$")
_DIGEST = re.compile(r"^[a-f0-9]{64}$")
_MAX_GENERATION = (2**63) - 1


class AgentDeploymentConflict(ValueError):
    """Desired-state generation changed or deployment request is invalid."""


class AgentDeploymentSupervisor:
    """Persist desired agent state and report drift without hidden side effects."""

    def __init__(
        self, database_path: str, activation_registry: AgentActivationRegistry,
        health_store: AgentHealthStore, *, stale_after_seconds: int = 90,
    ):
        if not isinstance(activation_registry, AgentActivationRegistry):
            raise TypeError("activation_registry_invalid")
        if not isinstance(health_store, AgentHealthStore):
            raise TypeError("health_store_invalid")
        if type(stale_after_seconds) is not int or not 5 <= stale_after_seconds <= 3600:
            raise ValueError("stale_after_seconds_out_of_range")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.activation_registry = activation_registry
        self.health_store = health_store
        self.stale_after_seconds = stale_after_seconds
        with self._db() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_deployment_desired (
                    agent_id TEXT PRIMARY KEY,
                    desired_state TEXT NOT NULL CHECK(desired_state IN ('active','stopped')),
                    version TEXT,
                    digest TEXT,
                    generation INTEGER NOT NULL,
                    updated_by TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    CHECK((desired_state='active' AND version IS NOT NULL AND digest IS NOT NULL)
                       OR (desired_state='stopped' AND version IS NULL AND digest IS NULL))
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_deployment_audit (
                    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    agent_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    action TEXT NOT NULL CHECK(action IN ('desired_active','desired_stopped')),
                    generation INTEGER NOT NULL,
                    version TEXT,
                    digest TEXT,
                    occurred_at TEXT NOT NULL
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
    def _identity(value, field):
        if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
            raise ValueError(field + "_invalid")
        return value.strip()

    def set_desired(
        self, *, actor_id: str, agent_id: str, desired_state: str,
        expected_generation: int | None, version: str | None = None,
        digest: str | None = None, now: datetime | None = None,
    ) -> dict:
        actor_id = self._identity(actor_id, "actor_id")
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise ValueError("agent_id_invalid")
        if not isinstance(desired_state, str) or desired_state not in {"active", "stopped"}:
            raise ValueError("desired_state_invalid")
        if (type(expected_generation) is not int or expected_generation < 0
                or expected_generation >= _MAX_GENERATION):
            raise ValueError("expected_generation_invalid")
        if desired_state == "active":
            if not isinstance(version, str) or not _VERSION.fullmatch(version):
                raise ValueError("version_invalid")
            if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
                raise ValueError("digest_invalid")
            self.activation_registry.validate_candidate(
                agent_id=agent_id, version=version, digest=digest,
            )
        elif version is not None or digest is not None:
            raise ValueError("stopped_state_cannot_pin_version")
        current_time = datetime.now(timezone.utc) if now is None else now
        if (not isinstance(current_time, datetime) or current_time.tzinfo is None
                or current_time.utcoffset() is None):
            raise ValueError("now_must_be_timezone_aware")
        timestamp = current_time.astimezone(timezone.utc).isoformat()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute(
                "SELECT generation FROM agent_deployment_desired WHERE agent_id=?", (agent_id,)
            ).fetchone()
            generation = current["generation"] if current else 0
            if expected_generation != generation:
                raise AgentDeploymentConflict("desired_generation_changed")
            generation += 1
            db.execute("""
                INSERT INTO agent_deployment_desired
                (agent_id, desired_state, version, digest, generation, updated_by, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(agent_id) DO UPDATE SET
                    desired_state=excluded.desired_state, version=excluded.version,
                    digest=excluded.digest, generation=excluded.generation,
                    updated_by=excluded.updated_by, updated_at=excluded.updated_at
            """, (agent_id, desired_state, version, digest, generation, actor_id, timestamp))
            db.execute("""
                INSERT INTO agent_deployment_audit
                (agent_id, actor_id, action, generation, version, digest, occurred_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (agent_id, actor_id, "desired_" + desired_state, generation, version, digest, timestamp))
        return {
            "agent_id": agent_id, "desired_state": desired_state,
            "version": version, "digest": digest, "generation": generation,
            "updated_by": actor_id, "updated_at": timestamp,
        }

    def reconcile(self, *, agent_id: str) -> dict:
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise ValueError("agent_id_invalid")
        with self._db() as db:
            desired = db.execute(
                "SELECT * FROM agent_deployment_desired WHERE agent_id=?", (agent_id,)
            ).fetchone()
        if desired is None:
            return {"agent_id": agent_id, "status": "unmanaged", "actions": []}
        if desired["desired_state"] == "active":
            try:
                self.activation_registry.validate_candidate(
                    agent_id=agent_id, version=desired["version"], digest=desired["digest"],
                )
            except AgentActivationConflict:
                return {
                    "agent_id": agent_id, "desired_state": desired["desired_state"],
                    "desired_version": desired["version"], "desired_digest": desired["digest"],
                    "generation": desired["generation"], "actual_version": None,
                    "status": "activation_invalid",
                    "actions": ["operator_review_catalog_and_activation"],
                }
        actual = self.activation_registry.get_active(agent_id=agent_id)
        if desired["desired_state"] == "stopped":
            status = "deactivation_required" if actual is not None else "stopped"
            actions = ["operator_deactivate"] if actual is not None else []
        elif actual is None or actual["version"] != desired["version"] or actual["digest"] != desired["digest"]:
            status, actions = "activation_drift", ["operator_activate_desired_version"]
        elif self.activation_registry.resolve(agent_id=agent_id) is None:
            status, actions = "activation_invalid", ["operator_review_catalog_and_activation"]
        else:
            health = next((row for row in self.health_store.snapshot(
                stale_after_seconds=self.stale_after_seconds
            ) if row["agent_id"] == agent_id), None)
            if health is None or health["status"] == "stale":
                status, actions = "active_without_heartbeat", ["await_worker_heartbeat"]
            elif health["status"] == "degraded":
                status, actions = "active_with_degraded_heartbeat", ["inspect_worker_health"]
            else:
                status, actions = "active_with_heartbeat", ["verify_worker_activation_enforcement"]
        return {
            "agent_id": agent_id, "desired_state": desired["desired_state"],
            "desired_version": desired["version"], "desired_digest": desired["digest"],
            "generation": desired["generation"], "actual_version": actual["version"] if actual else None,
            "status": status, "actions": actions,
        }

    def reconcile_all(self, *, limit: int = 100) -> tuple[dict, ...]:
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit_out_of_range")
        with self._db() as db:
            rows = db.execute(
                "SELECT agent_id FROM agent_deployment_desired ORDER BY agent_id LIMIT ?", (limit,)
            ).fetchall()
        return tuple(self.reconcile(agent_id=row["agent_id"]) for row in rows)

    def audit(self, *, agent_id: str, limit: int = 100) -> tuple[dict, ...]:
        if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
            raise ValueError("agent_id_invalid")
        if type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError("limit_out_of_range")
        with self._db() as db:
            rows = db.execute("""
                SELECT agent_id, actor_id, action, generation, version, digest, occurred_at
                FROM agent_deployment_audit WHERE agent_id=? ORDER BY audit_id ASC LIMIT ?
            """, (agent_id, limit)).fetchall()
        return tuple(dict(row) for row in rows)

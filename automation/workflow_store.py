"""Durable state store for bounded workflow runs.

This module persists workflow definitions and lifecycle metadata only. It does
not schedule work, execute handlers, or automatically replay interrupted runs.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from pathlib import Path

from core.sqlite_file_security import prepare_private_sqlite_path
import secrets
import sqlite3
import time
from typing import Any


class WorkflowStoreError(RuntimeError):
    """Base error for workflow persistence operations."""


class WorkflowConflict(WorkflowStoreError):
    """Raised for idempotency-key payload mismatch or stale versions."""


class WorkflowTransitionError(WorkflowStoreError):
    """Raised when a workflow lifecycle transition is invalid."""


_STATES = frozenset({
    "queued", "running", "waiting_approval", "succeeded", "failed",
    "cancelled", "interrupted", "blocked",
})
_TERMINAL = frozenset({"succeeded", "cancelled", "interrupted", "blocked"})
_TRANSITIONS = {
    "queued": frozenset({"running", "cancelled"}),
    "running": frozenset({"waiting_approval", "succeeded", "failed", "cancelled", "interrupted"}),
    "waiting_approval": frozenset({"queued", "cancelled"}),
    "failed": frozenset({"queued", "cancelled"}),
    "succeeded": frozenset(),
    "cancelled": frozenset(),
    "interrupted": frozenset(),
    "blocked": frozenset(),
}
_MAX_DEFINITION_BYTES = 32 * 1024
_MAX_RESULT_BYTES = 16 * 1024
_MAX_KEY_CHARS = 200
_MAX_NAME_CHARS = 100
_MAX_STEPS = 20


_WORKER_SESSION_STALE_AFTER_SECONDS = 60


def _worker_session_is_fresh(
    db: sqlite3.Connection, worker_id: str, session_hash: str, now: str,
) -> bool:
    cutoff = (
        datetime.fromisoformat(now) - timedelta(seconds=_WORKER_SESSION_STALE_AFTER_SECONDS)
    ).isoformat()
    return db.execute(
        "SELECT 1 FROM automation_workers "
        "WHERE worker_id=? AND session_hash=? AND status='active' AND last_seen_at>=?",
        (worker_id, session_hash, cutoff),
    ).fetchone() is not None


def _parent_worker_session_is_fresh(
    db: sqlite3.Connection, parent_id: str, parent_hash: str, now: str,
) -> bool:
    cutoff = (
        datetime.fromisoformat(now) - timedelta(seconds=_WORKER_SESSION_STALE_AFTER_SECONDS)
    ).isoformat()
    return db.execute(
        "SELECT 1 FROM automation_workers "
        "WHERE worker_id=? AND session_hash=? AND status='active' AND last_seen_at>=?",
        (parent_id, parent_hash, cutoff),
    ).fetchone() is not None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _bounded_json(value: Any, limit: int, field: str) -> str:
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be JSON-serializable.") from exc
    try:
        encoded_bytes = encoded.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{field} must contain valid UTF-8 text.") from exc
    if len(encoded_bytes) > limit:
        raise ValueError(f"{field} exceeds the {limit}-byte limit.")
    return encoded


def _validated_run_identifier(value: str, field: str = "run_id") -> str:
    if type(value) is not str or not value.strip() or len(value) > 200 or chr(0) in value:
        raise ValueError(f"{field} must be non-empty bounded text.")
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise ValueError(f"{field} must contain valid UTF-8 text.") from exc
    return value


def _validated_owner_id(value: str | None, *, allow_none: bool = True) -> str | None:
    if value is None and allow_none:
        return None
    if type(value) is not str or not value.strip() or len(value) > 200 or chr(0) in value:
        raise ValueError("owner_id must be non-empty bounded text.")
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise ValueError("owner_id must contain valid UTF-8 text.") from exc
    return value.strip()


@dataclass(frozen=True)
class WorkflowRun:
    run_id: str
    idempotency_key: str
    workflow_name: str
    definition: list[dict[str, Any]]
    state: str
    result: dict[str, Any] | list[Any] | None
    error_code: str | None
    created_at: str
    updated_at: str
    version: int
    attempts: int
    lease_owner: str | None
    lease_expires_at: str | None
    approved_by: str | None
    approved_at: str | None
    approved_session_hash: str | None
    agent_execution_spec_id: str | None = None
    agent_execution_spec_digest: str | None = None
    owner_id: str | None = None


class WorkflowRunStore:
    """SQLite lifecycle journal with idempotent creation and compare-and-swap updates."""

    def __init__(self, database_path: str, *, require_active_approval_sessions: bool = False):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path.")
        if type(require_active_approval_sessions) is not bool:
            raise ValueError("require_active_approval_sessions must be a boolean.")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.require_active_approval_sessions = require_active_approval_sessions
        with self._connect() as db:
            # Switching a database into WAL mode is itself a schema-level
            # operation. SQLite may return SQLITE_BUSY immediately when
            # multiple processes attempt this pragma during cold startup, even
            # when the connection has a busy timeout. Retry only that lock
            # condition; never hide unrelated database errors.
            for attempt in range(20):
                try:
                    db.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError as exc:
                    if "locked" not in str(exc).lower() or attempt == 19:
                        raise
                    time.sleep(min(0.05 * (attempt + 1), 0.5))
            db.execute("PRAGMA synchronous=FULL")
            # Serialize schema creation and additive migrations across processes.
            # Without this reservation, concurrent starters can both observe a
            # missing column and race to ALTER TABLE, causing one startup to fail.
            db.execute("BEGIN IMMEDIATE")
            # The workflow and worker registry share one SQLite database so
            # session checks can participate in the same BEGIN IMMEDIATE transaction.
            db.execute("""
                CREATE TABLE IF NOT EXISTS automation_workers (
                    worker_id TEXT PRIMARY KEY,
                    session_hash TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('active', 'stopping', 'stopped')),
                    started_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    metadata_json TEXT NOT NULL
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_automation_workers_status_seen "
                "ON automation_workers(status, last_seen_at)"
            )
            db.execute("""
                CREATE TABLE IF NOT EXISTS workflow_runs (
                    run_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    request_digest TEXT NOT NULL,
                    workflow_name TEXT NOT NULL,
                    definition_json TEXT NOT NULL,
                    state TEXT NOT NULL,
                    result_json TEXT,
                    error_code TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    lease_owner TEXT,
                    lease_expires_at TEXT,
                    lease_session_hash TEXT,
                    approved_by TEXT,
                    approved_at TEXT,
                    approval_digest TEXT,
                    approved_session_hash TEXT,
                    agent_execution_spec_id TEXT,
                    agent_execution_spec_digest TEXT,
                    owner_id TEXT
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(workflow_runs)")}
            for column in (
                "approved_by", "approved_at", "approval_digest", "approved_session_hash",
                "agent_execution_spec_id", "agent_execution_spec_digest", "owner_id", "lease_session_hash",
            ):
                if column not in columns:
                    db.execute("ALTER TABLE workflow_runs ADD COLUMN " + column + " TEXT")
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflow_runs_state_updated "
                "ON workflow_runs(state, updated_at)"
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflow_runs_lease "
                "ON workflow_runs(state, lease_expires_at)"
            )
            db.execute("""
                CREATE TABLE IF NOT EXISTS agent_execution_specs (
                    spec_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL,
                    spec_json TEXT NOT NULL,
                    spec_digest TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    owner_id TEXT
                )
            """)
            spec_columns = {
                row["name"] for row in db.execute("PRAGMA table_info(agent_execution_specs)")
            }
            if "owner_id" not in spec_columns:
                # Existing specs remain unowned; never infer an account from their tasks.
                db.execute("ALTER TABLE agent_execution_specs ADD COLUMN owner_id TEXT")
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_agent_execution_specs_owner "
                "ON agent_execution_specs(owner_id, spec_id)"
            )
            db.execute("""
                CREATE TABLE IF NOT EXISTS execution_provisioning_reservations (
                    reservation_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL UNIQUE,
                    task_version INTEGER NOT NULL,
                    worker_id TEXT NOT NULL,
                    worker_session_hash TEXT NOT NULL,
                    parent_worker_id TEXT,
                    parent_session_hash TEXT,
                    owner_id TEXT NOT NULL,
                    request_digest TEXT NOT NULL,
                    approval_session_hash TEXT,
                    execution_spec_id TEXT NOT NULL,
                    execution_spec_digest TEXT NOT NULL,
                    image_digest TEXT NOT NULL,
                    argv_json TEXT NOT NULL,
                    argv_digest TEXT NOT NULL,
                    container_name TEXT NOT NULL UNIQUE,
                    state TEXT NOT NULL CHECK(state IN ('provisioning', 'reconciliation_required', 'converted', 'terminal')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    failure_code TEXT,
                    FOREIGN KEY(task_id) REFERENCES workflow_runs(run_id) ON DELETE RESTRICT
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_execution_provisioning_state "
                "ON execution_provisioning_reservations(state, updated_at)"
            )
            db.execute("""
                CREATE TABLE IF NOT EXISTS execution_release_intents (
                    intent_id TEXT PRIMARY KEY,
                    task_id TEXT NOT NULL UNIQUE,
                    task_version INTEGER NOT NULL,
                    worker_id TEXT NOT NULL,
                    worker_session_hash TEXT NOT NULL,
                    parent_worker_id TEXT,
                    parent_session_hash TEXT,
                    owner_id TEXT NOT NULL,
                    request_digest TEXT NOT NULL,
                    approval_session_hash TEXT,
                    execution_spec_id TEXT NOT NULL,
                    execution_spec_digest TEXT NOT NULL,
                    image_digest TEXT NOT NULL,
                    argv_json TEXT NOT NULL,
                    argv_digest TEXT NOT NULL,
                    container_id TEXT NOT NULL,
                    gate_pid INTEGER NOT NULL CHECK(gate_pid > 0),
                    state TEXT NOT NULL CHECK(state IN ('authorized', 'delivering', 'released', 'running', 'terminal', 'reconciliation_required')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    failure_code TEXT,
                    FOREIGN KEY(task_id) REFERENCES workflow_runs(run_id) ON DELETE RESTRICT
                )
            """)
            release_columns = {row["name"] for row in db.execute("PRAGMA table_info(execution_release_intents)")}
            if "provisioning_reservation_id" not in release_columns:
                db.execute("ALTER TABLE execution_release_intents ADD COLUMN provisioning_reservation_id TEXT")
            db.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_release_intent_provisioning_reservation "
                "ON execution_release_intents(provisioning_reservation_id) WHERE provisioning_reservation_id IS NOT NULL"
            )
            db.execute("""
                CREATE TABLE IF NOT EXISTS execution_release_intent_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    intent_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    from_state TEXT NOT NULL,
                    to_state TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(intent_id, sequence),
                    FOREIGN KEY(intent_id) REFERENCES execution_release_intents(intent_id) ON DELETE RESTRICT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS task_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(task_id, sequence),
                    FOREIGN KEY(task_id) REFERENCES workflow_runs(run_id) ON DELETE CASCADE
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_task_events_task_sequence "
                "ON task_events(task_id, sequence)"
            )
            db.execute("""
                CREATE TABLE IF NOT EXISTS workflow_run_dependencies (
                    task_id TEXT NOT NULL,
                    depends_on_task_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(task_id, depends_on_task_id),
                    FOREIGN KEY(task_id) REFERENCES workflow_runs(run_id) ON DELETE CASCADE,
                    FOREIGN KEY(depends_on_task_id) REFERENCES workflow_runs(run_id) ON DELETE RESTRICT,
                    CHECK(task_id != depends_on_task_id)
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflow_dependencies_prerequisite "
                "ON workflow_run_dependencies(depends_on_task_id, task_id)"
            )
            db.execute("""
                CREATE TABLE IF NOT EXISTS workflow_run_retries (
                    parent_task_id TEXT NOT NULL,
                    retry_task_id TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(parent_task_id, retry_task_id),
                    FOREIGN KEY(parent_task_id) REFERENCES workflow_runs(run_id) ON DELETE RESTRICT,
                    FOREIGN KEY(retry_task_id) REFERENCES workflow_runs(run_id) ON DELETE CASCADE,
                    CHECK(parent_task_id != retry_task_id)
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflow_retries_parent "
                "ON workflow_run_retries(parent_task_id, retry_task_id)"
            )

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def register_agent_execution_spec(
        self, spec: Any, *, owner_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist an immutable, owner-bound execution spec."""
        from automation.agent_execution_spec import AgentExecutionSpec
        if not isinstance(spec, AgentExecutionSpec):
            raise TypeError("spec must be an AgentExecutionSpec.")
        owner = _validated_owner_id(owner_id)
        value = spec.to_dict()
        encoded = _bounded_json(value, 16 * 1024, "agent execution spec")
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT spec_json, spec_digest, owner_id FROM agent_execution_specs WHERE spec_id=?",
                (spec.spec_id,),
            ).fetchone()
            if existing:
                if existing["spec_digest"] != digest or existing["owner_id"] != owner:
                    raise WorkflowConflict(
                        "execution spec ID is immutable and cannot be shared across owners."
                    )
                return json.loads(existing["spec_json"])
            db.execute(
                "INSERT INTO agent_execution_specs "
                "(spec_id, version, spec_json, spec_digest, created_at, updated_at, owner_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (spec.spec_id, spec.version, encoded, digest, now, now, owner),
            )
            return value

    def register_agent_execution_specs(
        self, specs: tuple[Any, ...], *, owner_id: str | None = None,
    ) -> tuple[dict[str, Any], ...]:
        """Atomically register an owner-bound dependency graph of immutable specs."""
        from automation.agent_execution_spec import AgentExecutionSpec, validate_execution_graph
        order = validate_execution_graph(specs)
        owner = _validated_owner_id(owner_id)
        by_id = {spec.spec_id: spec for spec in specs}
        encoded_by_id = {}
        for spec_id in order:
            spec = by_id[spec_id]
            encoded = _bounded_json(spec.to_dict(), 16 * 1024, "agent execution spec")
            encoded_by_id[spec_id] = (
                encoded, hashlib.sha256(encoded.encode("utf-8")).hexdigest(), spec.version,
            )
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for spec_id in order:
                encoded, digest, version = encoded_by_id[spec_id]
                existing = db.execute(
                    "SELECT spec_digest, owner_id FROM agent_execution_specs WHERE spec_id=?",
                    (spec_id,),
                ).fetchone()
                if existing is not None and (
                    existing["spec_digest"] != digest or existing["owner_id"] != owner
                ):
                    raise WorkflowConflict(
                        "execution spec ID is immutable and cannot be shared across owners."
                    )
            for spec_id in order:
                encoded, digest, version = encoded_by_id[spec_id]
                existing = db.execute(
                    "SELECT spec_digest FROM agent_execution_specs WHERE spec_id=?",
                    (spec_id,),
                ).fetchone()
                if existing is None:
                    db.execute(
                        "INSERT INTO agent_execution_specs "
                        "(spec_id, version, spec_json, spec_digest, created_at, updated_at, owner_id) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (spec_id, version, encoded, digest, now, now, owner),
                    )
            return tuple(by_id[spec_id].to_dict() for spec_id in order)

    def get_agent_execution_spec_record(
        self, spec_id: str, *, owner_id: str | None = None,
    ) -> tuple[dict[str, Any], str] | None:
        """Return an integrity-checked spec only to its exact owner."""
        if not isinstance(spec_id, str) or not spec_id.strip() or len(spec_id) > 80:
            raise ValueError("spec_id must be non-empty bounded text.")
        with self._connect() as db:
            row = db.execute(
                "SELECT spec_json, spec_digest FROM agent_execution_specs "
                "WHERE spec_id=? AND owner_id IS ?",
                (spec_id, owner_id),
            ).fetchone()
            if row is None:
                return None
            actual_digest = hashlib.sha256(row["spec_json"].encode("utf-8")).hexdigest()
            if actual_digest != row["spec_digest"]:
                raise WorkflowConflict("persisted agent specification failed its integrity check.")
            return json.loads(row["spec_json"]), row["spec_digest"]

    def get_agent_execution_spec(
        self, spec_id: str, *, owner_id: str | None = None,
    ) -> dict[str, Any] | None:
        record = self.get_agent_execution_spec_record(spec_id, owner_id=owner_id)
        return record[0] if record is not None else None

    def list_agent_execution_specs(
        self, *, owner_id: str | None = None, limit: int = 100,
    ) -> list[dict[str, Any]]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        with self._connect() as db:
            rows = db.execute(
                "SELECT spec_id, spec_json, spec_digest FROM agent_execution_specs "
                "WHERE owner_id IS ? ORDER BY spec_id LIMIT ?",
                (owner_id, limit),
            ).fetchall()
            values = []
            for row in rows:
                actual_digest = hashlib.sha256(row["spec_json"].encode("utf-8")).hexdigest()
                if actual_digest != row["spec_digest"]:
                    raise WorkflowConflict(
                        f"persisted agent specification {row['spec_id']} failed its integrity check."
                    )
                values.append(json.loads(row["spec_json"]))
            return values

    @staticmethod
    def _validate_name(name: str) -> str:
        if not isinstance(name, str) or not name.strip() or len(name) > _MAX_NAME_CHARS or "\x00" in name:
            raise ValueError("workflow_name must be non-empty text of at most 100 characters.")
        return name.strip()

    @staticmethod
    def _validate_definition(definition: Any) -> list[dict[str, Any]]:
        if not isinstance(definition, (list, tuple)) or not 1 <= len(definition) <= _MAX_STEPS:
            raise ValueError("definition must contain 1-20 steps.")
        from automation.workflow_engine import WorkflowEngine
        validated = [WorkflowEngine._validate_step(i, step) for i, step in enumerate(definition)]
        names = [step[0] for step in validated]
        if len(set(names)) != len(names):
            raise ValueError("workflow step names must be unique.")
        canonical = [
            {"name": name, "action": action, "argument": argument, "requires_approval": approval}
            for name, action, argument, approval in validated
        ]
        _bounded_json(canonical, _MAX_DEFINITION_BYTES, "definition")
        return canonical

    @staticmethod
    def _row(row: sqlite3.Row) -> WorkflowRun:
        return WorkflowRun(
            run_id=row["run_id"],
            idempotency_key=row["idempotency_key"],
            workflow_name=row["workflow_name"],
            definition=json.loads(row["definition_json"]),
            state=row["state"],
            result=json.loads(row["result_json"]) if row["result_json"] is not None else None,
            error_code=row["error_code"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            version=row["version"],
            attempts=row["attempts"],
            lease_owner=row["lease_owner"],
            lease_expires_at=row["lease_expires_at"],
            approved_by=row["approved_by"],
            approved_at=row["approved_at"],
            approved_session_hash=row["approved_session_hash"],
            agent_execution_spec_id=row["agent_execution_spec_id"],
            agent_execution_spec_digest=row["agent_execution_spec_digest"],
            owner_id=row["owner_id"],
        )

    def create(
        self, *, idempotency_key: str, workflow_name: str,
        definition: list[dict[str, Any]],
        agent_execution_spec_id: str | None = None,
        initial_event: dict[str, Any] | None = None,
        dependencies: tuple[str, ...] = (),
        retry_of_task_id: str | None = None,
        owner_id: str | None = None,
    ) -> WorkflowRun:
        if (
            not isinstance(idempotency_key, str)
            or not idempotency_key.strip()
            or len(idempotency_key) > _MAX_KEY_CHARS
            or "\x00" in idempotency_key
        ):
            raise ValueError("idempotency_key must be non-empty text of at most 200 characters.")
        key = idempotency_key.strip()
        name = self._validate_name(workflow_name)
        canonical = self._validate_definition(definition)
        definition_json = _bounded_json(canonical, _MAX_DEFINITION_BYTES, "definition")
        if agent_execution_spec_id is not None and (
            not isinstance(agent_execution_spec_id, str)
            or not agent_execution_spec_id.strip()
            or len(agent_execution_spec_id) > 80
            or "\x00" in agent_execution_spec_id
        ):
            raise ValueError("agent_execution_spec_id must be bounded non-empty text.")
        spec_id = agent_execution_spec_id.strip() if agent_execution_spec_id is not None else None
        owner = _validated_owner_id(owner_id)
        if not isinstance(dependencies, tuple) or len(dependencies) > 32:
            raise ValueError("dependencies must be a tuple containing at most 32 task IDs.")
        if any(
            not isinstance(item, str) or not item.strip() or len(item) > 200 or "\x00" in item
            for item in dependencies
        ):
            raise ValueError("dependency task IDs must be non-empty bounded text.")
        dependency_ids = tuple(item.strip() for item in dependencies)
        if len(set(dependency_ids)) != len(dependency_ids):
            raise ValueError("dependency task IDs must be unique.")
        retry_parent = retry_of_task_id.strip() if isinstance(retry_of_task_id, str) else retry_of_task_id
        if retry_parent is not None and (
            not isinstance(retry_parent, str) or not retry_parent
            or len(retry_parent) > 200 or "\x00" in retry_parent
        ):
            raise ValueError("retry_of_task_id must be non-empty bounded text.")
        if initial_event is not None and (
            not isinstance(initial_event, dict)
            or set(initial_event) != {"kind", "actor_id", "payload"}
        ):
            raise ValueError("initial_event must contain exactly kind, actor_id, and payload.")
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            spec_digest = None
            if spec_id is not None:
                spec_row = db.execute(
                    "SELECT spec_json, spec_digest FROM agent_execution_specs WHERE spec_id=?",
                    (spec_id,),
                ).fetchone()
                if spec_row is None:
                    raise KeyError("agent execution specification not found.")
                spec_owner = db.execute(
                    "SELECT owner_id FROM agent_execution_specs WHERE spec_id=?",
                    (spec_id,),
                ).fetchone()["owner_id"]
                if spec_owner != owner:
                    raise WorkflowConflict("agent execution specification must belong to the task owner.")
                actual_spec_digest = hashlib.sha256(
                    spec_row["spec_json"].encode("utf-8")
                ).hexdigest()
                if actual_spec_digest != spec_row["spec_digest"]:
                    raise WorkflowConflict(
                        "persisted agent specification failed its integrity check."
                    )
                try:
                    spec_value = json.loads(spec_row["spec_json"])
                except (TypeError, ValueError) as exc:
                    raise WorkflowConflict(
                        "persisted agent specification is not valid JSON."
                    ) from exc
                if spec_value.get("role") != name:
                    raise WorkflowTransitionError("task role does not match the registered agent specification.")
                if "text" not in spec_value.get("output_types", []):
                    raise WorkflowTransitionError("registered agent specification does not permit text output.")
                spec_digest = spec_row["spec_digest"]
            for dependency_id in dependency_ids:
                dependency_row = db.execute(
                    "SELECT owner_id FROM workflow_runs WHERE run_id=?", (dependency_id,)
                ).fetchone()
                if dependency_row is None:
                    raise KeyError("dependency task not found.")
                # Dependency edges are account-local even for legacy ownerless
                # records. Never let a NULL-owner task bridge into an account's graph.
                if dependency_row["owner_id"] != owner:
                    raise WorkflowConflict("task dependencies must belong to the same owner.")
            if retry_parent is not None:
                retry_source = db.execute(
                    "SELECT state, workflow_name, definition_json, owner_id, "
                    "agent_execution_spec_id, agent_execution_spec_digest "
                    "FROM workflow_runs WHERE run_id=?",
                    (retry_parent,),
                ).fetchone()
                if retry_source is None:
                    raise KeyError("retry source task not found.")
                if retry_source["state"] not in {"failed", "interrupted"}:
                    raise WorkflowTransitionError(
                        "only failed or interrupted tasks can have retry lineage."
                    )
                if retry_source["owner_id"] != owner:
                    raise WorkflowConflict("retry task must preserve its source owner.")
                if (
                    retry_source["workflow_name"] != name
                    or retry_source["definition_json"] != definition_json
                ):
                    raise WorkflowConflict(
                        "retry task must preserve its source workflow definition."
                    )
                if (
                    retry_source["agent_execution_spec_id"] != spec_id
                    or retry_source["agent_execution_spec_digest"] != spec_digest
                ):
                    raise WorkflowConflict(
                        "retry task must preserve its source agent execution specification."
                    )
                source_dependencies = tuple(
                    row["depends_on_task_id"] for row in db.execute(
                        "SELECT depends_on_task_id FROM workflow_run_dependencies "
                        "WHERE task_id=? ORDER BY depends_on_task_id",
                        (retry_parent,),
                    ).fetchall()
                )
                if tuple(sorted(dependency_ids)) != source_dependencies:
                    raise WorkflowConflict(
                        "retry task must preserve its source dependency graph."
                    )
            digest_input = (
                name + "\n" + definition_json
                + (("\n" + spec_id) if spec_id else "")
                + (
                    "\n" + json.dumps(dependency_ids, separators=(",", ":"))
                    if dependency_ids else ""
                )
                + (("\nretry:" + retry_parent) if retry_parent else "")
            )
            if owner is not None:
                digest_input += "\nowner:" + owner
            digest = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()
            existing = db.execute(
                "SELECT * FROM workflow_runs WHERE idempotency_key=?", (key,)
            ).fetchone()
            if existing:
                if existing["request_digest"] != digest:
                    raise WorkflowConflict("idempotency key was already used for a different workflow or agent specification.")
                if initial_event is not None:
                    event_exists = db.execute(
                        "SELECT 1 FROM task_events WHERE task_id=? AND kind=? LIMIT 1",
                        (existing["run_id"], initial_event["kind"]),
                    ).fetchone()
                    if event_exists is None:
                        self._append_task_event_in_transaction(
                            db, existing["run_id"], kind=initial_event["kind"],
                            actor_id=initial_event["actor_id"], payload=initial_event["payload"],
                            expected_version=existing["version"], now=now,
                        )
                return self._row(db.execute(
                    "SELECT * FROM workflow_runs WHERE run_id=?", (existing["run_id"],)
                ).fetchone())
            run_id = secrets.token_urlsafe(18)
            db.execute("""
                INSERT INTO workflow_runs (
                    run_id, idempotency_key, request_digest, workflow_name,
                    definition_json, state, created_at, updated_at,
                    agent_execution_spec_id, agent_execution_spec_digest, owner_id
                ) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)
            """, (run_id, key, digest, name, definition_json, now, now, spec_id, spec_digest, owner))
            for dependency_id in dependency_ids:
                db.execute(
                    "INSERT INTO workflow_run_dependencies(task_id, depends_on_task_id, created_at) "
                    "VALUES (?, ?, ?)",
                    (run_id, dependency_id, now),
                )
            if retry_parent is not None:
                db.execute(
                    "INSERT INTO workflow_run_retries(parent_task_id, retry_task_id, created_at) "
                    "VALUES (?, ?, ?)",
                    (retry_parent, run_id, now),
                )
            if initial_event is not None:
                self._append_task_event_in_transaction(
                    db, run_id, kind=initial_event["kind"],
                    actor_id=initial_event["actor_id"], payload=initial_event["payload"],
                    expected_version=0, now=now,
                )
            return self._row(db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone())

    @staticmethod
    def _spec_requires_approval(db: sqlite3.Connection, spec_id: str | None) -> bool:
        if spec_id is None:
            return False
        row = db.execute(
            "SELECT spec_json, spec_digest FROM agent_execution_specs WHERE spec_id=?", (spec_id,)
        ).fetchone()
        if row is None:
            # A task with a broken agent reference must never be dispatched.
            return True
        actual_digest = hashlib.sha256(row["spec_json"].encode("utf-8")).hexdigest()
        if actual_digest != row["spec_digest"]:
            # Corrupt specs are never allowed to lower an approval requirement.
            return True
        try:
            spec_value = json.loads(row["spec_json"])
        except (TypeError, ValueError):
            # Malformed policy data must never make an agent task executable.
            return True
        if not isinstance(spec_value, dict):
            return True
        policy = spec_value.get("approval_policy", "required")
        if policy not in {"required", "per_action", "not_requested"}:
            return True
        return policy in {"required", "per_action"}

    @staticmethod
    def _requires_approval(definition: list[dict[str, Any]]) -> bool:
        return any(step.get("requires_approval", True) is True for step in definition)

    def approve(self, run_id: str, *, actor_id: str, session_id: str, expected_version: int) -> WorkflowRun:
        """Persist approval for this exact definition; caller must authenticate actor_id."""
        _validated_run_identifier(run_id)
        if type(actor_id) is not str or not actor_id.strip() or len(actor_id) > 200 or chr(0) in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        if type(session_id) is not str or not session_id.strip() or len(session_id) > 512 or chr(0) in session_id:
            raise ValueError("session_id must be non-empty bounded text.")
        try:
            run_id.encode("utf-8", errors="strict")
            actor_id.encode("utf-8", errors="strict")
            session_id.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("approval identifiers must contain valid UTF-8 text.") from exc
        session_hash = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError("workflow run not found.")
            if row["version"] != expected_version:
                raise WorkflowConflict("workflow run version changed; reload before approving.")
            if row["state"] != "queued":
                raise WorkflowTransitionError("only queued workflows can be approved.")
            updated = db.execute("""
                UPDATE workflow_runs SET approved_by=?, approved_at=?,
                    approval_digest=request_digest, approved_session_hash=?,
                    updated_at=?, version=version+1
                WHERE run_id=? AND version=? AND state='queued'
            """, (actor_id.strip(), now, session_hash, now, run_id, expected_version))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow run changed concurrently.")
            return self._row(db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone())

    def get_dependencies(self, task_id: str) -> tuple[str, ...]:
        _validated_run_identifier(task_id, "task_id")
        with self._connect() as db:
            rows = db.execute(
                "SELECT depends_on_task_id FROM workflow_run_dependencies "
                "WHERE task_id=? ORDER BY depends_on_task_id",
                (task_id,),
            ).fetchall()
            return tuple(row["depends_on_task_id"] for row in rows)

    def claim_next(
        self, *, worker_id: str, lease_seconds: int = 60,
        worker_session: tuple[str, str] | None = None,
    ) -> WorkflowRun | None:
        """Atomically claim the oldest queued run; never steals or replays running work."""
        if type(worker_id) is not str or not worker_id.strip() or len(worker_id) > 200 or chr(0) in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        try:
            worker_id.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("worker_id must contain valid UTF-8 text.") from exc
        if worker_session is not None and (
            type(worker_session) is not tuple or len(worker_session) != 2
            or type(worker_session[0]) is not str or type(worker_session[1]) is not str
        ):
            raise ValueError("worker_session must be a built-in (worker_id, token) tuple.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        lease_expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self._connect() as db:
            # Serialize session fencing, selection, and claim in one transaction.
            # The worker registry must share this database file.
            db.execute("BEGIN IMMEDIATE")
            if worker_session is None and db.execute(
                "SELECT 1 FROM automation_workers WHERE worker_id=? AND status='active'",
                (worker_id,),
            ).fetchone() is not None:
                raise WorkflowTransitionError("registered workers must present their current session to claim tasks.")
            if worker_session is not None:
                session_worker_id, session_token = worker_session
                if not session_worker_id.strip() or len(session_worker_id) > 200 or chr(0) in session_worker_id:
                    raise ValueError("worker session identity must be non-empty bounded text.")
                try:
                    session_worker_id.encode("utf-8", errors="strict")
                except UnicodeEncodeError as exc:
                    raise ValueError("worker session identity must contain valid UTF-8 text.") from exc
                if session_worker_id != worker_id:
                    raise WorkflowTransitionError("worker session identity does not match claim identity.")
                if not session_token or len(session_token) > 256 or chr(0) in session_token:
                    raise ValueError("worker session token must be bounded non-empty text.")
                try:
                    session_token.encode("utf-8", errors="strict")
                except UnicodeEncodeError as exc:
                    raise ValueError("worker session token must contain valid UTF-8 text.") from exc
                session_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
                current_session = db.execute(
                    "SELECT metadata_json FROM automation_workers "
                    "WHERE worker_id=? AND session_hash=? AND status='active'",
                    (worker_id, session_hash),
                ).fetchone()
                if current_session is None:
                    raise WorkflowTransitionError("worker registry session is not current or active.")
                if not _worker_session_is_fresh(db, worker_id, session_hash, now):
                    raise WorkflowTransitionError("worker registry session heartbeat is stale.")
                # Parallel child sessions are independently token-fenced, but
                # must also remain subordinate to the exact parent process
                # session that created them. Validate both identities inside
                # this same BEGIN IMMEDIATE transaction as task selection/claim.
                try:
                    worker_metadata = json.loads(current_session["metadata_json"])
                except (TypeError, ValueError):
                    raise WorkflowTransitionError("worker registry metadata is invalid.")
                if worker_metadata.get("role") == "specialist_pool_child":
                    parent_worker_id = worker_metadata.get("parent_worker_id")
                    parent_session_hash = worker_metadata.get("parent_session_hash")
                    if (
                        not isinstance(parent_worker_id, str) or not parent_worker_id.strip()
                        or not isinstance(parent_session_hash, str)
                        or not re.fullmatch(r"[0-9a-f]{64}", parent_session_hash)
                    ):
                        raise WorkflowTransitionError("child worker parent session binding is invalid.")
                    if not _parent_worker_session_is_fresh(
                        db, parent_worker_id, parent_session_hash, now,
                    ):
                        raise WorkflowTransitionError("child worker parent session is no longer current or active.")
            # Terminally failed prerequisites block dependants; retryable failed
            # prerequisites remain pending so an operator can retry them first.
            blocked = db.execute("""
                SELECT r.run_id, r.version
                FROM workflow_runs r
                WHERE r.state='queued' AND r.owner_id IS NOT NULL AND EXISTS (
                    SELECT 1 FROM workflow_run_dependencies d
                    WHERE d.task_id=r.run_id AND NOT EXISTS (
                        WITH RECURSIVE lineage(task_id) AS (
                            SELECT d.depends_on_task_id
                            UNION
                            SELECT rr.retry_task_id FROM workflow_run_retries rr
                            JOIN lineage l ON rr.parent_task_id=l.task_id
                        ),
                        leaves(task_id) AS (
                            SELECT l.task_id FROM lineage l
                            WHERE NOT EXISTS (
                                SELECT 1 FROM workflow_run_retries child
                                JOIN lineage descendant ON descendant.task_id=child.retry_task_id
                                WHERE child.parent_task_id=l.task_id
                            )
                        )
                        SELECT 1 FROM leaves l JOIN workflow_runs p ON p.run_id=l.task_id
                        WHERE p.state NOT IN ('cancelled', 'blocked')
                    )
                )
                ORDER BY r.created_at, r.run_id LIMIT 100
            """).fetchall()
            for candidate in blocked:
                updated = db.execute(
                    "UPDATE workflow_runs SET state='blocked', error_code='dependency_terminal', "
                    "updated_at=?, version=version+1 WHERE run_id=? AND version=? AND state='queued'",
                    (now, candidate["run_id"], candidate["version"]),
                )
                if updated.rowcount == 1:
                    self._append_task_event_in_transaction(
                        db, candidate["run_id"], kind="task.blocked",
                        actor_id="workflow-system",
                        payload={"reason": "dependency_terminal"},
                        expected_version=candidate["version"] + 1, now=now,
                    )
            rows = db.execute("""
                SELECT * FROM workflow_runs r WHERE r.state='queued'
                AND r.owner_id IS NOT NULL
                AND NOT EXISTS (
                    SELECT 1 FROM workflow_run_dependencies d
                    WHERE d.task_id=r.run_id AND NOT EXISTS (
                        WITH RECURSIVE lineage(task_id) AS (
                            SELECT d.depends_on_task_id
                            UNION
                            SELECT rr.retry_task_id FROM workflow_run_retries rr
                            JOIN lineage l ON rr.parent_task_id=l.task_id
                        )
                        SELECT 1 FROM lineage l JOIN workflow_runs p ON p.run_id=l.task_id
                        WHERE p.state='succeeded'
                    )
                )
                ORDER BY r.created_at, r.run_id LIMIT 100
            """).fetchall()
            if self.require_active_approval_sessions:
                tables = {item["name"] for item in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name='auth_sessions'"
                ).fetchall()}
                if "auth_sessions" not in tables:
                    raise WorkflowTransitionError(
                        "active approval-session enforcement requires auth_sessions in the shared database."
                    )
            row = next((
                candidate for candidate in rows
                if (
                    (
                        not self._requires_approval(json.loads(candidate["definition_json"]))
                        and not self._spec_requires_approval(db, candidate["agent_execution_spec_id"])
                    )
                    or (
                        candidate["approved_by"] and candidate["approved_at"]
                        and candidate["approved_session_hash"]
                        and candidate["approval_digest"] == candidate["request_digest"]
                        and (
                            not self.require_active_approval_sessions
                            or db.execute(
                                "SELECT 1 FROM auth_sessions WHERE token_hash=? "
                                "AND revoked_at IS NULL AND expires_at>?",
                                (candidate["approved_session_hash"], now),
                            ).fetchone() is not None
                        )
                    )
                )
            ), None)
            if row is None:
                return None
            claimed_session_hash = (
                hashlib.sha256(worker_session[1].encode("utf-8")).hexdigest()
                if worker_session is not None else None
            )
            updated = db.execute("""
                UPDATE workflow_runs SET state='running', updated_at=?,
                    version=version+1, attempts=attempts+1, lease_owner=?,
                    lease_expires_at=?, lease_session_hash=?
                WHERE run_id=? AND version=? AND state='queued' AND owner_id IS NOT NULL
            """, (
                now, worker_id.strip(), lease_expires, claimed_session_hash,
                row["run_id"], row["version"],
            ))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow run was claimed concurrently.")
            claimed = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (row["run_id"],)
            ).fetchone()
            return self._row(claimed)

    def renew_lease(
        self, run_id: str, *, worker_id: str, expected_version: int,
        lease_seconds: int = 60,
        expected_worker_session: tuple[str, str] | None = None,
    ) -> WorkflowRun:
        """Renew only the active worker's unexpired lease using compare-and-swap."""
        if type(run_id) is not str or not run_id.strip() or len(run_id) > 200 or chr(0) in run_id:
            raise ValueError("run_id must be non-empty bounded text.")
        if type(worker_id) is not str or not worker_id.strip() or len(worker_id) > 200 or chr(0) in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        try:
            run_id.encode("utf-8", errors="strict")
            worker_id.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("lease identifiers must contain valid UTF-8 text.") from exc
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        lease_expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            if row is None:
                raise KeyError("workflow run not found.")
            if row["state"] != "running" or row["lease_owner"] != worker_id:
                raise WorkflowTransitionError("only the current worker may renew a running lease.")
            if expected_worker_session is None and (
                row["lease_session_hash"] is not None
                or db.execute(
                    "SELECT 1 FROM automation_workers WHERE worker_id=? AND status='active'",
                    (worker_id.strip(),),
                ).fetchone() is not None
            ):
                raise WorkflowConflict("registered workers must present the session that owns the task lease.")
            if expected_worker_session is not None:
                if (
                    type(expected_worker_session) is not tuple
                    or len(expected_worker_session) != 2
                    or type(expected_worker_session[0]) is not str
                    or expected_worker_session[0] != worker_id
                    or type(expected_worker_session[1]) is not str
                ):
                    raise ValueError("expected_worker_session must be a built-in tuple matching worker_id.")
                session_worker_id, session_token = expected_worker_session
                if not session_token or len(session_token) > 256 or chr(0) in session_token:
                    raise ValueError("worker session token must be bounded non-empty text.")
                try:
                    session_token.encode("utf-8", errors="strict")
                except UnicodeEncodeError as exc:
                    raise ValueError("worker session token must contain valid UTF-8 text.") from exc
                session_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
                active_session = db.execute(
                    "SELECT metadata_json FROM automation_workers "
                    "WHERE worker_id=? AND session_hash=? AND status='active'",
                    (session_worker_id, session_hash),
                ).fetchone()
                if active_session is None:
                    raise WorkflowConflict("worker registry session is no longer current or active.")
                if not _worker_session_is_fresh(db, session_worker_id, session_hash, now):
                    raise WorkflowConflict("worker registry session heartbeat is stale.")
                if row["lease_session_hash"] != session_hash:
                    raise WorkflowConflict("worker session does not own this task lease.")
                try:
                    session_metadata = json.loads(active_session["metadata_json"])
                except (TypeError, ValueError):
                    raise WorkflowConflict("worker registry metadata is invalid.")
                if type(session_metadata) is not dict:
                    raise WorkflowConflict("worker registry metadata is invalid.")
                if session_metadata.get("role") == "specialist_pool_child":
                    parent_id = session_metadata.get("parent_worker_id")
                    parent_hash = session_metadata.get("parent_session_hash")
                    if (
                        type(parent_id) is not str or not parent_id
                        or type(parent_hash) is not str
                        or not re.fullmatch(r"[0-9a-f]{64}", parent_hash)
                        or not _parent_worker_session_is_fresh(db, parent_id, parent_hash, now)
                    ):
                        raise WorkflowConflict("worker parent session is no longer current or active.")
            if row["version"] != expected_version:
                raise WorkflowConflict("workflow run version changed; reload before renewing.")
            if not row["lease_expires_at"] or row["lease_expires_at"] <= now:
                raise WorkflowConflict("expired workflow lease cannot be renewed.")
            updated = db.execute("""
                UPDATE workflow_runs SET lease_expires_at=?, updated_at=?, version=version+1
                WHERE run_id=? AND version=? AND state='running'
                    AND lease_owner=? AND lease_expires_at>?
            """, (lease_expires, now, run_id, expected_version, worker_id, now))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow lease changed concurrently or expired.")
            renewed = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone()
            return self._row(renewed)

    def has_current_worker_lease(
        self, run_id: str, worker_id: str, owner_sha256: str,
    ) -> bool:
        """Check task lease and registered worker-session identity in one read snapshot."""
        if type(run_id) is not str or not run_id.strip() or len(run_id) > 200 or chr(0) in run_id:
            raise ValueError("run_id must be non-empty bounded text.")
        if type(worker_id) is not str or not worker_id.strip() or len(worker_id) > 200 or chr(0) in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if type(owner_sha256) is not str or not re.fullmatch(r"[0-9a-f]{64}", owner_sha256):
            raise ValueError("owner_sha256 must be a SHA-256 hex digest.")
        try:
            run_id.encode("utf-8", errors="strict")
            worker_id.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("lease identifiers must contain valid UTF-8 text.") from exc
        now = _now()
        with self._connect() as db:
            row = db.execute(
                "SELECT state, lease_owner, lease_expires_at, lease_session_hash, owner_id "
                "FROM workflow_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if (
                row is None or type(row["owner_id"]) is not str
                or hashlib.sha256(row["owner_id"].encode("utf-8", errors="strict")).hexdigest() != owner_sha256
                or row["state"] != "running"
                or row["lease_owner"] != worker_id.strip()
                or not row["lease_expires_at"] or row["lease_expires_at"] <= now
            ):
                return False
            session_hash = row["lease_session_hash"]
            if session_hash is None:
                return db.execute(
                    "SELECT 1 FROM automation_workers WHERE worker_id=? AND status='active'",
                    (worker_id.strip(),),
                ).fetchone() is None
            active = db.execute(
                "SELECT metadata_json FROM automation_workers "
                "WHERE worker_id=? AND session_hash=? AND status='active'",
                (worker_id.strip(), session_hash),
            ).fetchone()
            if active is None or not _worker_session_is_fresh(
                db, worker_id.strip(), session_hash, now,
            ):
                return False
            try:
                metadata = json.loads(active["metadata_json"])
            except (TypeError, ValueError):
                return False
            if type(metadata) is not dict:
                return False
            if metadata.get("role") != "specialist_pool_child":
                return True
            parent_id = metadata.get("parent_worker_id")
            parent_hash = metadata.get("parent_session_hash")
            if (
                type(parent_id) is not str or not parent_id
                or type(parent_hash) is not str
                or not re.fullmatch(r"[0-9a-f]{64}", parent_hash)
            ):
                return False
            return _parent_worker_session_is_fresh(db, parent_id, parent_hash, now)

    def get(self, run_id: str) -> WorkflowRun | None:
        _validated_run_identifier(run_id)
        with self._connect() as db:
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            return self._row(row) if row else None

    def create_execution_provisioning_reservation(
        self, *, task_id: str, expected_version: int, worker_id: str,
        worker_session: tuple[str, str], execution_spec_id: str,
        execution_spec_digest: str, image_digest: str, argv: list[str],
    ) -> dict[str, Any]:
        """Persist a non-authorizing Docker provisioning reservation before create."""
        _validated_run_identifier(task_id, "task_id")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if type(worker_id) is not str or not worker_id.strip() or len(worker_id) > 200 or chr(0) in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if (type(worker_session) is not tuple or len(worker_session) != 2
            or type(worker_session[0]) is not str or worker_session[0] != worker_id
            or type(worker_session[1]) is not str or not worker_session[1]
            or len(worker_session[1]) > 256 or chr(0) in worker_session[1]):
            raise ValueError("worker_session must bind the exact worker ID and bounded token.")
        if type(execution_spec_id) is not str or not execution_spec_id or len(execution_spec_id) > 80 or chr(0) in execution_spec_id:
            raise ValueError("execution_spec_id must be bounded non-empty text.")
        for value, field in ((execution_spec_digest, "execution_spec_digest"), (image_digest, "image_digest")):
            if type(value) is not str or not re.fullmatch(r"[0-9a-f]{64}", value):
                raise ValueError(f"{field} must be a SHA-256 hex digest.")
        if type(argv) is not list or not argv or len(argv) > 128 or any(
            type(arg) is not str or not arg or len(arg) > 4096 or chr(0) in arg for arg in argv
        ):
            raise ValueError("argv must contain 1..128 bounded non-empty NUL-free arguments.")
        argv_json = _bounded_json(argv, 16 * 1024, "execution argv")
        argv_digest = hashlib.sha256(argv_json.encode("utf-8")).hexdigest()
        session_hash = hashlib.sha256(worker_session[1].encode("utf-8")).hexdigest()
        reservation_id = secrets.token_hex(32)
        container_name = "yuki-gate-" + secrets.token_hex(16)
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            task = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (task_id,)).fetchone()
            if task is None:
                raise KeyError("workflow run not found.")
            if task["version"] != expected_version:
                raise WorkflowConflict("task version changed before provisioning reservation.")
            if (task["state"] != "running" or task["lease_owner"] != worker_id
                or not task["lease_expires_at"] or task["lease_expires_at"] <= now
                or task["lease_session_hash"] != session_hash):
                raise WorkflowConflict("current session-fenced task lease is required for provisioning.")
            worker = db.execute(
                "SELECT metadata_json FROM automation_workers WHERE worker_id=? AND session_hash=? AND status='active'",
                (worker_id, session_hash),
            ).fetchone()
            if worker is None or not _worker_session_is_fresh(db, worker_id, session_hash, now):
                raise WorkflowConflict("worker registry session is not current or fresh.")
            try:
                metadata = json.loads(worker["metadata_json"])
            except (TypeError, ValueError) as exc:
                raise WorkflowConflict("worker registry metadata is invalid.") from exc
            if type(metadata) is not dict:
                raise WorkflowConflict("worker registry metadata is invalid.")
            parent_id = metadata.get("parent_worker_id") if metadata.get("role") == "specialist_pool_child" else None
            parent_hash = metadata.get("parent_session_hash") if parent_id else None
            if parent_id is not None and (
                type(parent_id) is not str or not parent_id.strip() or type(parent_hash) is not str
                or not re.fullmatch(r"[0-9a-f]{64}", parent_hash)
                or not _parent_worker_session_is_fresh(db, parent_id, parent_hash, now)
            ):
                raise WorkflowConflict("parent worker session is not current or fresh.")
            if type(task["owner_id"]) is not str or not task["owner_id"]:
                raise WorkflowConflict("provisioning requires an account-owned task.")
            if (task["agent_execution_spec_id"] != execution_spec_id
                or task["agent_execution_spec_digest"] != execution_spec_digest):
                raise WorkflowConflict("task execution-spec binding does not match reservation.")
            spec = db.execute("SELECT spec_json, spec_digest, owner_id FROM agent_execution_specs WHERE spec_id=?",
                              (execution_spec_id,)).fetchone()
            if spec is None or spec["owner_id"] != task["owner_id"]:
                raise WorkflowConflict("execution specification is missing or belongs to another owner.")
            actual_digest = hashlib.sha256(spec["spec_json"].encode("utf-8")).hexdigest()
            if actual_digest != spec["spec_digest"] or actual_digest != execution_spec_digest:
                raise WorkflowConflict("persisted execution specification failed integrity validation.")
            try:
                spec_value = json.loads(spec["spec_json"])
            except (TypeError, ValueError) as exc:
                raise WorkflowConflict("persisted execution specification is malformed.") from exc
            if type(spec_value) is not dict:
                raise WorkflowConflict("persisted execution specification is malformed.")
            requires_approval = (self._requires_approval(json.loads(task["definition_json"]))
                                 or self._spec_requires_approval(db, execution_spec_id))
            approval_hash = task["approved_session_hash"]
            if requires_approval:
                if not (task["approved_by"] and task["approved_at"] and approval_hash
                        and task["approval_digest"] == task["request_digest"]):
                    raise WorkflowConflict("current request-bound approval is required.")
                if self.require_active_approval_sessions:
                    table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='auth_sessions'").fetchone()
                    if table is None:
                        raise WorkflowConflict("strict approval-session table is unavailable.")
                    active = db.execute("SELECT 1 FROM auth_sessions WHERE token_hash=? AND revoked_at IS NULL AND expires_at>?",
                                        (approval_hash, now)).fetchone()
                    if active is None:
                        raise WorkflowConflict("approving session is revoked, expired, or unavailable.")
            if db.execute("SELECT 1 FROM execution_release_intents WHERE task_id=?", (task_id,)).fetchone():
                raise WorkflowConflict("task already has an execution release intent.")
            if db.execute("SELECT 1 FROM execution_provisioning_reservations WHERE task_id=?", (task_id,)).fetchone():
                raise WorkflowConflict("task already has a provisioning reservation.")
            db.execute(
                "INSERT INTO execution_provisioning_reservations ("
                "reservation_id, task_id, task_version, worker_id, worker_session_hash, "
                "parent_worker_id, parent_session_hash, owner_id, request_digest, approval_session_hash, "
                "execution_spec_id, execution_spec_digest, image_digest, argv_json, argv_digest, "
                "container_name, state, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'provisioning', ?, ?)",
                (reservation_id, task_id, expected_version, worker_id, session_hash, parent_id, parent_hash,
                 task["owner_id"], task["request_digest"], approval_hash if requires_approval else None,
                 execution_spec_id, execution_spec_digest, image_digest, argv_json, argv_digest,
                 container_name, now, now),
            )
            return {"reservation_id": reservation_id, "task_id": task_id,
                    "state": "provisioning", "container_name": container_name,
                    "docker_label": "com.yuki.execution-reservation=" + reservation_id,
                    "argv_digest": argv_digest, "created_at": now}

    def mark_execution_provisioning_reconciliation_required(
        self, reservation_id: str, *, failure_code: str, actor: str = "trusted-execution-supervisor",
    ) -> dict[str, Any]:
        """Retain an ambiguous provisioning attempt for label-based recovery."""
        if type(reservation_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", reservation_id):
            raise ValueError("reservation_id must be a 64-character lowercase hex token.")
        if type(failure_code) is not str or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", failure_code):
            raise ValueError("failure_code must be a bounded lowercase identifier.")
        if type(actor) is not str or not actor.strip() or len(actor) > 100 or chr(0) in actor:
            raise ValueError("actor must be non-empty bounded text.")
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            updated = db.execute(
                "UPDATE execution_provisioning_reservations SET state='reconciliation_required', "
                "failure_code=?, updated_at=? WHERE reservation_id=? AND state='provisioning'",
                (failure_code, now, reservation_id),
            )
            if updated.rowcount != 1:
                raise WorkflowConflict("provisioning reservation is missing or no longer active.")
            return {"reservation_id": reservation_id, "state": "reconciliation_required",
                    "failure_code": failure_code, "actor": actor.strip(), "updated_at": now}

    def finalize_absent_execution_provisioning_reservation(
        self, reservation_id: str, *, evidence: dict[str, Any],
        actor: str = "trusted-execution-supervisor",
    ) -> dict[str, Any]:
        """Fail closed until a durable create-owner fencing protocol exists.

        A point-in-time zero-match query or exact-ID cleanup cannot prove that an
        earlier Docker create request is no longer in flight. The SQLite store
        currently has no authoritative create-owner fence, so it must not
        terminalize this reservation based on caller-supplied daemon evidence.
        """
        if type(reservation_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", reservation_id):
            raise ValueError("reservation_id must be a 64-character lowercase hex token.")
        if type(actor) is not str or not actor.strip() or len(actor) > 100 or chr(0) in actor:
            raise ValueError("actor must be non-empty bounded text.")
        raise WorkflowTransitionError(
            "provisioning cannot be finalized until durable create-owner fencing is implemented."
        )
        if type(evidence) is not dict or evidence.get("daemon_absent") is not True:
            raise WorkflowTransitionError("confirmed daemon absence is required.")
        label_lookup = evidence.get("label_lookup_completed") is True
        no_match = evidence.get("match_count") == 0 and type(evidence.get("match_count")) is int
        exact_cleanup = (evidence.get("cleanup_method") == "exact_container_id"
                         and evidence.get("cleanup_verified") is True)
        if not label_lookup or not (no_match or exact_cleanup):
            raise WorkflowTransitionError("reconciliation requires completed exact-label lookup and zero matches or verified exact-ID cleanup.")
        evidence_json = _bounded_json(evidence, 8 * 1024, "provisioning reconciliation evidence")
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            reservation = db.execute(
                "SELECT task_id, state FROM execution_provisioning_reservations WHERE reservation_id=?",
                (reservation_id,),
            ).fetchone()
            if reservation is None or reservation["state"] != "reconciliation_required":
                raise WorkflowConflict("provisioning reservation is not awaiting reconciliation.")
            task = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (reservation["task_id"],)).fetchone()
            if task is None or task["state"] != "running":
                raise WorkflowConflict("reconciliation requires the task to remain running.")
            self._append_task_event_in_transaction(
                db, reservation["task_id"], kind="task.interrupted", actor_id=actor.strip(),
                payload={"reason": "provisioning_reconciled_before_authorization",
                         "reservation_id": reservation_id, "daemon_absent": True,
                         "reconciliation_evidence": json.loads(evidence_json)},
                expected_version=task["version"], now=now,
            )
            updated_task = db.execute(
                "UPDATE workflow_runs SET state='interrupted', error_code='provisioning_reconciled', "
                "updated_at=?, version=version+1, lease_owner=NULL, lease_expires_at=NULL, "
                "lease_session_hash=NULL WHERE run_id=? AND version=? AND state='running'",
                (now, reservation["task_id"], task["version"] + 1),
            )
            if updated_task.rowcount != 1:
                raise WorkflowConflict("task changed while finalizing provisioning reconciliation.")
            updated_reservation = db.execute(
                "UPDATE execution_provisioning_reservations SET state='terminal', "
                "failure_code='provisioning_reconciled' WHERE reservation_id=? AND state='reconciliation_required'",
                (reservation_id,),
            )
            if updated_reservation.rowcount != 1:
                raise WorkflowConflict("provisioning reservation changed during reconciliation.")
            return {"reservation_id": reservation_id, "task_id": reservation["task_id"],
                    "state": "terminal", "task_state": "interrupted", "updated_at": now}
    def get_execution_provisioning_reservation(self, reservation_id: str) -> dict[str, Any] | None:
        """Fetch a provisioning reservation; it never grants execution authority."""
        if type(reservation_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", reservation_id):
            raise ValueError("reservation_id must be a 64-character lowercase hex token.")
        with self._connect() as db:
            row = db.execute("SELECT * FROM execution_provisioning_reservations WHERE reservation_id=?",
                             (reservation_id,)).fetchone()
            if row is None:
                return None
            value = dict(row)
            value["argv"] = json.loads(value.pop("argv_json"))
            return value

    def list_unresolved_execution_provisioning_reservations(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """List reservations that require provisioning or recovery work."""
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer between 1 and 500.")
        with self._connect() as db:
            rows = db.execute(
                "SELECT reservation_id, task_id, task_version, container_name, state, created_at, updated_at, failure_code "
                "FROM execution_provisioning_reservations WHERE state IN ('provisioning', 'reconciliation_required') "
                "ORDER BY created_at LIMIT ?", (limit,),
            ).fetchall()
            return [dict(row) for row in rows]
    def create_execution_release_intent(
        self, *, task_id: str, expected_version: int, worker_id: str,
        worker_session: tuple[str, str], execution_spec_id: str,
        execution_spec_digest: str, image_digest: str, argv: list[str],
        container_id: str, gate_pid: int, reservation_id: str,
    ) -> dict[str, Any]:
        """Atomically authorize one prepared gate tuple; never retries an existing intent.

        The returned durable intent is the authorization linearization point,
        not evidence that a socket delivery or exec transition succeeded.
        """
        _validated_run_identifier(task_id, "task_id")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if type(worker_id) is not str or not worker_id.strip() or len(worker_id) > 200 or chr(0) in worker_id:
            raise ValueError("worker_id must be non-empty bounded text.")
        if (
            type(worker_session) is not tuple or len(worker_session) != 2
            or type(worker_session[0]) is not str or worker_session[0] != worker_id
            or type(worker_session[1]) is not str or not worker_session[1]
            or len(worker_session[1]) > 256 or chr(0) in worker_session[1]
        ):
            raise ValueError("worker_session must bind the exact worker ID and a bounded session token.")
        for value, field, limit in (
            (execution_spec_id, "execution_spec_id", 80),
            (container_id, "container_id", 64),
        ):
            if type(value) is not str or not value or len(value) > limit or chr(0) in value:
                raise ValueError(f"{field} must be bounded non-empty text.")
        if not re.fullmatch(r"[0-9a-f]{64}", execution_spec_digest or ""):
            raise ValueError("execution_spec_digest must be a SHA-256 hex digest.")
        if not re.fullmatch(r"[0-9a-f]{64}", image_digest or ""):
            raise ValueError("image_digest must be a SHA-256 hex digest.")
        if not re.fullmatch(r"[0-9a-f]{64}", container_id or ""):
            raise ValueError("container_id must be a full daemon-assigned Docker ID.")
        if type(gate_pid) is not int or gate_pid <= 0:
            raise ValueError("gate_pid must be a positive integer.")
        if type(argv) is not list or not argv or len(argv) > 128:
            raise ValueError("argv must be a non-empty list of at most 128 arguments.")
        if any(
            type(arg) is not str or not arg or len(arg) > 4096 or chr(0) in arg
            for arg in argv
        ):
            raise ValueError("argv arguments must be bounded non-empty NUL-free strings.")
        argv_json = _bounded_json(argv, 16 * 1024, "execution argv")
        argv_digest = hashlib.sha256(argv_json.encode("utf-8")).hexdigest()
        if type(reservation_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", reservation_id):
            raise ValueError("reservation_id must be a 64-character lowercase hex token.")
        worker_session_hash = hashlib.sha256(worker_session[1].encode("utf-8")).hexdigest()
        now = _now()
        intent_id = secrets.token_hex(32)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (task_id,),
            ).fetchone()
            if row is None:
                raise KeyError("workflow run not found.")
            # Heartbeats and lifecycle audit events legitimately advance task version
            # while Docker is being provisioned. Revalidate the live lease/session,
            # immutable request/spec tuple, and approval below; task_version on the
            # reservation is an audit snapshot, not a lease fence.
            if (
                row["state"] != "running" or row["lease_owner"] != worker_id
                or not row["lease_expires_at"] or row["lease_expires_at"] <= now
                or row["lease_session_hash"] != worker_session_hash
            ):
                raise WorkflowConflict("current session-fenced task lease is required for execution authorization.")
            active_worker = db.execute(
                "SELECT metadata_json FROM automation_workers "
                "WHERE worker_id=? AND session_hash=? AND status='active'",
                (worker_id, worker_session_hash),
            ).fetchone()
            if active_worker is None or not _worker_session_is_fresh(
                db, worker_id, worker_session_hash, now,
            ):
                raise WorkflowConflict("worker registry session is not current or fresh.")
            try:
                metadata = json.loads(active_worker["metadata_json"])
            except (TypeError, ValueError):
                raise WorkflowConflict("worker registry metadata is invalid.")
            if type(metadata) is not dict:
                raise WorkflowConflict("worker registry metadata is invalid.")
            parent_worker_id = None
            parent_session_hash = None
            if metadata.get("role") == "specialist_pool_child":
                parent_worker_id = metadata.get("parent_worker_id")
                parent_session_hash = metadata.get("parent_session_hash")
                if (
                    type(parent_worker_id) is not str or not parent_worker_id.strip()
                    or type(parent_session_hash) is not str
                    or not re.fullmatch(r"[0-9a-f]{64}", parent_session_hash)
                    or not _parent_worker_session_is_fresh(
                        db, parent_worker_id, parent_session_hash, now,
                    )
                ):
                    raise WorkflowConflict("parent worker session is not current or fresh.")
            if type(row["owner_id"]) is not str or not row["owner_id"]:
                raise WorkflowConflict("execution authorization requires an account-owned task.")
            if (
                row["agent_execution_spec_id"] != execution_spec_id
                or row["agent_execution_spec_digest"] != execution_spec_digest
            ):
                raise WorkflowConflict("task execution-spec binding does not match the prepared context.")
            spec = db.execute(
                "SELECT spec_json, spec_digest, owner_id FROM agent_execution_specs WHERE spec_id=?",
                (execution_spec_id,),
            ).fetchone()
            if spec is None or spec["owner_id"] != row["owner_id"]:
                raise WorkflowConflict("execution specification is missing or belongs to another owner.")
            actual_spec_digest = hashlib.sha256(spec["spec_json"].encode("utf-8")).hexdigest()
            if actual_spec_digest != spec["spec_digest"] or actual_spec_digest != execution_spec_digest:
                raise WorkflowConflict("persisted execution specification failed integrity validation.")
            try:
                spec_value = json.loads(spec["spec_json"])
            except (TypeError, ValueError):
                raise WorkflowConflict("persisted execution specification is malformed.")
            if type(spec_value) is not dict:
                raise WorkflowConflict("persisted execution specification is malformed.")
            requires_approval = (
                self._requires_approval(json.loads(row["definition_json"]))
                or self._spec_requires_approval(db, execution_spec_id)
            )
            approval_session_hash = row["approved_session_hash"]
            if requires_approval:
                if not (
                    row["approved_by"] and row["approved_at"]
                    and approval_session_hash
                    and row["approval_digest"] == row["request_digest"]
                ):
                    raise WorkflowConflict("current request-bound approval is required.")
                if self.require_active_approval_sessions:
                    table = db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='auth_sessions'"
                    ).fetchone()
                    if table is None:
                        raise WorkflowConflict("strict approval-session table is unavailable.")
                    active_approval = db.execute(
                        "SELECT 1 FROM auth_sessions WHERE token_hash=? "
                        "AND revoked_at IS NULL AND expires_at>?",
                        (approval_session_hash, now),
                    ).fetchone()
                    if active_approval is None:
                        raise WorkflowConflict("approving session is revoked, expired, or unavailable.")
            existing = db.execute(
                "SELECT intent_id FROM execution_release_intents WHERE task_id=?",
                (task_id,),
            ).fetchone()
            if existing is not None:
                raise WorkflowConflict("task already has a one-shot execution release intent.")
            reservation = db.execute(
                "SELECT * FROM execution_provisioning_reservations WHERE reservation_id=?",
                (reservation_id,),
            ).fetchone()
            if reservation is None or reservation["state"] != "provisioning":
                raise WorkflowConflict("active provisioning reservation is required for conversion.")
            if (
                reservation["task_id"] != task_id
                or reservation["worker_id"] != worker_id
                or reservation["worker_session_hash"] != worker_session_hash
                or reservation["parent_worker_id"] != parent_worker_id
                or reservation["parent_session_hash"] != parent_session_hash
                or reservation["owner_id"] != row["owner_id"]
                or reservation["request_digest"] != row["request_digest"]
                or reservation["execution_spec_id"] != execution_spec_id
                or reservation["execution_spec_digest"] != execution_spec_digest
                or reservation["image_digest"] != image_digest
                or reservation["argv_digest"] != argv_digest
                or reservation["approval_session_hash"] != (approval_session_hash if requires_approval else None)
            ):
                raise WorkflowConflict("provisioning reservation does not match the authorized execution tuple.")
            db.execute("""
                INSERT INTO execution_release_intents (
                    intent_id, task_id, task_version, worker_id, worker_session_hash,
                    parent_worker_id, parent_session_hash, owner_id, request_digest,
                    approval_session_hash, execution_spec_id, execution_spec_digest,
                    image_digest, argv_json, argv_digest, container_id, gate_pid,
                    state, created_at, updated_at, provisioning_reservation_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          'authorized', ?, ?, ?)
            """, (
                intent_id, task_id, row["version"], worker_id, worker_session_hash,
                parent_worker_id, parent_session_hash, row["owner_id"], row["request_digest"],
                approval_session_hash if requires_approval else None,
                execution_spec_id, execution_spec_digest, image_digest, argv_json,
                argv_digest, container_id, gate_pid, now, now, reservation_id,
            ))
            if reservation_id is not None:
                updated_reservation = db.execute(
                    "UPDATE execution_provisioning_reservations SET state='converted', updated_at=? "
                    "WHERE reservation_id=? AND state='provisioning'",
                    (now, reservation_id),
                )
                if updated_reservation.rowcount != 1:
                    raise WorkflowConflict("provisioning reservation changed during conversion.")
            return {
                "intent_id": intent_id, "task_id": task_id,
                "state": "authorized", "created_at": now,
                "container_id": container_id, "gate_pid": gate_pid,
                "argv_digest": argv_digest, "image_digest": image_digest,
                "execution_spec_digest": execution_spec_digest,
            }

    def get_execution_release_intent(self, intent_id: str) -> dict[str, Any] | None:
        """Return a release intent and its ordered lifecycle evidence."""
        if type(intent_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", intent_id):
            raise ValueError("intent_id must be a 64-character lowercase hex token.")
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM execution_release_intents WHERE intent_id=?",
                (intent_id,),
            ).fetchone()
            if row is None:
                return None
            result = dict(row)
            result["argv"] = json.loads(result.pop("argv_json"))
            result["events"] = [
                {
                    "sequence": event["sequence"],
                    "from_state": event["from_state"],
                    "to_state": event["to_state"],
                    "actor": event["actor"],
                    "evidence": json.loads(event["evidence_json"]),
                    "created_at": event["created_at"],
                }
                for event in db.execute(
                    "SELECT sequence, from_state, to_state, actor, evidence_json, created_at "
                    "FROM execution_release_intent_events WHERE intent_id=? ORDER BY sequence",
                    (intent_id,),
                ).fetchall()
            ]
            return result

    def transition_execution_release_intent(
        self, intent_id: str, *, expected_state: str, to_state: str,
        evidence: dict[str, Any], actor: str = "trusted-execution-supervisor",
        cleanup_verified: bool = False,
    ) -> dict[str, Any]:
        """CAS a release-intent lifecycle transition and append evidence atomically.

        This records supervisor observations; it does not perform delivery,
        inspect Docker, terminate a process, or independently verify evidence.
        """
        if type(intent_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", intent_id):
            raise ValueError("intent_id must be a 64-character lowercase hex token.")
        transitions = {
            "authorized": {"delivering", "reconciliation_required"},
            "delivering": {"released", "reconciliation_required"},
            "released": {"running", "reconciliation_required"},
            "running": {"terminal", "reconciliation_required"},
            "reconciliation_required": {"terminal"},
        }
        if type(expected_state) is not str or type(to_state) is not str:
            raise ValueError("intent states must be built-in strings.")
        if to_state not in transitions.get(expected_state, set()):
            raise WorkflowTransitionError("invalid execution release intent transition.")
        if type(actor) is not str or not actor.strip() or len(actor) > 100 or chr(0) in actor:
            raise ValueError("actor must be non-empty bounded text.")
        try:
            actor.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("actor must contain valid UTF-8 text.") from exc
        if type(evidence) is not dict:
            raise ValueError("transition evidence must be a built-in object.")
        evidence_json = _bounded_json(evidence, 8 * 1024, "release intent evidence")
        if type(cleanup_verified) is not bool:
            raise ValueError("cleanup_verified must be a boolean.")
        if expected_state == "delivering" and to_state == "released" and (
            evidence.get("delivery_acknowledged") is not True
            or evidence.get("exec_observed") is not True
        ):
            raise WorkflowTransitionError(
                "released state requires delivery acknowledgement and observed exec transition."
            )
        if expected_state == "released" and to_state == "running" and (
            evidence.get("monitor_started") is not True
        ):
            raise WorkflowTransitionError("running state requires monitoring-start evidence.")
        if expected_state == "running" and to_state == "terminal" and (
            cleanup_verified is not True or evidence.get("daemon_absent") is not True
            or evidence.get("result_recorded") is not True
        ):
            raise WorkflowTransitionError(
                "terminal state requires recorded result and verified daemon absence."
            )
        if expected_state == "reconciliation_required" and (
            to_state != "terminal" or cleanup_verified is not True
            or evidence.get("daemon_absent") is not True
        ):
            raise WorkflowTransitionError(
                "reconciliation requires explicit verified daemon absence evidence."
            )
        failure_code = evidence.get("failure_code")
        if failure_code is not None and (
            type(failure_code) is not str or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", failure_code)
        ):
            raise ValueError("failure_code must be a bounded lowercase identifier.")
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT task_id, state FROM execution_release_intents WHERE intent_id=?",
                (intent_id,),
            ).fetchone()
            if row is None:
                raise KeyError("execution release intent not found.")
            if row["state"] != expected_state:
                raise WorkflowConflict("execution release intent state changed; reload before transitioning.")
            updated = db.execute(
                "UPDATE execution_release_intents SET state=?, updated_at=?, failure_code=? "
                "WHERE intent_id=? AND state=?",
                (
                    to_state, now,
                    failure_code if to_state == "reconciliation_required" else None,
                    intent_id, expected_state,
                ),
            )
            if updated.rowcount != 1:
                raise WorkflowConflict("execution release intent changed concurrently.")
            sequence = db.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 "
                "FROM execution_release_intent_events WHERE intent_id=?",
                (intent_id,),
            ).fetchone()[0]
            db.execute(
                "INSERT INTO execution_release_intent_events "
                "(intent_id, sequence, from_state, to_state, actor, evidence_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (intent_id, sequence, expected_state, to_state, actor.strip(), evidence_json, now),
            )
            return {
                "intent_id": intent_id, "task_id": row["task_id"],
                "state": to_state, "sequence": sequence, "updated_at": now,
            }

    def finalize_reconciled_execution_intent(
        self, intent_id: str, *, evidence: dict[str, Any],
        actor: str = "trusted-execution-supervisor",
    ) -> dict[str, Any]:
        """Atomically close a reconciled intent and interrupt its still-running task.

        The caller must independently establish exact-ID daemon absence before
        supplying this evidence. This method persists that assertion; it does
        not contact Docker or verify the daemon itself.
        """
        if type(intent_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", intent_id):
            raise ValueError("intent_id must be a 64-character lowercase hex token.")
        if type(actor) is not str or not actor.strip() or len(actor) > 100 or chr(0) in actor:
            raise ValueError("actor must be non-empty bounded text.")
        try:
            actor.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("actor must contain valid UTF-8 text.") from exc
        if type(evidence) is not dict:
            raise ValueError("reconciliation evidence must be a built-in object.")
        if (
            evidence.get("daemon_absent") is not True
            or evidence.get("cleanup_verified") is not True
            or evidence.get("cleanup_method") != "exact_container_id"
        ):
            raise WorkflowTransitionError(
                "reconciliation requires verified absence after exact container-ID cleanup."
            )
        evidence_json = _bounded_json(evidence, 8 * 1024, "release intent reconciliation evidence")
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            intent = db.execute(
                "SELECT task_id, state FROM execution_release_intents WHERE intent_id=?",
                (intent_id,),
            ).fetchone()
            if intent is None:
                raise KeyError("execution release intent not found.")
            if intent["state"] != "reconciliation_required":
                raise WorkflowConflict("execution release intent is not awaiting reconciliation.")
            task = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (intent["task_id"],),
            ).fetchone()
            if task is None:
                raise WorkflowConflict("reconciliation task record is missing.")
            if task["state"] != "running":
                raise WorkflowConflict("reconciliation requires the task to remain running.")
            self._append_task_event_in_transaction(
                db, intent["task_id"], kind="task.interrupted",
                actor_id=actor.strip(),
                payload={
                    "reason": "execution_reconciled_after_ambiguous_release",
                    "release_intent_id": intent_id,
                    "daemon_absent": True,
                    "cleanup_method": "exact_container_id",
                },
                expected_version=task["version"], now=now,
            )
            updated_task = db.execute(
                "UPDATE workflow_runs SET state='interrupted', error_code='execution_reconciled', "
                "updated_at=?, version=version+1, lease_owner=NULL, lease_expires_at=NULL, "
                "lease_session_hash=NULL WHERE run_id=? AND version=? AND state='running'",
                (now, intent["task_id"], task["version"] + 1),
            )
            if updated_task.rowcount != 1:
                raise WorkflowConflict("task changed while finalizing execution reconciliation.")
            updated_intent = db.execute(
                "UPDATE execution_release_intents SET state='terminal', updated_at=?, "
                "failure_code='reconciled_ambiguous_release' "
                "WHERE intent_id=? AND state='reconciliation_required'",
                (now, intent_id),
            )
            if updated_intent.rowcount != 1:
                raise WorkflowConflict("execution release intent changed during reconciliation.")
            sequence = db.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 "
                "FROM execution_release_intent_events WHERE intent_id=?",
                (intent_id,),
            ).fetchone()[0]
            db.execute(
                "INSERT INTO execution_release_intent_events "
                "(intent_id, sequence, from_state, to_state, actor, evidence_json, created_at) "
                "VALUES (?, ?, 'reconciliation_required', 'terminal', ?, ?, ?)",
                (intent_id, sequence, actor.strip(), evidence_json, now),
            )
            return {
                "intent_id": intent_id, "task_id": intent["task_id"],
                "state": "terminal", "task_state": "interrupted",
                "sequence": sequence, "updated_at": now,
            }

    def list_reconciliation_required_execution_intents(self, *, limit: int = 100) -> list[dict[str, Any]]:
        """List unresolved intents for an operator/supervisor recovery process."""
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer between 1 and 500.")
        with self._connect() as db:
            rows = db.execute(
                "SELECT intent_id, task_id, state, container_id, gate_pid, "
                "created_at, updated_at, failure_code "
                "FROM execution_release_intents WHERE state='reconciliation_required' "
                "ORDER BY updated_at ASC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(row) for row in rows]

    def execution_approval_is_active(self, run_id: str) -> bool:
        """Fail closed when a required approval is absent, stale, or session-revoked.

        This is a point-in-time check for cancellation/supervisor boundaries; it
        does not replace the atomic approval check performed by claim_next().
        """
        _validated_run_identifier(run_id)
        with self._connect() as db:
            row = db.execute(
                "SELECT definition_json, agent_execution_spec_id, request_digest, "
                "approved_by, approved_at, approval_digest, approved_session_hash "
                "FROM workflow_runs WHERE run_id=?",
                (run_id,),
            ).fetchone()
            if row is None:
                return False
            try:
                definition = json.loads(row["definition_json"])
                if type(definition) is not list:
                    return False
                requires_approval = (
                    self._requires_approval(definition)
                    or self._spec_requires_approval(db, row["agent_execution_spec_id"])
                )
            except (TypeError, ValueError, json.JSONDecodeError):
                return False
            if not requires_approval:
                return True
            if not (
                row["approved_by"] and row["approved_at"]
                and row["approved_session_hash"]
                and row["approval_digest"] == row["request_digest"]
            ):
                return False
            if not self.require_active_approval_sessions:
                return True
            table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='auth_sessions'"
            ).fetchone()
            if table is None:
                return False
            now = datetime.now(timezone.utc).isoformat()
            return db.execute(
                "SELECT 1 FROM auth_sessions WHERE token_hash=? "
                "AND revoked_at IS NULL AND expires_at>?",
                (row["approved_session_hash"], now),
            ).fetchone() is not None

    def get_by_idempotency_key(
        self, idempotency_key: str, *, owner_id: str,
    ) -> WorkflowRun | None:
        """Fetch one idempotent run without exposing another owner's task metadata."""
        if (
            not isinstance(idempotency_key, str) or not idempotency_key.strip()
            or len(idempotency_key) > _MAX_KEY_CHARS or "\x00" in idempotency_key
        ):
            raise ValueError("idempotency_key must be bounded non-empty text.")
        owner_id = _validated_owner_id(owner_id, allow_none=False)
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM workflow_runs WHERE idempotency_key=? AND owner_id=?",
                (idempotency_key.strip(), owner_id.strip()),
            ).fetchone()
            return self._row(row) if row else None

    def get_owned(self, run_id: str, *, owner_id: str) -> WorkflowRun | None:
        """Fetch a task only when its persisted immutable owner matches."""
        _validated_run_identifier(run_id)
        owner_id = _validated_owner_id(owner_id, allow_none=False)
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=? AND owner_id=?",
                (run_id, owner_id.strip()),
            ).fetchone()
            return self._row(row) if row else None

    def list_owned_runs(
        self, *, owner_id: str, state: str | None = None, limit: int = 50,
    ) -> list[WorkflowRun]:
        """List only records belonging to one immutable owner; legacy rows are excluded."""
        owner_id = _validated_owner_id(owner_id, allow_none=False)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        if state is not None and state not in _STATES:
            raise ValueError("Unknown workflow state.")
        with self._connect() as db:
            if state is None:
                rows = db.execute(
                    "SELECT * FROM workflow_runs WHERE owner_id=? ORDER BY created_at DESC LIMIT ?",
                    (owner_id.strip(), limit),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM workflow_runs WHERE owner_id=? AND state=? ORDER BY created_at DESC LIMIT ?",
                    (owner_id.strip(), state, limit),
                ).fetchall()
            return [self._row(row) for row in rows]

    def list_runs(self, *, state: str | None = None, limit: int = 50) -> list[WorkflowRun]:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        if state is not None and state not in _STATES:
            raise ValueError("Unknown workflow state.")
        with self._connect() as db:
            if state is None:
                rows = db.execute(
                    "SELECT * FROM workflow_runs ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM workflow_runs WHERE state=? ORDER BY created_at DESC LIMIT ?",
                    (state, limit),
                ).fetchall()
            return [self._row(row) for row in rows]

    def list_queued_approved_by_session(
        self, session_hash: str, *, limit: int = 100,
        after: tuple[str, str] | None = None,
    ) -> list[WorkflowRun]:
        """Page queued tasks approved by one exact session without exposing other tasks."""
        if type(session_hash) is not str or len(session_hash) != 64 or any(
            char not in "0123456789abcdef" for char in session_hash
        ):
            raise ValueError("session_hash must be a lowercase SHA-256 digest.")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        if after is not None and (
            type(after) is not tuple or len(after) != 2
            or type(after[0]) is not str or not after[0] or len(after[0]) > 64
            or type(after[1]) is not str or not after[1].strip()
            or len(after[1]) > 200 or chr(0) in after[0] or chr(0) in after[1]
        ):
            raise ValueError("after must be a bounded (created_at, run_id) cursor.")
        if after is not None:
            for field, value in zip(("created_at", "run_id"), after):
                try:
                    value.encode("utf-8", errors="strict")
                except UnicodeEncodeError as exc:
                    raise ValueError(f"cursor {field} must contain valid UTF-8 text.") from exc
        with self._connect() as db:
            if after is None:
                rows = db.execute(
                    "SELECT * FROM workflow_runs WHERE state='queued' "
                    "AND approved_session_hash=? AND approved_by IS NOT NULL "
                    "ORDER BY created_at, run_id LIMIT ?",
                    (session_hash, limit),
                ).fetchall()
            else:
                rows = db.execute(
                    "SELECT * FROM workflow_runs WHERE state='queued' "
                    "AND approved_session_hash=? AND approved_by IS NOT NULL "
                    "AND (created_at>? OR (created_at=? AND run_id>?)) "
                    "ORDER BY created_at, run_id LIMIT ?",
                    (session_hash, after[0], after[0], after[1], limit),
                ).fetchall()
            return [self._row(row) for row in rows]

    def transition(
        self,
        run_id: str,
        *,
        expected_version: int,
        to_state: str,
        result: dict[str, Any] | list[Any] | None = None,
        error_code: str | None = None,
        lease_owner: str | None = None,
        lease_seconds: int = 60,
    ) -> WorkflowRun:
        _validated_run_identifier(run_id)
        if type(to_state) is not str or to_state not in _STATES:
            raise ValueError("Unknown workflow state.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        if error_code is not None and (
            type(error_code) is not str or not error_code or len(error_code) > 100
            or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for ch in error_code)
        ):
            raise ValueError("error_code must be a bounded machine-readable code.")
        result_json = None if result is None else _bounded_json(result, _MAX_RESULT_BYTES, "result")
        if to_state == "running":
            if (
                type(lease_owner) is not str or not lease_owner.strip()
                or len(lease_owner) > 200 or chr(0) in lease_owner
            ):
                raise ValueError("running state requires a lease_owner.")
            try:
                lease_owner.encode("utf-8", errors="strict")
            except UnicodeEncodeError as exc:
                raise ValueError("lease_owner must contain valid UTF-8 text.") from exc
        else:
            lease_owner = None

        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        lease_expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat() if to_state == "running" else None
        with self._connect() as db:
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError("workflow run not found.")
            current = self._row(row)
            if current.version != expected_version:
                raise WorkflowConflict("workflow run version changed; reload before updating.")
            if to_state == "running" and db.execute(
                "SELECT 1 FROM automation_workers WHERE worker_id=? AND status='active'",
                (lease_owner.strip(),),
            ).fetchone() is not None:
                raise WorkflowTransitionError(
                    "registered workers must claim tasks through the session-fenced claim API."
                )
            if current.state == "running" and to_state in {
                "succeeded", "failed", "cancelled", "interrupted",
            } and (
                row["lease_session_hash"] is not None
                or (
                    row["lease_owner"] is not None
                    and db.execute(
                        "SELECT 1 FROM automation_workers WHERE worker_id=? AND status='active'",
                        (row["lease_owner"],),
                    ).fetchone() is not None
                )
            ):
                raise WorkflowTransitionError(
                    "registered worker tasks require a session-fenced terminal transition."
                )
            if to_state == "running" and (
                self._requires_approval(current.definition)
                or self._spec_requires_approval(db, row["agent_execution_spec_id"])
            ):
                if not (
                    row["approved_by"] and row["approved_at"]
                    and row["approved_session_hash"]
                    and row["approval_digest"] == row["request_digest"]
                ):
                    raise WorkflowTransitionError("workflow requires explicit approval before execution.")
            if to_state not in _TRANSITIONS[current.state]:
                raise WorkflowTransitionError(f"transition {current.state!r} -> {to_state!r} is not allowed.")
            attempts = current.attempts + (1 if to_state == "running" else 0)
            updated = db.execute("""
                UPDATE workflow_runs SET state=?, result_json=?, error_code=?,
                    updated_at=?, version=version+1, attempts=?, lease_owner=?,
                    lease_expires_at=?, lease_session_hash=NULL
                WHERE run_id=? AND version=?
            """, (
                to_state, result_json, error_code, now, attempts, lease_owner,
                lease_expires, run_id, expected_version
            ))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow run changed concurrently.")
            return self._row(db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone())

    def mark_expired_running_as_interrupted(self, *, now: datetime | None = None, limit: int = 50) -> list[WorkflowRun]:
        """Mark expired leases interrupted; never automatically replay side effects."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        current_time = now or datetime.now(timezone.utc)
        if current_time.tzinfo is None:
            raise ValueError("now must be timezone-aware.")
        cutoff = current_time.astimezone(timezone.utc).isoformat()
        changed: list[WorkflowRun] = []
        with self._connect() as db:
            rows = db.execute("""
                SELECT * FROM workflow_runs
                WHERE state='running' AND lease_expires_at IS NOT NULL
                    AND lease_expires_at <= ?
                ORDER BY lease_expires_at LIMIT ?
            """, (cutoff, limit)).fetchall()
            for row in rows:
                updated = db.execute("""
                    UPDATE workflow_runs SET state='interrupted', error_code='lease_expired',
                        updated_at=?, version=version+1, lease_owner=NULL, lease_expires_at=NULL, lease_session_hash=NULL
                    WHERE run_id=? AND version=? AND state='running'
                """, (cutoff, row["run_id"], row["version"]))
                if updated.rowcount == 1:
                    changed_row = db.execute(
                        "SELECT * FROM workflow_runs WHERE run_id=?", (row["run_id"],)
                    ).fetchone()
                    changed.append(self._row(changed_row))
        return changed


    @staticmethod
    def _append_task_event_in_transaction(
        db: sqlite3.Connection, task_id: str, *, kind: str, actor_id: str,
        payload: dict[str, Any], expected_version: int, now: str,
    ):
        """Insert one event and advance its task version inside the caller's transaction."""
        from automation.task_runtime import TaskEvent, _EVENT_KINDS
        _validated_run_identifier(task_id, "task_id")
        if type(kind) is not str or kind not in _EVENT_KINDS:
            raise ValueError("Unknown task event kind.")
        if type(actor_id) is not str or not actor_id.strip() or len(actor_id) > 200 or chr(0) in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        try:
            actor_id.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("actor_id must contain valid UTF-8 text.") from exc
        if type(payload) is not dict:
            raise ValueError("task event payload must be a built-in object.")
        payload_json = _bounded_json(payload, 8 * 1024, "task event payload")
        row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (task_id,)).fetchone()
        if row is None:
            raise KeyError("task not found.")
        if row["version"] != expected_version:
            raise WorkflowConflict("task version changed; reload before appending an event.")
        if row["state"] in _TERMINAL:
            expected_terminal_event = {
                "succeeded": "task.completed", "failed": "task.failed",
                "cancelled": "task.cancelled", "interrupted": "task.interrupted",
                "blocked": "task.blocked",
            }.get(row["state"])
            if kind != expected_terminal_event:
                raise WorkflowTransitionError("cannot append events to a terminal task.")
            prior_terminal = db.execute(
                "SELECT 1 FROM task_events WHERE task_id=? AND kind IN "
                "('task.completed', 'task.failed', 'task.cancelled', 'task.interrupted', 'task.blocked') LIMIT 1",
                (task_id,),
            ).fetchone()
            if prior_terminal:
                raise WorkflowTransitionError("terminal event has already been recorded.")
        updated = db.execute(
            "UPDATE workflow_runs SET updated_at=?, version=version+1 WHERE run_id=? AND version=?",
            (now, task_id, expected_version),
        )
        if updated.rowcount != 1:
            raise WorkflowConflict("task changed concurrently.")
        sequence = db.execute(
            "SELECT COALESCE(MAX(sequence), 0) + 1 FROM task_events WHERE task_id=?",
            (task_id,),
        ).fetchone()[0]
        cursor = db.execute(
            "INSERT INTO task_events(task_id, sequence, kind, actor_id, payload_json, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (task_id, sequence, kind, actor_id.strip(), payload_json, now),
        )
        return TaskEvent(cursor.lastrowid, task_id, sequence, kind, actor_id.strip(),
                         json.loads(payload_json), now)

    def approve_with_event(
        self, run_id: str, *, actor_id: str, session_id: str, expected_version: int,
    ) -> WorkflowRun:
        """Commit session approval and its audit event as one SQLite transaction."""
        if type(run_id) is not str or not run_id.strip() or len(run_id) > 200 or chr(0) in run_id:
            raise ValueError("run_id must be non-empty bounded text.")
        if type(actor_id) is not str or not actor_id.strip() or len(actor_id) > 200 or chr(0) in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        if type(session_id) is not str or not session_id.strip() or len(session_id) > 512 or chr(0) in session_id:
            raise ValueError("session_id must be non-empty bounded text.")
        try:
            run_id.encode("utf-8", errors="strict")
            actor_id.encode("utf-8", errors="strict")
            session_id.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("approval identifiers must contain valid UTF-8 text.") from exc
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        session_hash = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError("workflow run not found.")
            if row["version"] != expected_version:
                raise WorkflowConflict("workflow run version changed; reload before approving.")
            if row["state"] != "queued":
                raise WorkflowTransitionError("only queued workflows can be approved.")
            updated = db.execute("""
                UPDATE workflow_runs SET approved_by=?, approved_at=?,
                    approval_digest=request_digest, approved_session_hash=?,
                    updated_at=?, version=version+1
                WHERE run_id=? AND version=? AND state='queued'
            """, (actor_id.strip(), now, session_hash, now, run_id, expected_version))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow run changed concurrently.")
            self._append_task_event_in_transaction(
                db, run_id, kind="task.approved", actor_id=actor_id,
                payload={"state_version": expected_version + 1},
                expected_version=expected_version + 1, now=now,
            )
            return self._row(db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone())

    def recover_expired_with_events(
        self, *, actor_id: str, limit: int = 50, now: datetime | None = None,
    ) -> list[WorkflowRun]:
        """Atomically interrupt expired leases and append their audit events.

        Expiry is inclusive: a lease is no longer valid when its expiration
        timestamp is equal to the transaction's UTC cutoff.
        """
        if type(actor_id) is not str or not actor_id.strip() or len(actor_id) > 200 or chr(0) in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        try:
            actor_id.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("actor_id must contain valid UTF-8 text.") from exc
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100.")
        if now is not None and type(now) is not datetime:
            raise ValueError("now must be a built-in datetime.")
        now_dt = now if now is not None else datetime.now(timezone.utc)
        if now_dt.tzinfo is None or now_dt.utcoffset() is None:
            raise ValueError("now must be timezone-aware.")
        cutoff = now_dt.astimezone(timezone.utc).isoformat()
        changed: list[WorkflowRun] = []
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                "SELECT * FROM workflow_runs WHERE state='running' "
                "AND lease_expires_at IS NOT NULL AND lease_expires_at <= ? "
                "ORDER BY lease_expires_at LIMIT ?",
                (cutoff, limit),
            ).fetchall()
            for row in rows:
                updated = db.execute(
                    "UPDATE workflow_runs SET state='interrupted', error_code='lease_expired', "
                    "updated_at=?, version=version+1, lease_owner=NULL, lease_expires_at=NULL, lease_session_hash=NULL "
                    "WHERE run_id=? AND version=? AND state='running' "
                    "AND lease_owner=? AND lease_expires_at=? AND lease_expires_at <= ?",
                    (
                        cutoff, row["run_id"], row["version"], row["lease_owner"],
                        row["lease_expires_at"], cutoff,
                    ),
                )
                if updated.rowcount != 1:
                    continue
                self._append_task_event_in_transaction(
                    db, row["run_id"], kind="task.interrupted", actor_id=actor_id,
                    payload={"state": "interrupted", "error_code": "lease_expired",
                             "automatic_replay": False, "state_version": row["version"] + 2},
                    expected_version=row["version"] + 1, now=cutoff,
                )
                changed_row = db.execute(
                    "SELECT * FROM workflow_runs WHERE run_id=?", (row["run_id"],)
                ).fetchone()
                changed.append(self._row(changed_row))
        return changed

    def transition_with_event(
        self, run_id: str, *, expected_version: int, to_state: str,
        event_kind: str, actor_id: str, event_payload: dict[str, Any],
        result: dict[str, Any] | list[Any] | None = None,
        error_code: str | None = None,
        expected_lease_owner: str | None = None,
        expected_worker_session: tuple[str, str] | None = None,
    ) -> WorkflowRun:
        """Commit a state transition and its audit event atomically."""
        if type(run_id) is not str or not run_id.strip() or len(run_id) > 200 or chr(0) in run_id:
            raise ValueError("run_id must be non-empty bounded text.")
        if type(actor_id) is not str or not actor_id.strip() or len(actor_id) > 200 or chr(0) in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        try:
            run_id.encode("utf-8", errors="strict")
            actor_id.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("transition identifiers must contain valid UTF-8 text.") from exc
        if type(event_kind) is not str:
            raise ValueError("event_kind must be built-in text.")
        if type(to_state) is not str or to_state not in _STATES:
            raise ValueError("Unknown workflow state.")
        terminal_events = {
            "succeeded": "task.completed", "failed": "task.failed",
            "cancelled": "task.cancelled", "interrupted": "task.interrupted",
            "blocked": "task.blocked",
        }
        expected_event = terminal_events.get(to_state)
        if (expected_event is not None and event_kind != expected_event) or (
            expected_event is None and event_kind in terminal_events.values()
        ):
            raise ValueError("event_kind must match the resulting terminal state.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        if error_code is not None and (
            type(error_code) is not str or not error_code or len(error_code) > 100
            or any(ch not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-" for ch in error_code)
        ):
            raise ValueError("error_code must be a bounded machine-readable code.")
        result_json = None if result is None else _bounded_json(result, _MAX_RESULT_BYTES, "result")
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)).fetchone()
            if row is None:
                raise KeyError("workflow run not found.")
            current = self._row(row)
            if current.version != expected_version:
                raise WorkflowConflict("workflow run version changed; reload before updating.")
            if expected_worker_session is not None and expected_lease_owner is None:
                raise ValueError("expected_worker_session requires expected_lease_owner.")
            if expected_lease_owner is not None:
                if (
                    type(expected_lease_owner) is not str
                    or not expected_lease_owner.strip()
                    or len(expected_lease_owner) > 200
                    or chr(0) in expected_lease_owner
                ):
                    raise ValueError("expected_lease_owner must be non-empty bounded text.")
                try:
                    expected_lease_owner.encode("utf-8", errors="strict")
                except UnicodeEncodeError as exc:
                    raise ValueError("expected_lease_owner must contain valid UTF-8 text.") from exc
                if (
                    row["state"] != "running"
                    or row["lease_owner"] != expected_lease_owner.strip()
                    or not row["lease_expires_at"]
                    or row["lease_expires_at"] <= now
                ):
                    raise WorkflowConflict("active worker lease is required for this transition.")
                if row["lease_session_hash"] is not None:
                    if (
                        type(expected_worker_session) is not tuple
                        or len(expected_worker_session) != 2
                        or type(expected_worker_session[0]) is not str
                        or expected_worker_session[0] != expected_lease_owner.strip()
                        or type(expected_worker_session[1]) is not str
                    ):
                        raise WorkflowConflict("the exact worker session that claimed this task is required.")
                    session_worker_id, session_token = expected_worker_session
                    if (
                        type(session_token) is not str or not session_token
                        or len(session_token) > 256 or chr(0) in session_token
                    ):
                        raise ValueError("worker session token must be bounded non-empty text.")
                    try:
                        session_token.encode("utf-8", errors="strict")
                    except UnicodeEncodeError as exc:
                        raise ValueError("worker session token must contain valid UTF-8 text.") from exc
                    session_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
                    if session_hash != row["lease_session_hash"]:
                        raise WorkflowConflict("worker session does not own this task lease.")
                    active_session = db.execute(
                        "SELECT metadata_json FROM automation_workers "
                        "WHERE worker_id=? AND session_hash=? AND status='active'",
                        (session_worker_id, session_hash),
                    ).fetchone()
                    if active_session is None:
                        raise WorkflowConflict("worker registry session is no longer current or active.")
                    if not _worker_session_is_fresh(db, session_worker_id, session_hash, now):
                        raise WorkflowConflict("worker registry session heartbeat is stale.")
                    try:
                        session_metadata = json.loads(active_session["metadata_json"])
                    except (TypeError, ValueError):
                        raise WorkflowConflict("worker registry metadata is invalid.")
                    if session_metadata.get("role") == "specialist_pool_child":
                        parent_id = session_metadata.get("parent_worker_id")
                        parent_hash = session_metadata.get("parent_session_hash")
                        if (
                            not isinstance(parent_id, str) or not parent_id
                            or not isinstance(parent_hash, str)
                            or not re.fullmatch(r"[0-9a-f]{64}", parent_hash)
                            or not _parent_worker_session_is_fresh(db, parent_id, parent_hash, now)
                        ):
                            raise WorkflowConflict("worker parent session is no longer current or active.")
                else:
                    if expected_worker_session is not None:
                        raise WorkflowConflict("task lease was not claimed by a registered worker session.")
                    if db.execute(
                        "SELECT 1 FROM automation_workers WHERE worker_id=? AND status='active'",
                        (expected_lease_owner.strip(),),
                    ).fetchone() is not None:
                        raise WorkflowConflict("registered workers must present the session that claimed this task.")
            if to_state == "running" and (
                self._requires_approval(current.definition)
                or self._spec_requires_approval(db, row["agent_execution_spec_id"])
            ):
                if not (row["approved_by"] and row["approved_at"] and row["approved_session_hash"]
                        and row["approval_digest"] == row["request_digest"]):
                    raise WorkflowTransitionError("workflow requires explicit approval before execution.")
            if to_state not in _TRANSITIONS[current.state]:
                raise WorkflowTransitionError(f"transition {current.state!r} -> {to_state!r} is not allowed.")
            updated = db.execute("""
                UPDATE workflow_runs SET state=?, result_json=?, error_code=?,
                    updated_at=?, version=version+1, lease_owner=NULL, lease_expires_at=NULL, lease_session_hash=NULL
                WHERE run_id=? AND version=?
            """, (to_state, result_json, error_code, now, run_id, expected_version))
            if updated.rowcount != 1:
                raise WorkflowConflict("workflow run changed concurrently.")
            self._append_task_event_in_transaction(
                db, run_id, kind=event_kind, actor_id=actor_id,
                payload=event_payload, expected_version=expected_version + 1, now=now,
            )
            return self._row(db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (run_id,)
            ).fetchone())

    def append_task_event(
        self, task_id: str, *, kind: str, actor_id: str,
        payload: dict[str, Any], expected_version: int,
        expected_lease_owner: str | None = None,
        expected_worker_session: tuple[str, str] | None = None,
    ):
        """Atomically append a bounded task event under the exact worker lease."""
        from automation.task_runtime import TaskEvent, _EVENT_KINDS
        _validated_run_identifier(task_id, "task_id")
        if type(kind) is not str or kind not in _EVENT_KINDS:
            raise ValueError("Unknown task event kind.")
        if type(actor_id) is not str or not actor_id.strip() or len(actor_id) > 200 or chr(0) in actor_id:
            raise ValueError("actor_id must be non-empty bounded text.")
        try:
            actor_id.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("actor_id must contain valid UTF-8 text.") from exc
        if type(payload) is not dict:
            raise ValueError("task event payload must be a built-in object.")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be a non-negative integer.")
        lease_bound_kinds = {
            "task.progress", "task.artifact", "task.sandbox.started",
            "task.sandbox.completed", "task.sandbox.cancelled", "task.sandbox.failed",
        }
        if kind in lease_bound_kinds and expected_lease_owner is None:
            raise ValueError("worker lifecycle events require an expected lease owner.")
        payload_json = _bounded_json(payload, 8 * 1024, "task event payload")
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM workflow_runs WHERE run_id=?", (task_id,)).fetchone()
            if row is None:
                raise KeyError("task not found.")
            if row["version"] != expected_version:
                raise WorkflowConflict("task version changed; reload before appending an event.")
            if expected_lease_owner is not None:
                if (
                    type(expected_lease_owner) is not str
                    or not expected_lease_owner.strip()
                    or len(expected_lease_owner) > 200
                    or chr(0) in expected_lease_owner
                ):
                    raise ValueError("expected_lease_owner must be non-empty bounded text.")
                try:
                    expected_lease_owner.encode("utf-8", errors="strict")
                except UnicodeEncodeError as exc:
                    raise ValueError("expected_lease_owner must contain valid UTF-8 text.") from exc
                if row["state"] != "running" or row["lease_owner"] != expected_lease_owner.strip():
                    raise WorkflowConflict("task lease is no longer owned by this worker.")
                if not row["lease_expires_at"] or row["lease_expires_at"] <= now:
                    raise WorkflowConflict("task lease expired before lifecycle event was recorded.")
                if row["lease_session_hash"] is not None:
                    if (
                        type(expected_worker_session) is not tuple
                        or len(expected_worker_session) != 2
                        or type(expected_worker_session[0]) is not str
                        or expected_worker_session[0] != expected_lease_owner.strip()
                        or type(expected_worker_session[1]) is not str
                    ):
                        raise WorkflowConflict("the exact worker session that claimed this task is required.")
                    session_worker_id, session_token = expected_worker_session
                    if not session_token or len(session_token) > 256 or chr(0) in session_token:
                        raise ValueError("worker session token must be bounded non-empty text.")
                    try:
                        session_token.encode("utf-8", errors="strict")
                    except UnicodeEncodeError as exc:
                        raise ValueError("worker session token must contain valid UTF-8 text.") from exc
                    session_hash = hashlib.sha256(session_token.encode("utf-8")).hexdigest()
                    if session_hash != row["lease_session_hash"]:
                        raise WorkflowConflict("worker session does not own this task lease.")
                    active_session = db.execute(
                        "SELECT metadata_json FROM automation_workers "
                        "WHERE worker_id=? AND session_hash=? AND status='active'",
                        (session_worker_id, session_hash),
                    ).fetchone()
                    if active_session is None:
                        raise WorkflowConflict("worker registry session is no longer current or active.")
                    try:
                        session_metadata = json.loads(active_session["metadata_json"])
                    except (TypeError, ValueError):
                        raise WorkflowConflict("worker registry metadata is invalid.")
                    if session_metadata.get("role") == "specialist_pool_child":
                        parent_id = session_metadata.get("parent_worker_id")
                        parent_hash = session_metadata.get("parent_session_hash")
                        if (
                            not isinstance(parent_id, str) or not parent_id
                            or not isinstance(parent_hash, str)
                            or not re.fullmatch(r"[0-9a-f]{64}", parent_hash)
                            or not _parent_worker_session_is_fresh(db, parent_id, parent_hash, now)
                        ):
                            raise WorkflowConflict("worker parent session is no longer current or active.")
                else:
                    if expected_worker_session is not None:
                        raise WorkflowConflict("task lease was not claimed by a registered worker session.")
                    if db.execute(
                        "SELECT 1 FROM automation_workers WHERE worker_id=? AND status='active'",
                        (expected_lease_owner.strip(),),
                    ).fetchone() is not None:
                        raise WorkflowConflict("registered workers must present the session that claimed this task.")
            elif expected_worker_session is not None:
                raise ValueError("expected_worker_session requires expected_lease_owner.")
            if row["state"] in _TERMINAL:
                expected_terminal_event = {
                    "succeeded": "task.completed",
                    "failed": "task.failed",
                    "cancelled": "task.cancelled",
                    "interrupted": "task.interrupted",
                }.get(row["state"])
                if kind != expected_terminal_event:
                    raise WorkflowTransitionError("cannot append events to a terminal task.")
                prior_terminal = db.execute(
                    "SELECT 1 FROM task_events WHERE task_id=? AND kind IN "
                    "('task.completed', 'task.failed', 'task.cancelled', 'task.interrupted') LIMIT 1",
                    (task_id,),
                ).fetchone()
                if prior_terminal:
                    raise WorkflowTransitionError("terminal event has already been recorded.")
            updated = db.execute(
                "UPDATE workflow_runs SET updated_at=?, version=version+1 WHERE run_id=? AND version=?",
                (now, task_id, expected_version),
            )
            if updated.rowcount != 1:
                raise WorkflowConflict("task changed concurrently.")
            sequence = db.execute(
                "SELECT COALESCE(MAX(sequence), 0) + 1 FROM task_events WHERE task_id=?",
                (task_id,),
            ).fetchone()[0]
            cursor = db.execute(
                "INSERT INTO task_events(task_id, sequence, kind, actor_id, payload_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (task_id, sequence, kind, actor_id.strip(), payload_json, now),
            )
            return TaskEvent(cursor.lastrowid, task_id, sequence, kind, actor_id.strip(),
                             json.loads(payload_json), now)

    def list_recent_task_events(self, task_id: str, *, limit: int = 100):
        """Read the newest bounded event page in chronological order."""
        from automation.task_runtime import TaskEvent
        if not isinstance(task_id, str) or not task_id:
            raise ValueError("task_id must be non-empty text.")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer from 1 to 500.")
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM task_events WHERE task_id=? ORDER BY sequence DESC LIMIT ?",
                (task_id, limit),
            ).fetchall()
            rows = list(reversed(rows))
            return [TaskEvent(row["event_id"], row["task_id"], row["sequence"], row["kind"],
                              row["actor_id"], json.loads(row["payload_json"]), row["created_at"])
                    for row in rows]

    def list_task_events(self, task_id: str, *, after_sequence: int = 0, limit: int = 100):
        from automation.task_runtime import TaskEvent
        if not isinstance(task_id, str) or not task_id:
            raise ValueError("task_id must be non-empty text.")
        if type(after_sequence) is not int or after_sequence < 0:
            raise ValueError("after_sequence must be a non-negative integer.")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer from 1 to 500.")
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM task_events WHERE task_id=? AND sequence>? ORDER BY sequence LIMIT ?",
                (task_id, after_sequence, limit),
            ).fetchall()
            return [TaskEvent(row["event_id"], row["task_id"], row["sequence"], row["kind"],
                              row["actor_id"], json.loads(row["payload_json"]), row["created_at"])
                    for row in rows]

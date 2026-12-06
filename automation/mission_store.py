"""Canonical, owner-scoped mission aggregate on the workflow SQLite database.

This is the single durable authority for mission plans, subtask state, task
links, mission versions and active review decisions. It intentionally shares
the WorkflowRunStore database file rather than creating a competing database.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

from automation.workflow_store import WorkflowRunStore

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")
_TASK_ID = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MAX_PLAN_BYTES = 128 * 1024
_MAX_SUBTASKS = 200


class MissionError(RuntimeError):
    """Base mission persistence error."""


class MissionConflict(MissionError):
    """A mission version, decision, or idempotency key conflicted."""


@dataclass(frozen=True)
class MissionRecord:
    mission_id: str
    owner_id: str
    plan_id: str
    plan: dict[str, Any]
    version: int
    active_decision_digest: str | None
    status: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class MissionReconciliationReceipt:
    mission_id: str
    subtask_id: str
    expected_version: int
    new_version: int
    predecessor_decision_digest: str
    successor_decision_digest: str
    idempotency_key: str
    outcome: str
    applied: bool


class MissionStore:
    """Transactional mission aggregate backed by WorkflowRunStore's SQLite file."""

    def __init__(self, workflow_store: WorkflowRunStore, *, authorize: Callable[[str, str, str], bool]):
        if not isinstance(workflow_store, WorkflowRunStore):
            raise TypeError("workflow_store must be a WorkflowRunStore")
        if not callable(authorize):
            raise TypeError('an explicit mission authorization adapter is required')
        self.database_path = workflow_store.database_path
        self._workflow_store = workflow_store
        self._authorize = authorize
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS missions (
                    mission_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    plan_id TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version >= 1),
                    active_decision_digest TEXT,
                    status TEXT NOT NULL CHECK(status IN ('active','completed','cancelled')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_subtasks (
                    mission_id TEXT NOT NULL REFERENCES missions(mission_id),
                    subtask_id TEXT NOT NULL,
                    executor_agent_id TEXT NOT NULL,
                    dependencies_json TEXT NOT NULL,
                    acceptance_json TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('pending','running','succeeded','needs_work','cancelled')),
                    source_task_id TEXT,
                    PRIMARY KEY(mission_id, subtask_id)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_task_links (
                    task_id TEXT PRIMARY KEY REFERENCES workflow_runs(run_id),
                    mission_id TEXT NOT NULL,
                    subtask_id TEXT NOT NULL,
                    linked_at TEXT NOT NULL,
                    FOREIGN KEY(mission_id, subtask_id)
                        REFERENCES mission_subtasks(mission_id, subtask_id)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_reconciliations (
                    idempotency_key TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL,
                    plan_id TEXT NOT NULL,
                    subtask_id TEXT NOT NULL,
                    expected_version INTEGER NOT NULL,
                    predecessor_digest TEXT NOT NULL,
                    successor_digest TEXT NOT NULL,
                    outcome TEXT NOT NULL CHECK(outcome IN ('verified','failed')),
                    new_version INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                )
            """)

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

    def _require(self, actor_id: str, action: str, resource: str) -> None:
        actor = self._owner(actor_id)
        try:
            allowed = self._authorize(actor, action, resource)
        except Exception as exc:
            raise PermissionError('mission authorization is unavailable') from exc
        if allowed is not True:
            raise PermissionError('mission action is not authorized')

    @staticmethod
    def _id(value: str, field: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError(f"{field} must be a bounded identifier")
        return value

    @staticmethod
    def _owner(value: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
            raise ValueError("owner_id must be bounded non-empty text")
        return value.strip()

    @staticmethod
    def _digest(value: str, field: str) -> str:
        if not isinstance(value, str) or not _SHA256.fullmatch(value):
            raise ValueError(f"{field} must be a lowercase SHA-256 digest")
        return value

    @staticmethod
    def _plan(plan: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if not isinstance(plan, dict) or not isinstance(plan.get("subtasks"), list):
            raise ValueError("plan must be an object containing a subtasks array")
        if not 1 <= len(plan["subtasks"]) <= _MAX_SUBTASKS:
            raise ValueError("plan must contain 1-200 subtasks")
        normalized = []
        seen = set()
        for item in plan["subtasks"]:
            if not isinstance(item, dict):
                raise ValueError("each subtask must be an object")
            sid = MissionStore._id(item.get("subtask_id"), "subtask_id")
            executor = MissionStore._id(item.get("executor_agent_id"), "executor_agent_id")
            deps = item.get("dependencies", [])
            acceptance = item.get("acceptance_criteria", [])
            required_capabilities = item.get("required_capabilities", [])
            if sid in seen:
                raise ValueError("subtask IDs must be unique")
            if not isinstance(deps, list) or any(not isinstance(x, str) for x in deps):
                raise ValueError("subtask dependencies must be an array of IDs")
            if len(set(deps)) != len(deps) or sid in deps:
                raise ValueError("subtask dependencies must be unique and cannot be self-referential")
            if not isinstance(acceptance, list) or len(acceptance) > 50:
                raise ValueError("acceptance_criteria must be an array of at most 50 entries")
            for criterion in acceptance:
                if not isinstance(criterion, str) or not criterion.strip() or len(criterion) > 2000:
                    raise ValueError("acceptance criteria must be bounded non-empty strings")
            if (
                not isinstance(required_capabilities, list)
                or len(required_capabilities) > 32
                or any(not isinstance(value, str) or not _ID.fullmatch(value) for value in required_capabilities)
                or len(set(required_capabilities)) != len(required_capabilities)
            ):
                raise ValueError("required_capabilities must contain at most 32 unique bounded IDs")
            normalized_item = {
                "subtask_id": sid, "executor_agent_id": executor,
                "dependencies": sorted(deps), "acceptance_criteria": acceptance,
            }
            if "required_capabilities" in item:
                normalized_item["required_capabilities"] = sorted(required_capabilities)
            normalized.append(normalized_item)
            seen.add(sid)
        by_id = {x["subtask_id"]: x for x in normalized}
        for item in normalized:
            if any(dep not in by_id for dep in item["dependencies"]):
                raise ValueError("every dependency must reference a subtask in this mission")
        visiting, visited = set(), set()
        def visit(node):
            if node in visiting:
                raise ValueError("subtask dependency graph must be acyclic")
            if node in visited:
                return
            visiting.add(node)
            for dep in by_id[node]["dependencies"]:
                visit(dep)
            visiting.remove(node)
            visited.add(node)
        for sid in by_id:
            visit(sid)
        canonical = {"subtasks": sorted(normalized, key=lambda x: x["subtask_id"])}
        encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        if len(encoded.encode("utf-8")) > _MAX_PLAN_BYTES:
            raise ValueError("mission plan exceeds the 128 KiB limit")
        return canonical, normalized

    @staticmethod
    def _record(row: sqlite3.Row) -> MissionRecord:
        return MissionRecord(
            row["mission_id"], row["owner_id"], row["plan_id"], json.loads(row["plan_json"]),
            row["version"], row["active_decision_digest"], row["status"],
            row["created_at"], row["updated_at"],
        )

    def create(self, *, mission_id: str, plan_id: str, owner_id: str, plan: dict[str, Any],
               initial_decision_digest: str | None = None) -> MissionRecord:
        mid, pid, owner = self._id(mission_id, "mission_id"), self._id(plan_id, "plan_id"), self._owner(owner_id)
        if initial_decision_digest is not None:
            self._digest(initial_decision_digest, "initial_decision_digest")
        self._require(owner, 'mission:create', mid)
        canonical, subtasks = self._plan(plan)
        encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM missions WHERE mission_id=?", (mid,)).fetchone()
            if existing:
                if (existing["owner_id"] != owner or existing["plan_id"] != pid
                        or existing["plan_json"] != encoded
                        or existing["active_decision_digest"] != initial_decision_digest):
                    raise MissionConflict("mission ID already belongs to a different owner, plan, or initial decision")
                return self._record(existing)
            db.execute(
                "INSERT INTO missions VALUES (?, ?, ?, ?, 1, ?, 'active', ?, ?)",
                (mid, owner, pid, encoded, initial_decision_digest, now, now),
            )
            for item in subtasks:
                db.execute("""
                    INSERT INTO mission_subtasks(
                        mission_id, subtask_id, executor_agent_id, dependencies_json,
                        acceptance_json, state
                    ) VALUES (?, ?, ?, ?, ?, 'pending')
                """, (mid, item["subtask_id"], item["executor_agent_id"],
                      json.dumps(item["dependencies"]), json.dumps(item["acceptance_criteria"])))
            return self._record(db.execute("SELECT * FROM missions WHERE mission_id=?", (mid,)).fetchone())

    def get(self, *, mission_id: str, owner_id: str) -> MissionRecord:
        mid, owner = self._id(mission_id, "mission_id"), self._owner(owner_id)
        self._require(owner, "mission:read", mid)
        with self._connect() as db:
            row = db.execute("SELECT * FROM missions WHERE mission_id=? AND owner_id=?", (mid, owner)).fetchone()
            if row is None:
                raise KeyError("mission not found")
            return self._record(row)

    def list_task_links(self, *, mission_id: str, owner_id: str) -> tuple[dict[str, str], ...]:
        """Return bounded mission task linkage metadata after mission-read authorization."""
        mid, owner = self._id(mission_id, "mission_id"), self._owner(owner_id)
        self._require(owner, "mission:read", mid)
        with self._connect() as db:
            mission = db.execute(
                "SELECT owner_id FROM missions WHERE mission_id=?", (mid,)
            ).fetchone()
            if mission is None or mission["owner_id"] != owner:
                raise KeyError("mission not found")
            rows = db.execute("""
                SELECT s.subtask_id, s.executor_agent_id, l.task_id
                FROM mission_subtasks s
                JOIN mission_task_links l
                  ON l.mission_id=s.mission_id AND l.subtask_id=s.subtask_id
                WHERE s.mission_id=?
                ORDER BY s.subtask_id
                LIMIT 200
            """, (mid,)).fetchall()
        return tuple({
            "subtask_id": row["subtask_id"],
            "executor_agent_id": row["executor_agent_id"],
            "task_id": row["task_id"],
        } for row in rows)

    def list_subtasks(self, *, mission_id: str, owner_id: str) -> tuple[dict[str, Any], ...]:
        """Return bounded dependency and assignment state after mission-read authorization."""
        mid, owner = self._id(mission_id, "mission_id"), self._owner(owner_id)
        self._require(owner, "mission:read", mid)
        with self._connect() as db:
            mission = db.execute(
                "SELECT owner_id FROM missions WHERE mission_id=?", (mid,)
            ).fetchone()
            if mission is None or mission["owner_id"] != owner:
                raise KeyError("mission not found")
            rows = db.execute("""
                SELECT subtask_id,executor_agent_id,dependencies_json,
                       acceptance_json,state,source_task_id
                FROM mission_subtasks
                WHERE mission_id=? ORDER BY subtask_id LIMIT 200
            """, (mid,)).fetchall()
        return tuple({
            "subtask_id": row["subtask_id"],
            "executor_agent_id": row["executor_agent_id"],
            "dependencies": json.loads(row["dependencies_json"]),
            "acceptance_criteria": json.loads(row["acceptance_json"]),
            "state": row["state"],
            "source_task_id": row["source_task_id"],
        } for row in rows)

    def _claim_assigned_task(
        self, *, mission_id: str, owner_id: str, subtask_id: str,
        specialist_id: str, task_id: str, worker_id: str,
        lease_seconds: int = 60,
    ):
        """Atomically recheck mission assignment/dependencies and claim its task.

        TaskRuntime performs service-actor task authorization before calling this
        private store boundary. All mission and workflow predicates are then
        checked in one SQLite write transaction.
        """
        mid, owner = self._id(mission_id, "mission_id"), self._owner(owner_id)
        sid = self._id(subtask_id, "subtask_id")
        specialist = self._id(specialist_id, "specialist_id")
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise ValueError("task_id must be a workflow run identifier")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be bounded non-empty text")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 1 and 3600")
        self._require(owner, "mission:task:claim", mid)
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        lease_expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT m.owner_id AS mission_owner,m.status AS mission_status,
                       s.executor_agent_id,s.state AS subtask_state,
                       s.source_task_id,s.dependencies_json,l.task_id,
                       w.*
                FROM missions m
                JOIN mission_subtasks s
                  ON s.mission_id=m.mission_id AND s.subtask_id=?
                JOIN mission_task_links l
                  ON l.mission_id=m.mission_id AND l.subtask_id=s.subtask_id
                JOIN workflow_runs w ON w.run_id=l.task_id
                WHERE m.mission_id=? AND l.task_id=?
            """, (sid, mid, task_id)).fetchone()
            if (
                row is None or row["mission_owner"] != owner
                or row["mission_status"] != "active"
                or row["executor_agent_id"] != specialist
                or row["subtask_state"] != "running"
                or row["source_task_id"] != task_id
                or row["task_id"] != task_id
                or row["owner_id"] != owner
            ):
                raise MissionConflict("task is not the current owner-scoped specialist assignment")
            for dependency_id in json.loads(row["dependencies_json"]):
                dependency = db.execute(
                    "SELECT state FROM mission_subtasks WHERE mission_id=? AND subtask_id=?",
                    (mid, dependency_id),
                ).fetchone()
                if dependency is None or dependency["state"] != "succeeded":
                    raise MissionConflict("mission dependencies are no longer satisfied")
            if (
                row["state"] != "queued"
                or row["agent_execution_spec_id"] is not None
                or row["agent_execution_spec_sha256"] is not None
                or not row["workflow_name"].startswith(f"agent-{specialist}-")
            ):
                raise MissionConflict("specialist task is not eligible for this worker")
            definition = json.loads(row["definition_json"])
            if (
                len(definition) != 1 or definition[0].get("action") != "emit"
                or definition[0].get("requires_approval") is not True
            ):
                raise MissionConflict("specialist task definition is not approval-gated text output")
            if self._workflow_store._requires_approval(definition) and not (
                row["approved_by"] and row["approved_at"]
                and row["approved_session_hash"]
                and row["approval_digest"] == row["request_digest"]
            ):
                raise MissionConflict("specialist task approval is missing or stale")
            updated = db.execute("""
                UPDATE workflow_runs SET state='running',updated_at=?,
                    version=version+1,attempts=attempts+1,lease_owner=?,
                    lease_expires_at=?
                WHERE run_id=? AND version=? AND state='queued'
            """, (
                now, worker_id.strip(), lease_expires, task_id, row["version"],
            ))
            if updated.rowcount != 1:
                raise MissionConflict("specialist task was claimed concurrently")
            claimed = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (task_id,),
            ).fetchone()
            return self._workflow_store._row(claimed)

    def _claim_assigned_executable_task(
        self, *, mission_id: str, owner_id: str, subtask_id: str,
        specialist_id: str, task_id: str, worker_id: str,
        spec_validator: Callable[[str, str, tuple[str, ...]], tuple[bool, bool]],
        lease_seconds: int = 90,
    ):
        """Atomically validate a mission-bound executable task and grant its lease.

        The trusted validator checks the current registry object and canonical
        digest while this database's write transaction is held. Registry state
        is external to SQLite, so this is a point-in-time check, not a distributed
        transaction with the specialist registry.
        """
        mid, owner = self._id(mission_id, "mission_id"), self._owner(owner_id)
        sid = self._id(subtask_id, "subtask_id")
        specialist = self._id(specialist_id, "specialist_id")
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise ValueError("task_id must be a workflow run identifier")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 200 or "\x00" in worker_id:
            raise ValueError("worker_id must be bounded non-empty text")
        if not callable(spec_validator):
            raise ValueError("trusted execution spec validator is required")
        if type(lease_seconds) is not int or not 30 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 30 and 3600")
        self._require(owner, "mission:task:claim", mid)
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        lease_expires = (now_dt + timedelta(seconds=lease_seconds)).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT m.owner_id AS mission_owner,m.status AS mission_status,
                       m.plan_json,s.executor_agent_id,s.state AS subtask_state,
                       s.source_task_id,s.dependencies_json,l.task_id,w.*
                FROM missions m
                JOIN mission_subtasks s
                  ON s.mission_id=m.mission_id AND s.subtask_id=?
                JOIN mission_task_links l
                  ON l.mission_id=m.mission_id AND l.subtask_id=s.subtask_id
                JOIN workflow_runs w ON w.run_id=l.task_id
                WHERE m.mission_id=? AND l.task_id=?
            """, (sid, mid, task_id)).fetchone()
            if (
                row is None or row["mission_owner"] != owner
                or row["mission_status"] != "active"
                or row["executor_agent_id"] != specialist
                or row["subtask_state"] != "running"
                or row["source_task_id"] != task_id
                or row["task_id"] != task_id
                or row["owner_id"] != owner
            ):
                raise MissionConflict("task is not the current owner-scoped executable specialist assignment")
            for dependency_id in json.loads(row["dependencies_json"]):
                dependency = db.execute(
                    "SELECT state FROM mission_subtasks WHERE mission_id=? AND subtask_id=?",
                    (mid, dependency_id),
                ).fetchone()
                if dependency is None or dependency["state"] != "succeeded":
                    raise MissionConflict("mission dependencies are no longer satisfied")
            if (
                row["state"] != "queued"
                or not row["agent_execution_spec_id"]
                or not row["agent_execution_spec_sha256"]
                or not row["workflow_name"].startswith(f"agent-{specialist}-")
            ):
                raise MissionConflict("task is not an eligible mission-bound executable task")
            plan = json.loads(row["plan_json"])
            plan_item = next(
                (item for item in plan["subtasks"] if item["subtask_id"] == sid), None
            )
            if plan_item is None:
                raise MissionConflict("canonical mission subtask is unavailable")
            required = tuple(plan_item.get("required_capabilities", ()))
            try:
                validation = spec_validator(
                    row["agent_execution_spec_id"],
                    row["agent_execution_spec_sha256"],
                    required,
                )
            except Exception as exc:
                raise MissionConflict("trusted execution specification validation failed") from exc
            if (
                type(validation) is not tuple or len(validation) != 2
                or validation[0] is not True or type(validation[1]) is not bool
            ):
                raise MissionConflict("trusted execution specification is stale or lacks required capabilities")
            definition = json.loads(row["definition_json"])
            approval_required = validation[1] or self._workflow_store._requires_approval(definition)
            if approval_required and not (
                row["approved_by"] and row["approved_at"]
                and row["approved_session_hash"]
                and row["approval_digest"] == row["request_digest"]
            ):
                raise MissionConflict("executable task approval is missing or stale")
            updated = db.execute("""
                UPDATE workflow_runs SET state='running',updated_at=?,
                    version=version+1,attempts=attempts+1,lease_owner=?,
                    lease_expires_at=?
                WHERE run_id=? AND version=? AND state='queued'
                  AND owner_id=? AND agent_execution_spec_id=?
                  AND agent_execution_spec_sha256=?
            """, (
                now, worker_id.strip(), lease_expires, task_id, row["version"],
                owner, row["agent_execution_spec_id"],
                row["agent_execution_spec_sha256"],
            ))
            if updated.rowcount != 1:
                raise MissionConflict("executable mission task was claimed concurrently")
            claimed = db.execute(
                "SELECT * FROM workflow_runs WHERE run_id=?", (task_id,),
            ).fetchone()
            return self._workflow_store._row(claimed)

    def link_task(self, *, mission_id: str, owner_id: str, subtask_id: str, task_id: str) -> None:
        mid, owner = self._id(mission_id, "mission_id"), self._owner(owner_id)
        sid = self._id(subtask_id, "subtask_id")
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise ValueError("task_id must be a workflow run identifier")
        tid = task_id
        self._require(owner, "mission:task:link", mid)
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            mission = db.execute("SELECT owner_id,status FROM missions WHERE mission_id=?", (mid,)).fetchone()
            task = db.execute("SELECT owner_id FROM workflow_runs WHERE run_id=?", (tid,)).fetchone()
            subtask = db.execute("SELECT state FROM mission_subtasks WHERE mission_id=? AND subtask_id=?", (mid, sid)).fetchone()
            if mission is None or mission["owner_id"] != owner or mission["status"] != "active":
                raise PermissionError("mission is not available to this owner")
            if task is None or task["owner_id"] != owner:
                raise PermissionError("task is not owned by this mission owner")
            task_state = db.execute("SELECT state FROM workflow_runs WHERE run_id=?", (tid,)).fetchone()["state"]
            existing_link = db.execute(
                "SELECT mission_id, subtask_id FROM mission_task_links WHERE task_id=?",
                (tid,),
            ).fetchone()
            if existing_link is not None:
                # A retry after a committed link (including a lost response) is
                # a no-op only when the exact task/subtask binding is still current.
                current = db.execute(
                    "SELECT state, source_task_id FROM mission_subtasks WHERE mission_id=? AND subtask_id=?",
                    (mid, sid),
                ).fetchone()
                if (existing_link["mission_id"] == mid and existing_link["subtask_id"] == sid
                        and current is not None and current["source_task_id"] == tid
                        and current["state"] in ("running", "succeeded", "needs_work")):
                    return
                raise MissionConflict("task is already linked to a different or superseded mission subtask")
            if task_state != "queued":
                raise MissionConflict("only queued workflow tasks can be linked to a mission subtask")
            if subtask is None or subtask["state"] not in ("pending", "needs_work"):
                raise MissionConflict("subtask is not eligible for task linkage")
            dependencies = db.execute(
                "SELECT dependencies_json FROM mission_subtasks WHERE mission_id=? AND subtask_id=?",
                (mid, sid),
            ).fetchone()
            for dependency_id in json.loads(dependencies["dependencies_json"]):
                dependency = db.execute(
                    "SELECT state FROM mission_subtasks WHERE mission_id=? AND subtask_id=?",
                    (mid, dependency_id),
                ).fetchone()
                if dependency is None or dependency["state"] != "succeeded":
                    raise MissionConflict("subtask dependencies must be completed before task linkage")
            try:
                db.execute("INSERT INTO mission_task_links VALUES (?, ?, ?, ?)", (tid, mid, sid, now))
            except sqlite3.IntegrityError as exc:
                raise MissionConflict("task is already linked or mission linkage conflicts") from exc
            db.execute("UPDATE mission_subtasks SET state='running', source_task_id=? WHERE mission_id=? AND subtask_id=?",
                       (tid, mid, sid))
            db.execute("UPDATE missions SET version=version+1, updated_at=? WHERE mission_id=? AND owner_id=?",
                       (now, mid, owner))

    def mark_source_task_succeeded(self, *, owner_id: str, mission_id: str, subtask_id: str, task_id: str) -> None:
        """Reflect success only after the linked workflow task is durably succeeded."""
        owner = self._owner(owner_id)
        mid = self._id(mission_id, "mission_id")
        sid = self._id(subtask_id, "subtask_id")
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise ValueError("task_id must be a workflow run identifier")
        tid = task_id
        self._require(owner, "mission:task:complete", mid)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT m.owner_id, m.status, s.state, l.task_id,
                       w.owner_id AS task_owner, w.state AS task_state,
                       w.agent_execution_spec_id,
                       s.source_task_id AS current_source_task_id
                FROM missions m
                JOIN mission_subtasks s ON s.mission_id=m.mission_id AND s.subtask_id=?
                JOIN mission_task_links l ON l.mission_id=m.mission_id AND l.subtask_id=s.subtask_id
                JOIN workflow_runs w ON w.run_id=l.task_id
                WHERE m.mission_id=? AND l.task_id=?
            """, (sid, mid, tid)).fetchone()
            if row is None or row["owner_id"] != owner or row["task_owner"] != owner:
                raise PermissionError("mission task linkage is not available to this owner")
            if (row["status"] != "active" or row["task_id"] != tid
                    or row["current_source_task_id"] != tid or row["task_state"] != "succeeded"):
                raise MissionConflict("linked workflow task has not authoritatively succeeded")
            if row["agent_execution_spec_id"] is not None:
                evidence_event = db.execute("""
                    SELECT payload_json FROM task_events
                    WHERE task_id=? AND kind='task.evidence.registered'
                    ORDER BY sequence DESC LIMIT 1
                """, (tid,)).fetchone()
                if evidence_event is None:
                    raise MissionConflict("linked executable task has no registered durable evidence")
                try:
                    evidence_payload = json.loads(evidence_event["payload_json"])
                except (TypeError, ValueError) as exc:
                    raise MissionConflict("linked task evidence registration is malformed") from exc
                if (
                    not isinstance(evidence_payload, dict)
                    or not isinstance(evidence_payload.get("reference"), str)
                    or not re.fullmatch(r"[A-Za-z0-9_-]{32,64}", evidence_payload["reference"])
                    or not isinstance(evidence_payload.get("sha256"), str)
                    or not re.fullmatch(r"[0-9a-f]{64}", evidence_payload["sha256"])
                    or evidence_payload.get("media_type") not in {
                        "text/plain", "text/markdown", "application/json",
                    }
                    or type(evidence_payload.get("size_bytes")) is not int
                    or not 1 <= evidence_payload["size_bytes"] <= 2 * 1024 * 1024
                ):
                    raise MissionConflict("linked task evidence registration is invalid")
            if row["state"] not in ("running", "succeeded"):
                raise MissionConflict("subtask is not eligible to record source task success")
            if row["state"] == "running":
                now = datetime.now(timezone.utc).isoformat()
                db.execute("UPDATE mission_subtasks SET state='succeeded' WHERE mission_id=? AND subtask_id=?",
                           (mid, sid))
                db.execute("UPDATE missions SET version=version+1, updated_at=? WHERE mission_id=? AND owner_id=?",
                           (now, mid, owner))

    def reconcile_successor(self, *, owner_id: str, mission_id: str, plan_id: str, subtask_id: str,
                             expected_version: int, predecessor_decision_digest: str,
                             successor_decision_digest: str, idempotency_key: str,
                             outcome: str) -> MissionReconciliationReceipt:
        owner = self._owner(owner_id)
        mid, pid, sid = self._id(mission_id, "mission_id"), self._id(plan_id, "plan_id"), self._id(subtask_id, "subtask_id")
        self._require(owner, "mission:review:reconcile", mid)
        predecessor = self._digest(predecessor_decision_digest, "predecessor_decision_digest")
        successor = self._digest(successor_decision_digest, "successor_decision_digest")
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("expected_version must be a positive integer")
        if not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 200 or "\x00" in idempotency_key:
            raise ValueError("idempotency_key must be bounded non-empty text")
        if outcome not in ("verified", "failed"):
            raise ValueError("outcome must be verified or failed")
        import datetime
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            replay = db.execute(
                "SELECT r.* FROM mission_reconciliations r "
                "JOIN missions m ON m.mission_id=r.mission_id "
                "WHERE r.idempotency_key=? AND m.owner_id=?",
                (idempotency_key, owner),
            ).fetchone()
            if replay:
                expected = (mid, pid, sid, expected_version, predecessor, successor, outcome)
                actual = (replay["mission_id"], replay["plan_id"], replay["subtask_id"], replay["expected_version"],
                          replay["predecessor_digest"], replay["successor_digest"], replay["outcome"])
                if actual != expected:
                    raise MissionConflict("idempotency key was replayed with a different reconciliation payload")
                return MissionReconciliationReceipt(mid, sid, expected_version, replay["new_version"],
                    predecessor, successor, idempotency_key, outcome, False)
            # Keys are globally unique. Do not let an owner-scoped replay lookup
            # fall through to a raw UNIQUE constraint error when another owner
            # already used the key; expose only a generic conflict.
            key_exists = db.execute(
                "SELECT 1 FROM mission_reconciliations WHERE idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
            if key_exists is not None:
                raise MissionConflict("idempotency key is unavailable")
            mission = db.execute("SELECT * FROM missions WHERE mission_id=? AND owner_id=?", (mid, owner)).fetchone()
            subtask = db.execute("SELECT * FROM mission_subtasks WHERE mission_id=? AND subtask_id=?", (mid, sid)).fetchone()
            if mission is None or subtask is None:
                raise KeyError("mission or subtask not found")
            if mission["plan_id"] != pid:
                raise MissionConflict("plan does not belong to this mission")
            if mission["status"] != "active" or mission["version"] != expected_version:
                raise MissionConflict("mission status or version changed")
            if mission["active_decision_digest"] != predecessor:
                raise MissionConflict("predecessor decision is no longer the active mission decision")
            if subtask["state"] not in ("succeeded", "needs_work") or not subtask["source_task_id"]:
                raise MissionConflict("subtask has no eligible source execution")
            source_task = db.execute(
                "SELECT owner_id, state FROM workflow_runs WHERE run_id=?",
                (subtask["source_task_id"],),
            ).fetchone()
            if source_task is None or source_task["owner_id"] != owner or source_task["state"] != "succeeded":
                raise MissionConflict("source execution must be succeeded and owner-matched before review reconciliation")
            new_version = expected_version + 1
            changed = db.execute("""
                UPDATE missions SET active_decision_digest=?, version=?, updated_at=?
                WHERE mission_id=? AND owner_id=? AND version=? AND active_decision_digest=?
                  AND status='active'
            """, (successor, new_version, now, mid, owner, expected_version, predecessor))
            if changed.rowcount != 1:
                raise MissionConflict("mission changed concurrently")
            next_state = "succeeded" if outcome == "verified" else "needs_work"
            db.execute("UPDATE mission_subtasks SET state=? WHERE mission_id=? AND subtask_id=?",
                       (next_state, mid, sid))
            db.execute("""
                INSERT INTO mission_reconciliations(
                    idempotency_key, mission_id, plan_id, subtask_id, expected_version,
                    predecessor_digest, successor_digest, outcome, new_version, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (idempotency_key, mid, pid, sid, expected_version, predecessor, successor,
                  outcome, new_version, now))
            return MissionReconciliationReceipt(mid, sid, expected_version, new_version,
                predecessor, successor, idempotency_key, outcome, True)

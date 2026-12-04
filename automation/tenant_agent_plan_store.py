"""Tenant-owned durable plan journal for the adaptive delegation loop.

Plans are isolated by trusted tenant/principal context. This store persists
planning metadata only; it never grants task permissions, approves work, or
executes a worker. Task lifecycle remains in TenantWorkflowRunStore.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Callable, Iterable

from core.sqlite_file_security import prepare_private_sqlite_path
from automation.task_ownership import TaskOwnerContext
from automation.workflow_store import WorkflowConflict

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_TERMINAL = {"succeeded", "failed", "cancelled", "blocked"}


class TenantAgentPlanError(ValueError):
    """Invalid, conflicting, or unauthorized tenant plan operation."""


@dataclass(frozen=True, slots=True)
class TenantPlanSubtask:
    subtask_id: str
    description: str
    required_capabilities: tuple[str, ...]
    depends_on: tuple[str, ...]
    requires_approval: bool
    task_id: str | None
    status: str


@dataclass(frozen=True, slots=True)
class TenantAgentPlan:
    plan_id: str
    tenant_id: str
    owner_principal_id: str
    idempotency_key: str
    created_at: str
    version: int
    subtasks: tuple[TenantPlanSubtask, ...]


@dataclass(frozen=True, slots=True)
class TenantAgentPlanResult:
    plan_id: str
    tenant_id: str
    owner_principal_id: str
    result_json: str
    result_digest: str
    created_at: str


@dataclass(frozen=True, slots=True)
class TenantAgentVerificationReceipt:
    receipt_id: str
    tenant_id: str
    owner_principal_id: str
    plan_id: str
    subtask_id: str
    task_id: str
    task_version: int
    evaluator_id: str
    evaluator_version: str
    evidence_digest: str
    accepted: bool
    created_at: str


@dataclass(frozen=True, slots=True)
class TenantAgentPlanRevisionProposal:
    proposal_id: str
    plan_id: str
    tenant_id: str
    owner_principal_id: str
    expected_plan_version: int
    additions: tuple[dict, ...]
    additions_digest: str
    created_at: str


@dataclass(frozen=True, slots=True)
class TenantAgentCorrectionProposal:
    proposal_id: str
    tenant_id: str
    owner_principal_id: str
    plan_id: str
    subtask_id: str
    task_id: str
    task_version: int
    evaluator_id: str
    evaluator_version: str
    evidence_digest: str
    findings: tuple[str, ...]
    created_at: str


@dataclass(frozen=True, slots=True)
class TenantAgentRetryAttempt:
    plan_id: str
    tenant_id: str
    owner_principal_id: str
    subtask_id: str
    attempt_number: int
    previous_task_id: str
    replacement_task_id: str
    authorized_by: str
    created_at: str


class TenantAgentPlanStore:
    """Append-safe ownership boundary for durable delegation plan metadata."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        authorize: Callable[[str, str, str], bool],
        authorize_owner_session: Callable[[str, str, str, str], bool] | None = None,
        max_subtasks: int = 20,
        max_retry_attempts: int = 3,
        max_revision_proposals: int = 20,
    ) -> None:
        if not callable(authorize):
            raise TypeError("trusted authorization callback is required")
        if authorize_owner_session is not None and not callable(authorize_owner_session):
            raise TypeError("authorize_owner_session must be callable when configured")
        if type(max_subtasks) is not int or not 1 <= max_subtasks <= 20:
            raise ValueError("max_subtasks must be between 1 and 20")
        if type(max_retry_attempts) is not int or not 0 <= max_retry_attempts <= 10:
            raise ValueError("max_retry_attempts must be between 0 and 10")
        if type(max_revision_proposals) is not int or not 1 <= max_revision_proposals <= 100:
            raise ValueError("max_revision_proposals must be between 1 and 100")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.authorize = authorize
        self.authorize_owner_session = authorize_owner_session
        self._max_subtasks = max_subtasks
        self._max_retry_attempts = max_retry_attempts
        self._max_revision_proposals = max_revision_proposals
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tenant_agent_store_config (
                    config_key TEXT PRIMARY KEY,
                    config_value TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_store_config_no_update
                BEFORE UPDATE ON tenant_agent_store_config
                BEGIN SELECT RAISE(ABORT, 'tenant agent store policy is immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_store_config_no_delete
                BEFORE DELETE ON tenant_agent_store_config
                BEGIN SELECT RAISE(ABORT, 'tenant agent store policy is immutable'); END;
                CREATE TABLE IF NOT EXISTS tenant_agent_plans (
                    plan_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_digest TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(tenant_id, owner_principal_id, idempotency_key)
                );
                CREATE TABLE IF NOT EXISTS tenant_agent_plan_subtasks (
                    plan_id TEXT NOT NULL REFERENCES tenant_agent_plans(plan_id) ON DELETE CASCADE,
                    subtask_id TEXT NOT NULL,
                    description TEXT NOT NULL,
                    capabilities_json TEXT NOT NULL,
                    dependencies_json TEXT NOT NULL,
                    requires_approval INTEGER NOT NULL CHECK(requires_approval IN (0,1)),
                    task_id TEXT,
                    status TEXT NOT NULL CHECK(status IN (
                        'pending','queued','waiting_approval','running',
                        'succeeded','failed','cancelled','blocked'
                    )),
                    PRIMARY KEY(plan_id, subtask_id)
                );
                CREATE TABLE IF NOT EXISTS tenant_agent_verification_receipts (
                    receipt_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    plan_id TEXT NOT NULL REFERENCES tenant_agent_plans(plan_id) ON DELETE CASCADE,
                    subtask_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    task_version INTEGER NOT NULL CHECK(task_version >= 0),
                    evaluator_id TEXT NOT NULL,
                    evaluator_version TEXT NOT NULL,
                    evidence_digest TEXT NOT NULL,
                    accepted INTEGER NOT NULL CHECK(accepted IN (0,1)),
                    created_at TEXT NOT NULL,
                    UNIQUE(plan_id, subtask_id, task_id, task_version, evaluator_id, evaluator_version, evidence_digest),
                    FOREIGN KEY(plan_id, subtask_id) REFERENCES tenant_agent_plan_subtasks(plan_id, subtask_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS tenant_agent_revision_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    plan_id TEXT NOT NULL REFERENCES tenant_agent_plans(plan_id),
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    expected_plan_version INTEGER NOT NULL CHECK(expected_plan_version >= 0),
                    additions_json TEXT NOT NULL,
                    additions_digest TEXT NOT NULL CHECK(length(additions_digest)=64),
                    created_at TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_revision_proposal_no_update
                BEFORE UPDATE ON tenant_agent_revision_proposals
                BEGIN SELECT RAISE(ABORT, 'plan revision proposals are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_revision_proposal_no_delete
                BEFORE DELETE ON tenant_agent_revision_proposals
                BEGIN SELECT RAISE(ABORT, 'plan revision proposals are immutable'); END;
                CREATE TABLE IF NOT EXISTS tenant_agent_revision_approvals (
                    proposal_id TEXT PRIMARY KEY REFERENCES tenant_agent_revision_proposals(proposal_id),
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    approved_by TEXT NOT NULL,
                    session_digest TEXT NOT NULL,
                    approved_at TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_revision_approval_no_update
                BEFORE UPDATE ON tenant_agent_revision_approvals
                BEGIN SELECT RAISE(ABORT, 'plan revision approvals are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_revision_approval_no_delete
                BEFORE DELETE ON tenant_agent_revision_approvals
                BEGIN SELECT RAISE(ABORT, 'plan revision approvals are immutable'); END;
                CREATE TABLE IF NOT EXISTS tenant_agent_revision_applications (
                    proposal_id TEXT PRIMARY KEY REFERENCES tenant_agent_revision_proposals(proposal_id),
                    plan_id TEXT NOT NULL,
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    applied_plan_version INTEGER NOT NULL,
                    applied_at TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_revision_application_no_update
                BEFORE UPDATE ON tenant_agent_revision_applications
                BEGIN SELECT RAISE(ABORT, 'plan revision applications are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_revision_application_no_delete
                BEFORE DELETE ON tenant_agent_revision_applications
                BEGIN SELECT RAISE(ABORT, 'plan revision applications are immutable'); END;
                CREATE TABLE IF NOT EXISTS tenant_agent_correction_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    plan_id TEXT NOT NULL REFERENCES tenant_agent_plans(plan_id) ON DELETE CASCADE,
                    subtask_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    task_version INTEGER NOT NULL CHECK(task_version >= 0),
                    evaluator_id TEXT NOT NULL,
                    evaluator_version TEXT NOT NULL,
                    evidence_digest TEXT NOT NULL CHECK(length(evidence_digest)=64),
                    findings_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(tenant_id, owner_principal_id, plan_id, subtask_id,
                           task_id, task_version, evaluator_id, evaluator_version, evidence_digest),
                    FOREIGN KEY(plan_id, subtask_id) REFERENCES tenant_agent_plan_subtasks(plan_id, subtask_id)
                );
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_correction_proposal_no_update
                BEFORE UPDATE ON tenant_agent_correction_proposals
                BEGIN SELECT RAISE(ABORT, 'correction proposals are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_correction_proposal_no_delete
                BEFORE DELETE ON tenant_agent_correction_proposals
                BEGIN SELECT RAISE(ABORT, 'correction proposals are immutable'); END;
                CREATE TABLE IF NOT EXISTS tenant_agent_correction_approvals (
                    proposal_id TEXT PRIMARY KEY REFERENCES tenant_agent_correction_proposals(proposal_id),
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    approved_by TEXT NOT NULL,
                    session_digest TEXT NOT NULL,
                    approved_at TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_correction_approval_no_update
                BEFORE UPDATE ON tenant_agent_correction_approvals
                BEGIN SELECT RAISE(ABORT, 'correction approvals are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_correction_approval_no_delete
                BEFORE DELETE ON tenant_agent_correction_approvals
                BEGIN SELECT RAISE(ABORT, 'correction approvals are immutable'); END;
                CREATE TABLE IF NOT EXISTS tenant_agent_retry_attempts (
                    plan_id TEXT NOT NULL REFERENCES tenant_agent_plans(plan_id) ON DELETE CASCADE,
                    subtask_id TEXT NOT NULL,
                    attempt_number INTEGER NOT NULL CHECK(attempt_number >= 2),
                    previous_task_id TEXT NOT NULL,
                    replacement_task_id TEXT NOT NULL UNIQUE,
                    authorized_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(plan_id, subtask_id, attempt_number),
                    FOREIGN KEY(plan_id, subtask_id) REFERENCES tenant_agent_plan_subtasks(plan_id, subtask_id)
                );
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_retry_attempt_no_update
                BEFORE UPDATE ON tenant_agent_retry_attempts
                BEGIN SELECT RAISE(ABORT, 'retry attempt history is immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_retry_attempt_no_delete
                BEFORE DELETE ON tenant_agent_retry_attempts
                BEGIN SELECT RAISE(ABORT, 'retry attempt history is immutable'); END;
                CREATE TABLE IF NOT EXISTS tenant_agent_plan_results (
                    plan_id TEXT PRIMARY KEY REFERENCES tenant_agent_plans(plan_id) ON DELETE CASCADE,
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    result_digest TEXT NOT NULL CHECK(length(result_digest)=64),
                    created_at TEXT NOT NULL
                );
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_plan_result_no_update
                BEFORE UPDATE ON tenant_agent_plan_results
                BEGIN SELECT RAISE(ABORT, 'plan results are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_plan_result_no_delete
                BEFORE DELETE ON tenant_agent_plan_results
                BEGIN SELECT RAISE(ABORT, 'plan results are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_receipt_no_update
                BEFORE UPDATE ON tenant_agent_verification_receipts
                BEGIN SELECT RAISE(ABORT, 'verification receipts are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_receipt_no_delete
                BEFORE DELETE ON tenant_agent_verification_receipts
                BEGIN SELECT RAISE(ABORT, 'verification receipts are immutable'); END;
                CREATE INDEX IF NOT EXISTS idx_tenant_agent_plans_owner
                    ON tenant_agent_plans(tenant_id, owner_principal_id, created_at);
                CREATE TRIGGER IF NOT EXISTS trg_tenant_agent_plan_owner_immutable
                BEFORE UPDATE OF tenant_id, owner_principal_id ON tenant_agent_plans
                WHEN OLD.tenant_id IS NOT NEW.tenant_id
                  OR OLD.owner_principal_id IS NOT NEW.owner_principal_id
                BEGIN SELECT RAISE(ABORT, 'plan ownership is immutable'); END;
            """)
            configured_policies = {
                "max_subtasks": self.max_subtasks,
                "max_retry_attempts": self.max_retry_attempts,
                "max_revision_proposals": self.max_revision_proposals,
            }
            for policy_name, policy_value in configured_policies.items():
                db.execute(
                    "INSERT OR IGNORE INTO tenant_agent_store_config(config_key,config_value) VALUES(?,?)",
                    (policy_name, str(policy_value)),
                )
                configured = db.execute(
                    "SELECT config_value FROM tenant_agent_store_config WHERE config_key=?",
                    (policy_name,),
                ).fetchone()
                if configured is None or configured["config_value"] != str(policy_value):
                    raise ValueError(f"{policy_name} differs from the immutable database policy")

    @property
    def max_subtasks(self) -> int:
        return self._max_subtasks

    @property
    def max_retry_attempts(self) -> int:
        return self._max_retry_attempts

    @property
    def max_revision_proposals(self) -> int:
        return self._max_revision_proposals

    def _connect(self):
        self.database_path = prepare_private_sqlite_path(self.database_path)
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA synchronous=FULL")
        db.execute("PRAGMA foreign_keys=ON")
        return _PlanConnection(db)

    @staticmethod
    def _owner(owner: TaskOwnerContext) -> TaskOwnerContext:
        if type(owner) is not TaskOwnerContext:
            raise TypeError("trusted TaskOwnerContext is required")
        return owner

    def _allowed(self, actor_id: str, action: str, plan_id: str) -> bool:
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200:
            return False
        try:
            return self.authorize(actor_id.strip(), action, plan_id) is True
        except Exception:
            return False

    def _validate_specs(self, subtasks: Iterable[dict]) -> tuple[dict, ...]:
        if isinstance(subtasks, (str, bytes)):
            raise TenantAgentPlanError("subtasks must be structured specifications")
        try:
            items = tuple(subtasks)
        except TypeError as exc:
            raise TenantAgentPlanError("subtasks must be iterable") from exc
        if not 1 <= len(items) <= self.max_subtasks:
            raise TenantAgentPlanError("plan subtask count is outside configured bounds")
        ids: set[str] = set()
        normalized = []
        for item in items:
            if not isinstance(item, dict) or set(item) != {
                "subtask_id", "description", "required_capabilities",
                "depends_on", "requires_approval"
            }:
                raise TenantAgentPlanError("subtask fields do not match the plan contract")
            sid = item["subtask_id"]
            desc = item["description"]
            caps = item["required_capabilities"]
            deps = item["depends_on"]
            approval = item["requires_approval"]
            if not isinstance(sid, str) or not _ID.fullmatch(sid) or sid in ids:
                raise TenantAgentPlanError("subtask IDs must be unique bounded identifiers")
            ids.add(sid)
            if not isinstance(desc, str) or not desc.strip() or len(desc) > 2000 or "\x00" in desc:
                raise TenantAgentPlanError("subtask description is invalid")
            if not isinstance(caps, (list, tuple)) or not caps or len(caps) > 32:
                raise TenantAgentPlanError("each subtask requires bounded capabilities")
            if any(not isinstance(c, str) or not _ID.fullmatch(c) for c in caps) or len(set(caps)) != len(caps):
                raise TenantAgentPlanError("capabilities must be unique bounded identifiers")
            if not isinstance(deps, (list, tuple)) or len(deps) > self.max_subtasks:
                raise TenantAgentPlanError("dependencies must be a bounded sequence")
            if any(not isinstance(d, str) or not _ID.fullmatch(d) for d in deps) or len(set(deps)) != len(deps) or sid in deps:
                raise TenantAgentPlanError("dependencies must be unique valid identifiers")
            if approval is not True:
                raise TenantAgentPlanError("tenant delegated tasks must remain approval-gated")
            normalized.append({
                "subtask_id": sid, "description": desc.strip(),
                "required_capabilities": sorted(caps),
                "depends_on": sorted(deps),
                # Tenant plan creation cannot lower the approval boundary.
                "requires_approval": True,
            })
        for item in normalized:
            if any(dep not in ids for dep in item["depends_on"]):
                raise TenantAgentPlanError("plan references an unknown dependency")
        by_id = {item["subtask_id"]: item for item in normalized}
        visiting: set[str] = set()
        visited: set[str] = set()
        def visit(sid: str) -> None:
            if sid in visiting:
                raise TenantAgentPlanError("dependency graph contains a cycle")
            if sid in visited:
                return
            visiting.add(sid)
            for dep in by_id[sid]["depends_on"]:
                visit(dep)
            visiting.remove(sid)
            visited.add(sid)
        for sid in by_id:
            visit(sid)
        encoded = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > 24_000:
            raise TenantAgentPlanError("plan exceeds serialized size limit")
        return tuple(normalized)

    def validate_specs(self, subtasks: Iterable[dict]) -> tuple[dict, ...]:
        """Public, side-effect-free validation for trusted plan adapters."""
        return self._validate_specs(subtasks)

    def create(
        self, *, owner: TaskOwnerContext, actor_id: str,
        idempotency_key: str, subtasks: Iterable[dict],
        request_context_digest: str | None = None,
    ) -> TenantAgentPlan:
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:plan", ""):
            raise PermissionError("tenant plan creation is not authorized")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200 or "\x00" in idempotency_key:
            raise ValueError("idempotency_key must be bounded non-empty text")
        key = idempotency_key.strip()
        items = tuple(sorted(
            self._validate_specs(subtasks), key=lambda item: item["subtask_id"]
        ))
        canonical = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        if request_context_digest is not None and (
            not isinstance(request_context_digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", request_context_digest)
        ):
            raise ValueError("request_context_digest must be a lowercase SHA-256 digest")
        digest_input = canonical if request_context_digest is None else json.dumps(
            {"subtasks": items, "request_context_digest": request_context_digest},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        digest = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()
        plan_id = hashlib.sha256(
            ("yuki-tenant-plan\0" + owner.tenant_id + "\0" +
             owner.owner_principal_id + "\0" + key).encode("utf-8")
        ).hexdigest()[:32]
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            old = db.execute("""
                SELECT * FROM tenant_agent_plans
                WHERE tenant_id=? AND owner_principal_id=? AND idempotency_key=?
            """, (owner.tenant_id, owner.owner_principal_id, key)).fetchone()
            if old is not None:
                if old["request_digest"] != digest:
                    raise WorkflowConflict("tenant plan idempotency key conflicts with another request")
                return self._read(db, old["plan_id"])
            db.execute("""
                INSERT INTO tenant_agent_plans(
                    plan_id,tenant_id,owner_principal_id,idempotency_key,
                    request_digest,created_at,version
                ) VALUES(?,?,?,?,?,?,0)
            """, (plan_id, owner.tenant_id, owner.owner_principal_id, key, digest, now))
            for item in items:
                db.execute("""
                    INSERT INTO tenant_agent_plan_subtasks(
                        plan_id,subtask_id,description,capabilities_json,
                        dependencies_json,requires_approval,task_id,status
                    ) VALUES(?,?,?,?,?,?,NULL,'pending')
                """, (plan_id, item["subtask_id"], item["description"],
                      json.dumps(item["required_capabilities"]),
                      json.dumps(item["depends_on"]),
                      int(item["requires_approval"])))
            return self._read(db, plan_id)

    def get_by_idempotency_key(
        self, *, owner: TaskOwnerContext, actor_id: str,
        idempotency_key: str, request_context_digest: str,
    ) -> TenantAgentPlan | None:
        """Return an existing plan only when its original request digest matches.

        This supports safe retries of provider-backed goal decomposition: the
        caller can recover the durable plan before invoking a nondeterministic
        model a second time.
        """
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:plan", ""):
            raise PermissionError("tenant plan lookup is not authorized")
        if (
            not isinstance(idempotency_key, str) or not idempotency_key.strip()
            or len(idempotency_key) > 200 or "\x00" in idempotency_key
        ):
            raise ValueError("idempotency_key must be bounded non-empty text")
        if not isinstance(request_context_digest, str) or not re.fullmatch(
            r"[0-9a-f]{64}", request_context_digest
        ):
            raise ValueError("request_context_digest must be a lowercase SHA-256 digest")
        key = idempotency_key.strip()
        with self._connect() as db:
            row = db.execute("""
                SELECT * FROM tenant_agent_plans
                WHERE tenant_id=? AND owner_principal_id=? AND idempotency_key=?
            """, (owner.tenant_id, owner.owner_principal_id, key)).fetchone()
            if row is None:
                return None
            plan = self._read(db, row["plan_id"])
            items = self._validate_specs([{
                "subtask_id": item.subtask_id,
                "description": item.description,
                "required_capabilities": list(item.required_capabilities),
                "depends_on": list(item.depends_on),
                "requires_approval": item.requires_approval,
            } for item in plan.subtasks])
            digest_input = json.dumps(
                {"subtasks": items, "request_context_digest": request_context_digest},
                ensure_ascii=False, sort_keys=True, separators=(",", ":"),
            )
            expected_digest = hashlib.sha256(digest_input.encode("utf-8")).hexdigest()
            if row["request_digest"] != expected_digest:
                raise WorkflowConflict("tenant plan idempotency key conflicts with another request")
            return plan

    def list_plans(
        self, *, owner: TaskOwnerContext, actor_id: str, limit: int = 100,
    ) -> tuple[TenantAgentPlan, ...]:
        """List a bounded set of plans for exactly one tenant/principal."""
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:read", ""):
            raise PermissionError("tenant plan listing is not authorized")
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        with self._connect() as db:
            rows = db.execute("""
                SELECT plan_id FROM tenant_agent_plans
                WHERE tenant_id=? AND owner_principal_id=?
                ORDER BY created_at DESC, plan_id DESC LIMIT ?
            """, (owner.tenant_id, owner.owner_principal_id, limit + 1)).fetchall()
            if len(rows) > limit:
                raise ValueError("tenant plan registry exceeds the requested bound")
            return tuple(self._read(db, row["plan_id"]) for row in rows)

    def get(self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str) -> TenantAgentPlan:
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:read", plan_id):
            raise PermissionError("tenant plan read is not authorized")
        with self._connect() as db:
            row = db.execute("""
                SELECT plan_id FROM tenant_agent_plans
                WHERE plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if row is None:
                raise KeyError("plan not found")
            return self._read(db, plan_id)

    def set_task(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        subtask_id: str, task_id: str, status: str, expected_version: int,
    ) -> TenantAgentPlan:
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:dispatch", plan_id):
            raise PermissionError("tenant plan dispatch is not authorized")
        if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 200:
            raise ValueError("task_id must be bounded non-empty text")
        if status != "queued":
            raise ValueError("new tenant tasks must enter the plan in queued state")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be non-negative")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            plan = db.execute("""
                SELECT version FROM tenant_agent_plans
                WHERE plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if plan is None:
                raise KeyError("plan not found")
            if plan["version"] != expected_version:
                raise WorkflowConflict("plan version changed")
            row = db.execute("""
                SELECT task_id,status FROM tenant_agent_plan_subtasks
                WHERE plan_id=? AND subtask_id=?
            """, (plan_id, subtask_id)).fetchone()
            if row is None:
                raise KeyError("subtask not found")
            if row["task_id"] is not None and row["task_id"] != task_id:
                raise WorkflowConflict("subtask is already bound to another task")
            if row["status"] in _TERMINAL:
                raise WorkflowConflict("terminal subtask cannot be rebound")
            db.execute("""
                UPDATE tenant_agent_plan_subtasks SET task_id=?,status=?
                WHERE plan_id=? AND subtask_id=? AND task_id IS NULL
            """, (task_id, status, plan_id, subtask_id))
            db.execute("""
                UPDATE tenant_agent_plans SET version=version+1
                WHERE plan_id=? AND version=?
            """, (plan_id, expected_version))
            return self._read(db, plan_id)

    def update_status(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        subtask_id: str, status: str, expected_version: int,
    ) -> TenantAgentPlan:
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:reconcile", plan_id):
            raise PermissionError("tenant plan reconciliation is not authorized")
        if status not in {"pending", "queued", "waiting_approval", "running", "failed", "cancelled", "blocked"}:
            raise ValueError("subtask status is invalid; succeeded requires a verification receipt")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected_version must be non-negative")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            plan = db.execute("""
                SELECT version FROM tenant_agent_plans
                WHERE plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if plan is None:
                raise KeyError("plan not found")
            if plan["version"] != expected_version:
                raise WorkflowConflict("plan version changed")
            child = db.execute("""
                SELECT task_id,status FROM tenant_agent_plan_subtasks
                WHERE plan_id=? AND subtask_id=?
            """, (plan_id, subtask_id)).fetchone()
            if child is None:
                raise KeyError("subtask not found")
            allowed = {
                "pending": {"queued", "cancelled", "failed", "blocked"},
                "queued": {"waiting_approval", "running", "failed", "cancelled", "blocked"},
                "waiting_approval": {"queued", "cancelled", "failed", "blocked"},
                "running": {"failed", "cancelled"},
                "succeeded": set(), "failed": set(), "cancelled": set(), "blocked": set(),
            }
            if status != child["status"] and status not in allowed[child["status"]]:
                raise WorkflowConflict("invalid tenant plan subtask state transition")
            if status in {"running", "succeeded"} and child["task_id"] is None:
                raise WorkflowConflict("subtask must be bound to a tenant task before execution")
            db.execute("""
                UPDATE tenant_agent_plan_subtasks SET status=?
                WHERE plan_id=? AND subtask_id=? AND status=?
            """, (status, plan_id, subtask_id, child["status"]))
            bumped = db.execute(
                "UPDATE tenant_agent_plans SET version=version+1 WHERE plan_id=? AND version=?",
                (plan_id, expected_version),
            )
            if bumped.rowcount != 1:
                raise WorkflowConflict("plan version changed concurrently")
            return self._read(db, plan_id)

    def record_verification(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        subtask_id: str, task_id: str, task_version: int,
        evaluator_id: str, evaluator_version: str, evidence_digest: str,
        accepted: bool, expected_plan_version: int,
    ) -> tuple[TenantAgentPlan, TenantAgentVerificationReceipt]:
        """Persist an immutable evaluator receipt and verified state atomically."""
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:verify", plan_id):
            raise PermissionError("tenant plan verification is not authorized")
        for value, label, maximum in (
            (task_id, "task_id", 200),
            (evaluator_id, "evaluator_id", 200),
            (evaluator_version, "evaluator_version", 100),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
                raise ValueError(f"{label} must be bounded non-empty text")
        if type(task_version) is not int or task_version < 0:
            raise ValueError("task_version must be non-negative")
        if type(expected_plan_version) is not int or expected_plan_version < 0:
            raise ValueError("expected_plan_version must be non-negative")
        if not isinstance(evidence_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", evidence_digest):
            raise ValueError("evidence_digest must be a lowercase SHA-256 digest")
        if type(accepted) is not bool:
            raise ValueError("accepted must be a boolean decision")
        receipt_id = hashlib.sha256(json.dumps([
            owner.tenant_id, owner.owner_principal_id, plan_id, subtask_id,
            task_id, task_version, evaluator_id.strip(), evaluator_version.strip(),
            evidence_digest,
        ], separators=(",", ":")).encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM tenant_agent_verification_receipts WHERE receipt_id=? AND tenant_id=? AND owner_principal_id=?",
                (receipt_id, owner.tenant_id, owner.owner_principal_id),
            ).fetchone()
            if existing is not None:
                return self._read(db, plan_id), self._receipt(existing)
            plan = db.execute(
                "SELECT version FROM tenant_agent_plans WHERE plan_id=? AND tenant_id=? AND owner_principal_id=?",
                (plan_id, owner.tenant_id, owner.owner_principal_id),
            ).fetchone()
            if plan is None:
                raise KeyError("plan not found")
            if plan["version"] != expected_plan_version:
                raise WorkflowConflict("plan version changed before verification")
            child = db.execute(
                "SELECT task_id,status FROM tenant_agent_plan_subtasks WHERE plan_id=? AND subtask_id=?",
                (plan_id, subtask_id),
            ).fetchone()
            if child is None:
                raise KeyError("subtask not found")
            if child["task_id"] != task_id or child["status"] != "running":
                raise WorkflowConflict("only the bound running subtask can be evaluated")
            db.execute("""
                INSERT INTO tenant_agent_verification_receipts(
                    receipt_id,tenant_id,owner_principal_id,plan_id,subtask_id,
                    task_id,task_version,evaluator_id,evaluator_version,
                    evidence_digest,accepted,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                receipt_id, owner.tenant_id, owner.owner_principal_id, plan_id,
                subtask_id, task_id, task_version, evaluator_id.strip(),
                evaluator_version.strip(), evidence_digest, int(accepted), now,
            ))
            new_status = "succeeded" if accepted else "failed"
            updated = db.execute("""
                UPDATE tenant_agent_plan_subtasks SET status=?
                WHERE plan_id=? AND subtask_id=? AND task_id=? AND status='running'
            """, (new_status, plan_id, subtask_id, task_id))
            if updated.rowcount != 1:
                raise WorkflowConflict("subtask changed during verification")
            bumped = db.execute(
                "UPDATE tenant_agent_plans SET version=version+1 WHERE plan_id=? AND version=?",
                (plan_id, expected_plan_version),
            )
            if bumped.rowcount != 1:
                raise WorkflowConflict("plan version changed during verification")
            row = db.execute(
                "SELECT * FROM tenant_agent_verification_receipts WHERE receipt_id=?",
                (receipt_id,),
            ).fetchone()
            return self._read(db, plan_id), self._receipt(row)

    def get_accepted_verification_receipt(
        self, *, owner: TaskOwnerContext, actor_id: str,
        plan_id: str, subtask_id: str,
    ) -> TenantAgentVerificationReceipt | None:
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:read", plan_id):
            raise PermissionError("tenant verification receipt read is not authorized")
        with self._connect() as db:
            row = db.execute("""
                SELECT * FROM tenant_agent_verification_receipts
                WHERE tenant_id=? AND owner_principal_id=? AND plan_id=?
                  AND subtask_id=? AND accepted=1
                ORDER BY task_version DESC, created_at DESC
                LIMIT 1
            """, (owner.tenant_id, owner.owner_principal_id, plan_id, subtask_id)).fetchone()
            return self._receipt(row) if row is not None else None

    def get_latest_verification_receipt(
        self, *, owner: TaskOwnerContext, actor_id: str,
        plan_id: str, subtask_id: str,
    ) -> TenantAgentVerificationReceipt | None:
        """Return the latest immutable receipt, including a rejected evaluation."""
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:read", plan_id):
            raise PermissionError("tenant verification receipt read is not authorized")
        with self._connect() as db:
            row = db.execute("""
                SELECT * FROM tenant_agent_verification_receipts
                WHERE tenant_id=? AND owner_principal_id=? AND plan_id=?
                  AND subtask_id=?
                ORDER BY created_at DESC, rowid DESC
                LIMIT 1
            """, (owner.tenant_id, owner.owner_principal_id, plan_id, subtask_id)).fetchone()
            return self._receipt(row) if row is not None else None

    def create_plan_revision_proposal(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        expected_plan_version: int, additions: Iterable[dict],
    ) -> TenantAgentPlanRevisionProposal:
        """Propose append-only DAG additions without mutating the active plan."""
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:revise", plan_id):
            raise PermissionError("plan revision proposal is not authorized")
        if type(expected_plan_version) is not int or expected_plan_version < 0:
            raise ValueError("expected_plan_version must be non-negative")
        if isinstance(additions, (str, bytes)):
            raise TenantAgentPlanError("revision additions must be structured specifications")
        try:
            raw_additions = tuple(additions)
        except TypeError as exc:
            raise TenantAgentPlanError("revision additions must be iterable") from exc
        if not raw_additions:
            raise TenantAgentPlanError("revision must add at least one subtask")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            plan = db.execute("""
                SELECT version FROM tenant_agent_plans
                WHERE plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if plan is None:
                raise KeyError("plan not found")
            if plan["version"] != expected_plan_version:
                raise WorkflowConflict("plan version changed before revision proposal")
            finalized = db.execute("""
                SELECT 1 FROM tenant_agent_plan_results
                WHERE plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if finalized is not None:
                raise WorkflowConflict("a finalized plan cannot be revised")
            existing_rows = db.execute("""
                SELECT subtask_id,description,capabilities_json,dependencies_json,
                       requires_approval,status,task_id
                FROM tenant_agent_plan_subtasks WHERE plan_id=?
            """, (plan_id,)).fetchall()
            existing = [{
                "subtask_id": row["subtask_id"],
                "description": row["description"],
                "required_capabilities": json.loads(row["capabilities_json"]),
                "depends_on": json.loads(row["dependencies_json"]),
                "requires_approval": row["requires_approval"] == 1,
            } for row in existing_rows]
            existing_ids = {row["subtask_id"] for row in existing_rows}
            merged = self._validate_specs(existing + list(raw_additions))
            new_items = merged[len(existing):]
            successful_ids = {row["subtask_id"] for row in existing_rows if row["status"] == "succeeded"}
            for item in new_items:
                if any(dep in existing_ids and dep not in successful_ids for dep in item["depends_on"]):
                    raise WorkflowConflict("new work may depend only on already-succeeded existing subtasks")
            merged_by_id = {item["subtask_id"]: item for item in merged}
            if any(merged_by_id[item["subtask_id"]] != item for item in existing):
                raise WorkflowConflict("revision must preserve every existing subtask unchanged")
            additions_json = json.dumps(
                new_items, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            )
            digest = hashlib.sha256(additions_json.encode("utf-8")).hexdigest()
            proposal_id = hashlib.sha256(json.dumps([
                owner.tenant_id, owner.owner_principal_id, plan_id,
                expected_plan_version, digest,
            ], separators=(",", ":")).encode("utf-8")).hexdigest()
            existing_proposal = db.execute(
                """SELECT additions_json FROM tenant_agent_revision_proposals
                   WHERE proposal_id=? AND plan_id=? AND tenant_id=? AND owner_principal_id=?""",
                (proposal_id, plan_id, owner.tenant_id, owner.owner_principal_id),
            ).fetchone()
            if existing_proposal is None:
                proposal_count = db.execute(
                    """SELECT COUNT(*) AS total FROM tenant_agent_revision_proposals
                       WHERE plan_id=? AND tenant_id=? AND owner_principal_id=?""",
                    (plan_id, owner.tenant_id, owner.owner_principal_id),
                ).fetchone()["total"]
                if proposal_count >= self.max_revision_proposals:
                    raise TenantAgentPlanError("plan revision proposal budget exhausted")
            db.execute("""
                INSERT OR IGNORE INTO tenant_agent_revision_proposals(
                    proposal_id,plan_id,tenant_id,owner_principal_id,
                    expected_plan_version,additions_json,additions_digest,created_at
                ) VALUES(?,?,?,?,?,?,?,?)
            """, (
                proposal_id, plan_id, owner.tenant_id, owner.owner_principal_id,
                expected_plan_version, additions_json, digest, now,
            ))
            row = db.execute(
                "SELECT * FROM tenant_agent_revision_proposals WHERE proposal_id=?",
                (proposal_id,),
            ).fetchone()
            if row["additions_json"] != additions_json:
                raise WorkflowConflict("revision proposal identity conflicts with stored payload")
            return self._plan_revision_proposal(row)

    @staticmethod
    def _plan_revision_proposal(row) -> TenantAgentPlanRevisionProposal:
        return TenantAgentPlanRevisionProposal(
            row["proposal_id"], row["plan_id"], row["tenant_id"],
            row["owner_principal_id"], row["expected_plan_version"],
            tuple(json.loads(row["additions_json"])), row["additions_digest"],
            row["created_at"],
        )

    def list_plan_revision_proposals(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
    ) -> tuple[TenantAgentPlanRevisionProposal, ...]:
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:read", plan_id):
            raise PermissionError("plan revision read is not authorized")
        with self._connect() as db:
            rows = db.execute("""
                SELECT * FROM tenant_agent_revision_proposals
                WHERE plan_id=? AND tenant_id=? AND owner_principal_id=?
                ORDER BY created_at,proposal_id
            """, (plan_id, owner.tenant_id, owner.owner_principal_id)).fetchall()
            return tuple(self._plan_revision_proposal(row) for row in rows)

    def approve_plan_revision(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        proposal_id: str, session_id: str,
    ) -> TenantAgentPlanRevisionProposal:
        owner = self._owner(owner)
        if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 256 or "\x00" in session_id:
            raise ValueError("authenticated session_id is required")
        if actor_id != owner.owner_principal_id or not self._allowed(actor_id, "agent:revision:approve", plan_id):
            raise PermissionError("only the authorized plan owner may approve a plan revision")
        try:
            session_authorized = (
                self.authorize_owner_session is not None
                and self.authorize_owner_session(
                    actor_id, session_id, "agent:revision:approve", plan_id
                ) is True
            )
        except Exception:
            session_authorized = False
        if not session_authorized:
            raise PermissionError("trusted owner-session authorization is required")
        session_digest = hashlib.sha256(session_id.strip().encode("utf-8")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM tenant_agent_revision_proposals
                WHERE proposal_id=? AND plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (proposal_id, plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if row is None:
                raise KeyError("plan revision proposal not found")
            db.execute("""
                INSERT OR IGNORE INTO tenant_agent_revision_approvals(
                    proposal_id,tenant_id,owner_principal_id,approved_by,session_digest,approved_at
                ) VALUES(?,?,?,?,?,?)
            """, (
                proposal_id, owner.tenant_id, owner.owner_principal_id,
                actor_id, session_digest, datetime.now(timezone.utc).isoformat(),
            ))
            approval = db.execute("""
                SELECT session_digest FROM tenant_agent_revision_approvals WHERE proposal_id=?
            """, (proposal_id,)).fetchone()
            if approval["session_digest"] != session_digest:
                raise WorkflowConflict("revision proposal was already approved from a different session")
            return self._plan_revision_proposal(row)

    def apply_approved_plan_revision(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        proposal_id: str,
    ) -> TenantAgentPlan:
        """Atomically append owner-approved nodes; never mutate existing nodes."""
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:dispatch", plan_id):
            raise PermissionError("approved plan revision application is not authorized")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            applied = db.execute("""
                SELECT * FROM tenant_agent_revision_applications
                WHERE proposal_id=? AND plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (proposal_id, plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if applied is not None:
                return self._read(db, plan_id)
            proposal = db.execute("""
                SELECT * FROM tenant_agent_revision_proposals
                WHERE proposal_id=? AND plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (proposal_id, plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if proposal is None:
                raise KeyError("plan revision proposal not found")
            approval = db.execute("""
                SELECT 1 FROM tenant_agent_revision_approvals
                WHERE proposal_id=? AND tenant_id=? AND owner_principal_id=?
            """, (proposal_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if approval is None:
                raise PermissionError("plan revision requires owner approval")
            plan = db.execute("""
                SELECT version FROM tenant_agent_plans
                WHERE plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if plan is None:
                raise KeyError("plan not found")
            if plan["version"] != proposal["expected_plan_version"]:
                raise WorkflowConflict("plan changed after revision approval; create a fresh proposal")
            finalized = db.execute("""
                SELECT 1 FROM tenant_agent_plan_results
                WHERE plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if finalized is not None:
                raise WorkflowConflict("a finalized plan cannot be revised")
            additions = tuple(json.loads(proposal["additions_json"]))
            additions_canonical = json.dumps(
                additions, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            )
            if hashlib.sha256(additions_canonical.encode("utf-8")).hexdigest() != proposal["additions_digest"]:
                raise WorkflowConflict("stored plan revision digest is invalid")
            # Revalidate against the exact current graph before any mutation.
            existing_rows = db.execute("""
                SELECT subtask_id,description,capabilities_json,dependencies_json,
                       requires_approval,status
                FROM tenant_agent_plan_subtasks WHERE plan_id=?
            """, (plan_id,)).fetchall()
            existing = [{
                "subtask_id": row["subtask_id"], "description": row["description"],
                "required_capabilities": json.loads(row["capabilities_json"]),
                "depends_on": json.loads(row["dependencies_json"]),
                "requires_approval": row["requires_approval"] == 1,
            } for row in existing_rows]
            merged = self._validate_specs(existing + [dict(item) for item in additions])
            if len(merged) != len(existing) + len(additions):
                raise WorkflowConflict("revision graph validation failed")
            existing_ids = {row["subtask_id"] for row in existing_rows}
            successful_ids = {row["subtask_id"] for row in existing_rows if row["status"] == "succeeded"}
            if any(
                dep in existing_ids and dep not in successful_ids
                for item in additions for dep in item["depends_on"]
            ):
                raise WorkflowConflict("revision dependency is no longer verified")
            for item in additions:
                db.execute("""
                    INSERT INTO tenant_agent_plan_subtasks(
                        plan_id,subtask_id,description,capabilities_json,
                        dependencies_json,requires_approval,task_id,status
                    ) VALUES(?,?,?,?,?,?,NULL,'pending')
                """, (
                    plan_id, item["subtask_id"], item["description"],
                    json.dumps(item["required_capabilities"], separators=(",", ":")),
                    json.dumps(item["depends_on"], separators=(",", ":")), 1,
                ))
            bumped = db.execute("""
                UPDATE tenant_agent_plans SET version=version+1
                WHERE plan_id=? AND version=?
            """, (plan_id, proposal["expected_plan_version"]))
            if bumped.rowcount != 1:
                raise WorkflowConflict("plan changed while applying approved revision")
            new_version = proposal["expected_plan_version"] + 1
            db.execute("""
                INSERT INTO tenant_agent_revision_applications(
                    proposal_id,plan_id,tenant_id,owner_principal_id,applied_plan_version,applied_at
                ) VALUES(?,?,?,?,?,?)
            """, (
                proposal_id, plan_id, owner.tenant_id, owner.owner_principal_id,
                new_version, now,
            ))
            return self._read(db, plan_id)

    def record_correction_proposal(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        subtask_id: str, task_id: str, task_version: int,
        evaluator_id: str, evaluator_version: str, evidence_digest: str,
        findings: Iterable[str],
    ) -> TenantAgentCorrectionProposal:
        """Persist bounded evaluator findings against one exact rejected receipt."""
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:verify", plan_id):
            raise PermissionError("correction proposal creation is not authorized")
        if type(task_version) is not int or task_version < 0:
            raise ValueError("task_version must be non-negative")
        for value, label, maximum in (
            (subtask_id, "subtask_id", 128),
            (task_id, "task_id", 200),
            (evaluator_id, "evaluator_id", 200),
            (evaluator_version, "evaluator_version", 100),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
                raise ValueError(f"{label} is invalid")
        if not isinstance(evidence_digest, str) or not re.fullmatch(r"[0-9a-f]{64}", evidence_digest):
            raise ValueError("evidence_digest must be a SHA-256 digest")
        if isinstance(findings, (str, bytes)):
            raise ValueError("findings must be a bounded sequence of strings")
        if not isinstance(findings, (list, tuple)):
            raise ValueError("findings must be a bounded sequence of strings")
        if not 1 <= len(findings) <= 5 or any(
            not isinstance(item, str) or not item.strip()
            or len(item) > 1_000 or "\x00" in item
            for item in findings
        ):
            raise ValueError("correction findings must contain 1–5 bounded non-empty strings")
        normalized = tuple(item.strip() for item in findings)
        findings_json = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(findings_json.encode("utf-8")) > 4_000:
            raise ValueError("correction findings exceed the serialized size limit")
        proposal_id = hashlib.sha256(json.dumps([
            owner.tenant_id, owner.owner_principal_id, plan_id, subtask_id,
            task_id, task_version, evaluator_id.strip(), evaluator_version.strip(),
            evidence_digest, normalized,
        ], ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            receipt = db.execute("""
                SELECT accepted FROM tenant_agent_verification_receipts
                WHERE tenant_id=? AND owner_principal_id=? AND plan_id=?
                  AND subtask_id=? AND task_id=? AND task_version=?
                  AND evaluator_id=? AND evaluator_version=? AND evidence_digest=?
            """, (
                owner.tenant_id, owner.owner_principal_id, plan_id, subtask_id,
                task_id, task_version, evaluator_id.strip(), evaluator_version.strip(),
                evidence_digest,
            )).fetchone()
            if receipt is None or receipt["accepted"] != 0:
                raise WorkflowConflict("correction findings require an exact rejected verification receipt")
            existing = db.execute("""
                SELECT * FROM tenant_agent_correction_proposals
                WHERE tenant_id=? AND owner_principal_id=? AND plan_id=? AND subtask_id=?
                  AND task_id=? AND task_version=? AND evaluator_id=?
                  AND evaluator_version=? AND evidence_digest=?
            """, (
                owner.tenant_id, owner.owner_principal_id, plan_id, subtask_id,
                task_id, task_version, evaluator_id.strip(), evaluator_version.strip(),
                evidence_digest,
            )).fetchone()
            if existing is not None:
                if existing["findings_json"] != findings_json:
                    raise WorkflowConflict("evaluator findings changed without an evaluator version change")
                return self._correction_proposal(existing)
            db.execute("""
                INSERT INTO tenant_agent_correction_proposals(
                    proposal_id,tenant_id,owner_principal_id,plan_id,subtask_id,
                    task_id,task_version,evaluator_id,evaluator_version,
                    evidence_digest,findings_json,created_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                proposal_id, owner.tenant_id, owner.owner_principal_id, plan_id,
                subtask_id, task_id, task_version, evaluator_id.strip(),
                evaluator_version.strip(), evidence_digest, findings_json, now,
            ))
            row = db.execute(
                "SELECT * FROM tenant_agent_correction_proposals WHERE proposal_id=?",
                (proposal_id,),
            ).fetchone()
            return self._correction_proposal(row)

    @staticmethod
    def _correction_proposal(row) -> TenantAgentCorrectionProposal:
        return TenantAgentCorrectionProposal(
            row["proposal_id"], row["tenant_id"], row["owner_principal_id"],
            row["plan_id"], row["subtask_id"], row["task_id"], row["task_version"],
            row["evaluator_id"], row["evaluator_version"], row["evidence_digest"],
            tuple(json.loads(row["findings_json"])), row["created_at"],
        )

    def get_correction_proposal(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        proposal_id: str,
    ) -> TenantAgentCorrectionProposal:
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:read", plan_id):
            raise PermissionError("correction proposal read is not authorized")
        with self._connect() as db:
            row = db.execute("""
                SELECT * FROM tenant_agent_correction_proposals
                WHERE proposal_id=? AND plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (proposal_id, plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if row is None:
                raise KeyError("correction proposal not found")
            return self._correction_proposal(row)

    def list_correction_proposals(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        subtask_id: str,
    ) -> tuple[TenantAgentCorrectionProposal, ...]:
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:read", plan_id):
            raise PermissionError("correction proposal read is not authorized")
        with self._connect() as db:
            rows = db.execute("""
                SELECT * FROM tenant_agent_correction_proposals
                WHERE tenant_id=? AND owner_principal_id=? AND plan_id=? AND subtask_id=?
                ORDER BY created_at, proposal_id
            """, (owner.tenant_id, owner.owner_principal_id, plan_id, subtask_id)).fetchall()
            return tuple(self._correction_proposal(row) for row in rows)

    def approve_correction_proposal(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        proposal_id: str, session_id: str,
    ) -> TenantAgentCorrectionProposal:
        owner = self._owner(owner)
        if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 256 or "\x00" in session_id:
            raise ValueError("authenticated session_id is required")
        if actor_id != owner.owner_principal_id or not self._allowed(actor_id, "agent:correction:approve", plan_id):
            raise PermissionError("only the authorized plan owner may approve evaluator corrections")
        try:
            session_authorized = (
                self.authorize_owner_session is not None
                and self.authorize_owner_session(
                    actor_id, session_id, "agent:correction:approve", plan_id
                ) is True
            )
        except Exception:
            session_authorized = False
        if not session_authorized:
            raise PermissionError("trusted owner-session authorization is required")
        session_digest = hashlib.sha256(session_id.strip().encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            proposal = db.execute("""
                SELECT * FROM tenant_agent_correction_proposals
                WHERE proposal_id=? AND plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (proposal_id, plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if proposal is None:
                raise KeyError("correction proposal not found")
            db.execute("""
                INSERT OR IGNORE INTO tenant_agent_correction_approvals(
                    proposal_id,tenant_id,owner_principal_id,approved_by,session_digest,approved_at
                ) VALUES(?,?,?,?,?,?)
            """, (proposal_id, owner.tenant_id, owner.owner_principal_id, actor_id, session_digest, now))
            return self._correction_proposal(proposal)

    def get_approved_correction_proposal(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        proposal_id: str,
    ) -> TenantAgentCorrectionProposal:
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:read", plan_id):
            raise PermissionError("approved correction read is not authorized")
        with self._connect() as db:
            row = db.execute("""
                SELECT p.* FROM tenant_agent_correction_proposals p
                JOIN tenant_agent_correction_approvals a ON a.proposal_id=p.proposal_id
                WHERE p.proposal_id=? AND p.plan_id=? AND p.tenant_id=?
                  AND p.owner_principal_id=? AND a.tenant_id=? AND a.owner_principal_id=?
            """, (
                proposal_id, plan_id, owner.tenant_id, owner.owner_principal_id,
                owner.tenant_id, owner.owner_principal_id,
            )).fetchone()
            if row is None:
                raise PermissionError("correction proposal has not been owner-approved")
            return self._correction_proposal(row)

    def record_retry_attempt(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        subtask_id: str, previous_task_id: str, replacement_task_id: str,
        expected_plan_version: int,
    ) -> TenantAgentPlan:
        """Atomically bind an authorized fresh task and append immutable attempt history."""
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:retry", plan_id):
            raise PermissionError("tenant subtask retry is not authorized")
        for value, label in (
            (subtask_id, "subtask_id"),
            (previous_task_id, "previous_task_id"),
            (replacement_task_id, "replacement_task_id"),
        ):
            if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
                raise ValueError(f"{label} must be bounded non-empty text")
        if previous_task_id == replacement_task_id:
            raise ValueError("a retry must use a new task identity")
        if type(expected_plan_version) is not int or expected_plan_version < 0:
            raise ValueError("expected_plan_version must be non-negative")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            plan = db.execute("""
                SELECT version FROM tenant_agent_plans
                WHERE plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if plan is None:
                raise KeyError("plan not found")
            child = db.execute("""
                SELECT task_id,status FROM tenant_agent_plan_subtasks
                WHERE plan_id=? AND subtask_id=?
            """, (plan_id, subtask_id)).fetchone()
            if child is None:
                raise KeyError("subtask not found")
            # Exact replay is safe only if the same replacement is already bound.
            if child["task_id"] == replacement_task_id and child["status"] == "queued":
                return self._read(db, plan_id)
            if plan["version"] != expected_plan_version:
                raise WorkflowConflict("plan version changed")
            if child["task_id"] != previous_task_id or child["status"] != "failed":
                raise WorkflowConflict("only the currently bound failed attempt can be retried")
            previous = db.execute("""
                SELECT COALESCE(MAX(attempt_number), 1) AS attempt_number
                FROM tenant_agent_retry_attempts
                WHERE plan_id=? AND subtask_id=?
            """, (plan_id, subtask_id)).fetchone()["attempt_number"]
            retries_used = previous - 1
            if retries_used >= self.max_retry_attempts:
                raise WorkflowConflict("tenant subtask retry budget is exhausted")
            attempt_number = previous + 1
            db.execute("""
                INSERT INTO tenant_agent_retry_attempts(
                    plan_id,subtask_id,attempt_number,previous_task_id,
                    replacement_task_id,authorized_by,created_at
                ) VALUES(?,?,?,?,?,?,?)
            """, (
                plan_id, subtask_id, attempt_number, previous_task_id,
                replacement_task_id, actor_id.strip(), now,
            ))
            changed = db.execute("""
                UPDATE tenant_agent_plan_subtasks
                SET task_id=?,status='queued'
                WHERE plan_id=? AND subtask_id=? AND task_id=? AND status='failed'
            """, (replacement_task_id, plan_id, subtask_id, previous_task_id))
            if changed.rowcount != 1:
                raise WorkflowConflict("subtask changed while recording retry")
            changed_plan = db.execute("""
                UPDATE tenant_agent_plans SET version=version+1
                WHERE plan_id=? AND version=?
            """, (plan_id, expected_plan_version))
            if changed_plan.rowcount != 1:
                raise WorkflowConflict("plan changed while recording retry")
            return self._read(db, plan_id)

    def list_retry_attempts(
        self, *, owner: TaskOwnerContext, actor_id: str,
        plan_id: str, subtask_id: str,
    ) -> tuple[TenantAgentRetryAttempt, ...]:
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:read", plan_id):
            raise PermissionError("tenant retry history read is not authorized")
        with self._connect() as db:
            exists = db.execute("""
                SELECT 1 FROM tenant_agent_plans
                WHERE plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if exists is None:
                raise KeyError("plan not found")
            rows = db.execute("""
                SELECT * FROM tenant_agent_retry_attempts
                WHERE plan_id=? AND subtask_id=?
                ORDER BY attempt_number
            """, (plan_id, subtask_id)).fetchall()
            return tuple(TenantAgentRetryAttempt(
                row["plan_id"], owner.tenant_id, owner.owner_principal_id,
                row["subtask_id"], row["attempt_number"],
                row["previous_task_id"], row["replacement_task_id"],
                row["authorized_by"], row["created_at"],
            ) for row in rows)

    def record_plan_result(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        result: dict, expected_plan_version: int,
    ) -> TenantAgentPlanResult:
        """Persist one immutable aggregate only after every subtask has accepted evidence."""
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:finalize", plan_id):
            raise PermissionError("tenant plan finalization is not authorized")
        if type(expected_plan_version) is not int or expected_plan_version < 0:
            raise ValueError("expected_plan_version must be non-negative")
        if not isinstance(result, dict) or set(result) != {"schema_version", "plan_id", "subtasks"}:
            raise ValueError("plan result does not match the aggregate contract")
        if result.get("schema_version") != 1 or result.get("plan_id") != plan_id:
            raise ValueError("plan result identity or schema version is invalid")
        items = result.get("subtasks")
        if not isinstance(items, list) or not 1 <= len(items) <= self.max_subtasks:
            raise ValueError("plan result subtask collection is outside bounds")
        seen = set()
        for item in items:
            if not isinstance(item, dict) or set(item) != {
                "subtask_id", "task_id", "task_version", "evaluator_id",
                "evaluator_version", "evidence_digest", "output",
            }:
                raise ValueError("plan result provenance entry is invalid")
            sid, task_id = item["subtask_id"], item["task_id"]
            if not isinstance(sid, str) or not _ID.fullmatch(sid) or sid in seen:
                raise ValueError("plan result subtask IDs must be unique")
            seen.add(sid)
            if not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 200:
                raise ValueError("plan result task ID is invalid")
            if type(item["task_version"]) is not int or item["task_version"] < 0:
                raise ValueError("plan result task version is invalid")
            for field, maximum in (("evaluator_id", 200), ("evaluator_version", 100)):
                value = item[field]
                if not isinstance(value, str) or not value.strip() or len(value) > maximum:
                    raise ValueError("plan result evaluator provenance is invalid")
            if not isinstance(item["evidence_digest"], str) or not re.fullmatch(r"[0-9a-f]{64}", item["evidence_digest"]):
                raise ValueError("plan result evidence digest is invalid")
        canonical = json.dumps(
            result, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
        if len(canonical.encode("utf-8")) > 100_000:
            raise ValueError("aggregate plan result exceeds the 100KB bound")
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM tenant_agent_plan_results WHERE plan_id=? AND tenant_id=? AND owner_principal_id=?",
                (plan_id, owner.tenant_id, owner.owner_principal_id),
            ).fetchone()
            if existing is not None:
                if existing["result_digest"] != digest:
                    raise WorkflowConflict("plan already has a different immutable final result")
                return TenantAgentPlanResult(
                    existing["plan_id"], existing["tenant_id"], existing["owner_principal_id"],
                    existing["result_json"], existing["result_digest"], existing["created_at"],
                )
            plan = db.execute(
                "SELECT version FROM tenant_agent_plans WHERE plan_id=? AND tenant_id=? AND owner_principal_id=?",
                (plan_id, owner.tenant_id, owner.owner_principal_id),
            ).fetchone()
            if plan is None:
                raise KeyError("plan not found")
            if plan["version"] != expected_plan_version:
                raise WorkflowConflict("plan changed before final result persistence")
            children = db.execute(
                "SELECT subtask_id,task_id,status FROM tenant_agent_plan_subtasks WHERE plan_id=?",
                (plan_id,),
            ).fetchall()
            if len(children) != len(items) or {row["subtask_id"] for row in children} != seen:
                raise WorkflowConflict("final result does not cover every plan subtask")
            by_id = {item["subtask_id"]: item for item in items}
            for child in children:
                artifact = by_id[child["subtask_id"]]
                if child["status"] != "succeeded" or child["task_id"] != artifact["task_id"]:
                    raise WorkflowConflict("all plan subtasks must be verified succeeded before finalization")
                receipt = db.execute("""
                    SELECT 1 FROM tenant_agent_verification_receipts
                    WHERE tenant_id=? AND owner_principal_id=? AND plan_id=?
                      AND subtask_id=? AND task_id=? AND task_version=?
                      AND evaluator_id=? AND evaluator_version=?
                      AND evidence_digest=? AND accepted=1
                """, (
                    owner.tenant_id, owner.owner_principal_id, plan_id,
                    artifact["subtask_id"], artifact["task_id"], artifact["task_version"],
                    artifact["evaluator_id"], artifact["evaluator_version"],
                    artifact["evidence_digest"],
                )).fetchone()
                if receipt is None:
                    raise WorkflowConflict("final result lacks an accepted verification receipt")
            db.execute("""
                INSERT INTO tenant_agent_plan_results(
                    plan_id,tenant_id,owner_principal_id,result_json,result_digest,created_at
                ) VALUES(?,?,?,?,?,?)
            """, (plan_id, owner.tenant_id, owner.owner_principal_id, canonical, digest, now))
            return TenantAgentPlanResult(
                plan_id, owner.tenant_id, owner.owner_principal_id, canonical, digest, now,
            )

    def get_plan_result(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
    ) -> TenantAgentPlanResult | None:
        owner = self._owner(owner)
        if not self._allowed(actor_id, "agent:read", plan_id):
            raise PermissionError("tenant plan result read is not authorized")
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM tenant_agent_plan_results WHERE plan_id=? AND tenant_id=? AND owner_principal_id=?",
                (plan_id, owner.tenant_id, owner.owner_principal_id),
            ).fetchone()
            if row is None:
                return None
            return TenantAgentPlanResult(
                row["plan_id"], row["tenant_id"], row["owner_principal_id"],
                row["result_json"], row["result_digest"], row["created_at"],
            )

    @staticmethod
    def _receipt(row: sqlite3.Row) -> TenantAgentVerificationReceipt:
        return TenantAgentVerificationReceipt(
            row["receipt_id"], row["tenant_id"], row["owner_principal_id"],
            row["plan_id"], row["subtask_id"], row["task_id"],
            row["task_version"], row["evaluator_id"], row["evaluator_version"],
            row["evidence_digest"], bool(row["accepted"]), row["created_at"],
        )

    @staticmethod
    def _read(db: sqlite3.Connection, plan_id: str) -> TenantAgentPlan:
        row = db.execute("SELECT * FROM tenant_agent_plans WHERE plan_id=?", (plan_id,)).fetchone()
        if row is None:
            raise KeyError("plan not found")
        children = db.execute("""
            SELECT * FROM tenant_agent_plan_subtasks WHERE plan_id=? ORDER BY subtask_id
        """, (plan_id,)).fetchall()
        return TenantAgentPlan(
            row["plan_id"], row["tenant_id"], row["owner_principal_id"],
            row["idempotency_key"], row["created_at"], row["version"],
            tuple(TenantPlanSubtask(
                child["subtask_id"], child["description"],
                tuple(json.loads(child["capabilities_json"])),
                tuple(json.loads(child["dependencies_json"])),
                bool(child["requires_approval"]), child["task_id"], child["status"],
            ) for child in children),
        )


class _PlanConnection:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
    def __enter__(self):
        return self.db
    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.db.commit()
            else:
                self.db.rollback()
        finally:
            self.db.close()
        return False

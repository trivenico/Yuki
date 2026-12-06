"""Immutable, diagnosis-bound mission recovery plans.

Plans are deterministic, rule-based recommendations. They never execute work,
approve tasks, mutate mission state, or claim that a hypothesized cause is proven.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import re
import sqlite3
from typing import Any, Callable
from uuid import uuid4

from automation.mission_recovery_intelligence import MissionRecoveryIntelligence
from automation.mission_store import MissionStore

_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_HEX = re.compile(r"^[0-9a-f]{64}$")
_MAX_FINDINGS = 200

# Fixed strategies keep plans bounded and prevent diagnosis text becoming commands.
_STRATEGIES: dict[str, dict[str, Any]] = {
    "execution_failure": {
        "risk": "medium",
        "options": [
            {"action": "inspect_safe_execution_metadata", "risk": "low",
             "description": "Review task state, lease history, and bounded failure category"},
            {"action": "propose_evidence_bound_remediation", "risk": "medium",
             "description": "Prepare a separate remediation proposal for independent approval"},
        ],
        "success": ["A trusted operator classifies the failure", "Any remediation has separate approval"],
        "verify": ["Re-read canonical task state", "Capture a fresh evidence snapshot after authorized work"],
    },
    "execution_state_unavailable": {
        "risk": "medium",
        "options": [
            {"action": "reconcile_authoritative_task_record", "risk": "medium",
             "description": "Compare the mission link with the authoritative workflow store"},
            {"action": "request_operator_investigation", "risk": "low",
             "description": "Escalate if the task record cannot be safely resolved"},
        ],
        "success": ["The authoritative task state is available and owner-matched"],
        "verify": ["Re-run the read-only orchestration projection"],
    },
    "workflow_mission_state_drift": {
        "risk": "medium",
        "options": [
            {"action": "reconcile_succeeded_source_task", "risk": "medium",
             "description": "Use the owner-authorized transactional mission reconciliation operation"},
            {"action": "request_operator_investigation", "risk": "low",
             "description": "Escalate if workflow success cannot be reconciled safely"},
        ],
        "success": ["Mission state reflects the authoritative succeeded task"],
        "verify": ["Re-read mission version and task linkage"],
    },
    "dependency_blocked": {
        "risk": "low",
        "options": [
            {"action": "resolve_unmet_predecessors_first", "risk": "low",
             "description": "Complete or formally remediate each listed unmet dependency"},
            {"action": "request_dependency_review", "risk": "low",
             "description": "Ask an operator to review a blocked dependency"},
        ],
        "success": ["Every predecessor is canonically succeeded before dependent work is prepared"],
        "verify": ["Recompute dependency readiness from MissionOrchestrationService"],
    },
    "review_rework": {
        "risk": "medium",
        "options": [
            {"action": "prepare_review_bound_remediation", "risk": "medium",
             "description": "Create a remediation proposal bound to the current evidence snapshot"},
            {"action": "request_additional_evidence", "risk": "low",
             "description": "Capture additional evidence before proposing corrective work"},
        ],
        "success": ["The review concern is addressed in a new evidence snapshot"],
        "verify": ["Assign independent reviewers to the new snapshot"],
    },
    "approval_pending": {
        "risk": "low",
        "options": [
            {"action": "request_workflow_approval", "risk": "medium",
             "description": "Route the exact queued task through the existing approval workflow"},
            {"action": "defer_for_operator_review", "risk": "low",
             "description": "Leave the task queued until an authorized reviewer decides"},
        ],
        "success": ["An authorized approver records a decision for the exact task version"],
        "verify": ["Re-read approval state and task version"],
    },
    "execution_in_progress": {
        "risk": "low",
        "options": [
            {"action": "monitor_bounded_execution", "risk": "low",
             "description": "Wait for the existing lease-fenced worker lifecycle"},
            {"action": "request_operator_review_if_stale", "risk": "low",
             "description": "Escalate stale signals without assuming the process is dead"},
        ],
        "success": ["The current execution reaches an authoritative terminal state"],
        "verify": ["Re-read task state and lease ownership"],
    },
    "execution_cancelled": {
        "risk": "medium",
        "options": [
            {"action": "request_human_recovery_disposition", "risk": "low",
             "description": "Obtain an explicit operator decision before any replacement work"},
            {"action": "inspect_cancellation_metadata", "risk": "low",
             "description": "Review bounded cancellation and lifecycle metadata"},
        ],
        "success": ["A human disposition is recorded and canonical state is consistent"],
        "verify": ["Re-read mission and workflow state before further preparation"],
    },
    "not_started": {
        "risk": "low",
        "options": [
            {"action": "prepare_assigned_specialist_task", "risk": "medium",
             "description": "Use the existing mission execution coordinator and fresh policy checks"},
            {"action": "defer_for_operator_review", "risk": "low",
             "description": "Leave the subtask pending until an operator requests preparation"},
        ],
        "success": ["An exact specialist-bound task is prepared and remains approval-gated"],
        "verify": ["Check task linkage, approval state, and mission version"],
    },
    "complete": {
        "risk": "low",
        "options": [
            {"action": "capture_or_review_current_evidence", "risk": "low",
             "description": "Capture a current snapshot and complete independent review"},
        ],
        "success": ["Evidence and required independent reviews satisfy the quality gate"],
        "verify": ["Re-run the quality gate; mission acceptance remains separate"],
    },
    "state_unclassified": {
        "risk": "high",
        "options": [
            {"action": "request_human_assessment", "risk": "low",
             "description": "Do not automate an unclassified state; request operator assessment"},
        ],
        "success": ["An authorized operator establishes the correct next state"],
        "verify": ["Re-run diagnosis after the canonical state is clarified"],
    },
}


class MissionRecoveryPlanConflict(RuntimeError):
    """A plan replay or source-state binding conflicts."""


class MissionRecoveryPlanningEngine:
    """Persist immutable owner-scoped recovery plans from durable diagnoses."""

    def __init__(
        self, missions: MissionStore, diagnoses: MissionRecoveryIntelligence, *,
        authorize: Callable[[str, str, str], bool],
    ):
        if not isinstance(missions, MissionStore) or not isinstance(diagnoses, MissionRecoveryIntelligence):
            raise TypeError("concrete MissionStore and MissionRecoveryIntelligence are required")
        if diagnoses.missions is not missions or diagnoses.database_path != missions.database_path:
            raise ValueError("planning dependencies must share the exact mission store and database")
        if not callable(authorize):
            raise TypeError("an explicit authorization callback is required")
        self.missions, self.diagnoses = missions, diagnoses
        self.database_path, self._authorize = missions.database_path, authorize
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_recovery_plans (
                    plan_id TEXT PRIMARY KEY,
                    diagnosis_id TEXT NOT NULL,
                    mission_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    mission_version INTEGER NOT NULL,
                    diagnosis_sha256 TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    plan_sha256 TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(mission_id, owner_id, idempotency_key)
                )
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS mission_recovery_plans_no_update
                BEFORE UPDATE ON mission_recovery_plans BEGIN
                    SELECT RAISE(ABORT, 'mission recovery plans are append-only');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS mission_recovery_plans_no_delete
                BEFORE DELETE ON mission_recovery_plans BEGIN
                    SELECT RAISE(ABORT, 'mission recovery plans are append-only');
                END
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        try:
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _require(self, actor: str, action: str, mission: str) -> None:
        try:
            allowed = self._authorize(actor, action, mission)
        except Exception as exc:
            raise PermissionError("mission recovery planning authorization is unavailable") from exc
        if allowed is not True:
            raise PermissionError("mission recovery planning action is not authorized")

    @staticmethod
    def _build(diagnosis_record: dict[str, Any], subtasks: list[dict[str, Any]]) -> dict[str, Any]:
        diagnosis = diagnosis_record["diagnosis"]
        task_by_id = {item["subtask_id"]: item for item in subtasks}
        steps = []
        for finding in diagnosis["findings"]:
            subtask_id = finding["subtask_id"]
            task = task_by_id.get(subtask_id)
            if task is None:
                raise MissionRecoveryPlanConflict("diagnosis references a missing mission subtask")
            strategy = _STRATEGIES.get(finding["category"], _STRATEGIES["state_unclassified"])
            steps.append({
                "subtask_id": subtask_id,
                "specialist_id": task["executor_agent_id"],
                "observed_category": finding["category"],
                "observed_status": finding["observed_status"],
                "unmet_dependencies": list(finding["unmet_dependencies"]),
                "acceptance_criteria": list(task["acceptance_criteria"]),
                "risk_assessment": {
                    "level": strategy["risk"],
                    "basis": "fixed_rule_for_observed_state",
                    "root_cause_verified": False,
                },
                "options": strategy["options"],
                "recommended_option": strategy["options"][0]["action"],
                "success_criteria": strategy["success"],
                "verification_steps": strategy["verify"],
                "approval_required": True,
            })
        return {
            "schema_version": 1,
            "mission_id": diagnosis["mission_id"],
            "mission_version": diagnosis["mission_version"],
            "diagnosis_id": diagnosis_record["diagnosis_id"],
            "diagnosis_sha256": diagnosis_record["diagnosis_sha256"],
            "snapshot_id": diagnosis["snapshot_id"],
            "snapshot_sha256": diagnosis["snapshot_sha256"],
            "step_count": len(steps),
            "steps": steps,
            "root_cause_verified": False,
            "externally_verified": False,
            "automatic_actions_taken": 0,
            "execution_started": False,
            "mission_accepted": False,
            "human_approval_required": True,
            "planning_method": "bounded_deterministic_rules",
        }

    def create(self, *, actor_id: str, diagnosis_id: str, idempotency_key: str) -> dict[str, Any]:
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            raise ValueError("actor_id is invalid")
        if not isinstance(diagnosis_id, str) or not re.fullmatch(r"[0-9a-f]{32}", diagnosis_id):
            raise ValueError("diagnosis_id is invalid")
        if not isinstance(idempotency_key, str) or not _KEY.fullmatch(idempotency_key):
            raise ValueError("idempotency_key is invalid")
        diagnosis_record = self.diagnoses.get(actor_id=actor_id, diagnosis_id=diagnosis_id)
        diagnosis = diagnosis_record["diagnosis"]
        mission_id = diagnosis["mission_id"]
        self._require(actor_id, "mission:recovery:plan", mission_id)
        mission = self.missions.get(mission_id=mission_id, owner_id=actor_id)
        if mission.version != diagnosis["mission_version"] or mission.status != "active":
            raise MissionRecoveryPlanConflict("diagnosis is stale against current mission state")
        subtasks = self.missions.list_subtasks(mission_id=mission_id, owner_id=actor_id)
        plan = self._build(diagnosis_record, subtasks)
        encoded = json.dumps(plan, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        request_digest = hashlib.sha256(
            (diagnosis_id + ":" + diagnosis_record["diagnosis_sha256"]).encode()
        ).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""
                SELECT plan_id,plan_sha256,plan_json FROM mission_recovery_plans
                WHERE mission_id=? AND owner_id=? AND idempotency_key=?
            """, (mission_id, actor_id, idempotency_key)).fetchone()
            if existing:
                if existing["plan_sha256"] != digest:
                    raise MissionRecoveryPlanConflict("plan idempotency key conflicts with current state")
                return {"plan_id": existing["plan_id"], "plan_sha256": digest,
                        "plan": json.loads(existing["plan_json"]), "replayed": True}
            current = db.execute(
                "SELECT version,status FROM missions WHERE mission_id=? AND owner_id=?",
                (mission_id, actor_id),
            ).fetchone()
            if current is None or current["version"] != diagnosis["mission_version"] or current["status"] != "active":
                raise MissionRecoveryPlanConflict("mission changed before plan persistence")
            plan_id = uuid4().hex
            db.execute("""
                INSERT INTO mission_recovery_plans
                (plan_id,diagnosis_id,mission_id,owner_id,mission_version,diagnosis_sha256,
                 plan_json,plan_sha256,idempotency_key)
                VALUES(?,?,?,?,?,?,?,?,?)
            """, (plan_id, diagnosis_id, mission_id, actor_id, mission.version,
                  diagnosis_record["diagnosis_sha256"], encoded, digest, idempotency_key))
            return {"plan_id": plan_id, "plan_sha256": digest, "plan": plan, "replayed": False}

    def get(self, *, actor_id: str, plan_id: str) -> dict[str, Any]:
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            raise ValueError("actor_id is invalid")
        if not isinstance(plan_id, str) or not re.fullmatch(r"[0-9a-f]{32}", plan_id):
            raise ValueError("plan_id is invalid")
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM mission_recovery_plans WHERE plan_id=? AND owner_id=?",
                (plan_id, actor_id),
            ).fetchone()
        if row is None:
            raise KeyError("mission recovery plan not found")
        self._require(actor_id, "mission:recovery:read", row["mission_id"])
        encoded = row["plan_json"]
        if hashlib.sha256(encoded.encode("utf-8")).hexdigest() != row["plan_sha256"]:
            raise ValueError("mission recovery plan integrity check failed")
        return {"plan_id": row["plan_id"], "plan_sha256": row["plan_sha256"],
                "plan": json.loads(encoded), "created_at": row["created_at"]}

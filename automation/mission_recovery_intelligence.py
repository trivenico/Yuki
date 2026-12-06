"""Read-only, evidence-bound mission recovery diagnosis.

This engine classifies observable mission state and recommends bounded next
steps. It does not infer root causes, mutate missions, create tasks, or approve
work. Every diagnosis is tied to a canonical mission version and optional
immutable evidence snapshot.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import re
import sqlite3
from typing import Any, Callable
from uuid import uuid4

from automation.mission_evidence_store import MissionEvidenceStore
from automation.mission_orchestration import MissionOrchestrationService
from automation.mission_quality_gate import MissionQualityGateService
from automation.mission_store import MissionStore

_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_MAX_FINDINGS = 200


class MissionRecoveryDiagnosisConflict(RuntimeError):
    """A diagnosis key or its canonical source state conflicts."""


class MissionRecoveryIntelligence:
    """Persist immutable, owner-scoped, rule-based recovery diagnoses."""

    def __init__(
        self, missions: MissionStore, orchestration: MissionOrchestrationService,
        evidence: MissionEvidenceStore, *,
        authorize: Callable[[str, str, str], bool],
        quality_gate: MissionQualityGateService | None = None,
    ):
        if not isinstance(missions, MissionStore) or not isinstance(orchestration, MissionOrchestrationService):
            raise TypeError("concrete mission and orchestration services are required")
        if not isinstance(evidence, MissionEvidenceStore):
            raise TypeError("a concrete MissionEvidenceStore is required")
        if orchestration.missions is not missions or evidence.missions is not missions:
            raise ValueError("diagnosis dependencies must share the exact MissionStore")
        if not (missions.database_path == orchestration.runtime.store.database_path == evidence.database_path):
            raise ValueError("diagnosis dependencies must share one database")
        if quality_gate is not None and (
            not isinstance(quality_gate, MissionQualityGateService)
            or quality_gate.evidence is not evidence
        ):
            raise ValueError("quality gate must use the exact configured evidence store")
        if not callable(authorize):
            raise TypeError("an explicit authorization callback is required")
        self.missions, self.orchestration, self.evidence = missions, orchestration, evidence
        self.quality_gate, self._authorize = quality_gate, authorize
        self.database_path = missions.database_path
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_recovery_diagnoses (
                    diagnosis_id TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    mission_version INTEGER NOT NULL,
                    snapshot_id TEXT,
                    snapshot_sha256 TEXT,
                    diagnosis_json TEXT NOT NULL,
                    diagnosis_sha256 TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(mission_id, owner_id, idempotency_key)
                )
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS mission_recovery_diagnoses_no_update
                BEFORE UPDATE ON mission_recovery_diagnoses BEGIN
                    SELECT RAISE(ABORT, 'mission recovery diagnoses are append-only');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS mission_recovery_diagnoses_no_delete
                BEFORE DELETE ON mission_recovery_diagnoses BEGIN
                    SELECT RAISE(ABORT, 'mission recovery diagnoses are append-only');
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

    def _require(self, actor: str, action: str, mission_id: str) -> None:
        try:
            allowed = self._authorize(actor, action, mission_id)
        except Exception as exc:
            raise PermissionError("mission recovery authorization is unavailable") from exc
        if allowed is not True:
            raise PermissionError("mission recovery action is not authorized")

    @staticmethod
    def _diagnose_row(row: dict[str, Any]) -> dict[str, Any]:
        sid = row["subtask_id"]
        status = row["orchestration_status"]
        dependencies = list(row["unmet_dependencies"])
        if status == "execution_failed":
            category, action, severity = "execution_failure", "inspect_task_failure_and_prepare_remediation", "high"
        elif status == "execution_unavailable":
            category, action, severity = "execution_state_unavailable", "reconcile_task_record_with_workflow_store", "high"
        elif status == "awaiting_mission_reconciliation":
            category, action, severity = "workflow_mission_state_drift", "reconcile_succeeded_source_task", "medium"
        elif status == "blocked":
            category, action, severity = "dependency_blocked", "complete_or_remediate_unmet_dependencies", "medium"
        elif status == "needs_work":
            category, action, severity = "review_rework", "prepare_evidence_bound_review_remediation", "medium"
        elif status == "awaiting_approval":
            category, action, severity = "approval_pending", "obtain_required_workflow_approval", "low"
        elif status == "running":
            category, action, severity = "execution_in_progress", "wait_for_bounded_execution_and_recheck", "low"
        elif status == "cancelled":
            category, action, severity = "execution_cancelled", "obtain_authorized_recovery_disposition", "medium"
        elif status == "ready":
            category, action, severity = "not_started", "prepare_assigned_specialist_task", "low"
        elif status == "succeeded":
            category, action, severity = "complete", "capture_or_review_current_evidence", "info"
        else:
            category, action, severity = "state_unclassified", "request_human_assessment", "medium"
        return {
            "subtask_id": sid,
            "assigned_specialist": row["assigned_specialist"],
            "observed_status": status,
            "category": category,
            "severity": severity,
            "unmet_dependencies": dependencies,
            "recommended_action": action,
            "assessment_basis": "canonical_mission_and_workflow_state",
            "root_cause_verified": False,
            "automatic_action_taken": False,
        }

    def diagnose(
        self, *, actor_id: str, mission_id: str, idempotency_key: str,
        snapshot_id: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            raise ValueError("actor_id is invalid")
        if not isinstance(mission_id, str) or not _ID.fullmatch(mission_id):
            raise ValueError("mission_id is invalid")
        if not isinstance(idempotency_key, str) or not _KEY.fullmatch(idempotency_key):
            raise ValueError("idempotency_key is invalid")
        self._require(actor_id, "mission:recovery:diagnose", mission_id)
        mission = self.missions.get(mission_id=mission_id, owner_id=actor_id)
        snapshot_record = None
        if snapshot_id is not None:
            snapshot_record = self.evidence.get(actor_id=actor_id, snapshot_id=snapshot_id)
            snapshot = snapshot_record["snapshot"]
            if snapshot["mission_id"] != mission_id or snapshot["mission_version"] != mission.version:
                raise MissionRecoveryDiagnosisConflict("evidence snapshot is not current for this mission")
        projection = self.orchestration.report(actor_id=actor_id, mission_id=mission_id)
        if projection["mission_version"] != mission.version or projection["mission_status"] != mission.status:
            raise MissionRecoveryDiagnosisConflict("mission changed during recovery diagnosis")
        findings = [self._diagnose_row(row) for row in projection["subtasks"]]
        if len(findings) > _MAX_FINDINGS:
            raise ValueError("mission exceeds recovery diagnosis bound")
        quality = None
        if snapshot_record is not None and self.quality_gate is not None:
            quality = self.quality_gate.report(actor_id=actor_id, snapshot_id=snapshot_id)
        summary: dict[str, int] = {}
        for finding in findings:
            summary[finding["category"]] = summary.get(finding["category"], 0) + 1
        diagnosis = {
            "schema_version": 1,
            "mission_id": mission_id,
            "mission_version": mission.version,
            "snapshot_id": snapshot_id,
            "snapshot_sha256": snapshot_record["snapshot_sha256"] if snapshot_record else None,
            "finding_count": len(findings),
            "category_counts": summary,
            "findings": findings,
            "quality_gate_status": quality["quality_gate_status"] if quality else "not_evaluated",
            "quality_gate_next_action": quality["next_action"] if quality else "capture_evidence_and_request_independent_review",
            "root_cause_verified": False,
            "externally_verified": False,
            "automatic_actions_taken": 0,
            "human_approval_required": True,
        }
        encoded = json.dumps(diagnosis, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""
                SELECT diagnosis_id,diagnosis_sha256,diagnosis_json
                FROM mission_recovery_diagnoses
                WHERE mission_id=? AND owner_id=? AND idempotency_key=?
            """, (mission_id, actor_id, idempotency_key)).fetchone()
            if existing:
                if existing["diagnosis_sha256"] != digest:
                    raise MissionRecoveryDiagnosisConflict("diagnosis idempotency key conflicts with current state")
                return {
                    "diagnosis_id": existing["diagnosis_id"],
                    "diagnosis_sha256": existing["diagnosis_sha256"],
                    "diagnosis": json.loads(existing["diagnosis_json"]),
                    "replayed": True,
                }
            latest = self.missions.get(mission_id=mission_id, owner_id=actor_id)
            if latest.version != mission.version:
                raise MissionRecoveryDiagnosisConflict("mission changed before diagnosis persistence")
            diagnosis_id = uuid4().hex
            db.execute("""
                INSERT INTO mission_recovery_diagnoses
                (diagnosis_id,mission_id,owner_id,mission_version,snapshot_id,
                 snapshot_sha256,diagnosis_json,diagnosis_sha256,idempotency_key)
                VALUES(?,?,?,?,?,?,?,?,?)
            """, (
                diagnosis_id, mission_id, actor_id, mission.version, snapshot_id,
                diagnosis["snapshot_sha256"], encoded, digest, idempotency_key,
            ))
            return {
                "diagnosis_id": diagnosis_id, "diagnosis_sha256": digest,
                "diagnosis": diagnosis, "replayed": False,
            }

    def get(self, *, actor_id: str, diagnosis_id: str) -> dict[str, Any]:
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            raise ValueError("actor_id is invalid")
        if not isinstance(diagnosis_id, str) or not re.fullmatch(r"[0-9a-f]{32}", diagnosis_id):
            raise ValueError("diagnosis_id is invalid")
        with self._connect() as db:
            row = db.execute("""
                SELECT * FROM mission_recovery_diagnoses
                WHERE diagnosis_id=? AND owner_id=?
            """, (diagnosis_id, actor_id)).fetchone()
        if row is None:
            raise KeyError("mission recovery diagnosis not found")
        self._require(actor_id, "mission:recovery:read", row["mission_id"])
        encoded = row["diagnosis_json"]
        if hashlib.sha256(encoded.encode("utf-8")).hexdigest() != row["diagnosis_sha256"]:
            raise ValueError("mission recovery diagnosis integrity check failed")
        return {
            "diagnosis_id": row["diagnosis_id"],
            "diagnosis_sha256": row["diagnosis_sha256"],
            "diagnosis": json.loads(encoded),
            "created_at": row["created_at"],
        }

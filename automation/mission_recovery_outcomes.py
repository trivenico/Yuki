"""Immutable observations of before/after mission recovery outcomes.

This module records measured evidence and review-state changes. It makes no
causal claim, does not learn executable policy, and never mutates mission work.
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
from automation.mission_quality_gate import MissionQualityGateService
from automation.mission_recovery_planning import MissionRecoveryPlanningEngine
from automation.agent_coordinator import SpecialistAgentCoordinator

_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_RECORD = re.compile(r"^[0-9a-f]{32}$")
_TERMINAL_GOOD = {"awaiting_human_acceptance", "assessment_selected_pending_acceptance"}


class MissionRecoveryOutcomeConflict(RuntimeError):
    """A before/after outcome observation conflicts with durable mission state."""


class MissionRecoveryOutcomeStore:
    """Persist owner-scoped, non-causal before/after recovery observations."""

    def __init__(
        self, evidence: MissionEvidenceStore, quality_gate: MissionQualityGateService, *,
        authorize: Callable[[str, str, str], bool],
        planning: MissionRecoveryPlanningEngine | None = None,
        specialist_coordinator: SpecialistAgentCoordinator | None = None,
    ):
        if not isinstance(evidence, MissionEvidenceStore):
            raise TypeError("a concrete MissionEvidenceStore is required")
        if not isinstance(quality_gate, MissionQualityGateService) or quality_gate.evidence is not evidence:
            raise TypeError("quality gate must use the exact configured evidence store")
        if not callable(authorize):
            raise ValueError("outcome dependencies must share a database and trusted authorization")
        if planning is not None and (
            not isinstance(planning, MissionRecoveryPlanningEngine)
            or planning.database_path != evidence.database_path
        ):
            raise ValueError("planning store must share the configured evidence database")
        if specialist_coordinator is not None and not isinstance(specialist_coordinator, SpecialistAgentCoordinator):
            raise TypeError("specialist_coordinator must be a SpecialistAgentCoordinator")
        self.evidence, self.quality_gate, self.planning = evidence, quality_gate, planning
        self.specialist_coordinator = specialist_coordinator
        self.database_path, self._authorize = evidence.database_path, authorize
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_recovery_outcomes (
                    outcome_id TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    plan_id TEXT,
                    before_snapshot_id TEXT NOT NULL,
                    before_snapshot_sha256 TEXT NOT NULL,
                    after_snapshot_id TEXT NOT NULL,
                    after_snapshot_sha256 TEXT NOT NULL,
                    before_report_json TEXT NOT NULL,
                    after_report_json TEXT NOT NULL,
                    outcome_category TEXT NOT NULL CHECK(outcome_category IN
                        ('observed_improvement','observed_regression','no_observed_change','insufficient_data')),
                    outcome_json TEXT NOT NULL,
                    outcome_sha256 TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(mission_id,owner_id,idempotency_key),
                    CHECK(before_snapshot_id != after_snapshot_id)
                )
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS mission_recovery_outcomes_no_update
                BEFORE UPDATE ON mission_recovery_outcomes BEGIN
                    SELECT RAISE(ABORT, 'mission recovery outcomes are append-only');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS mission_recovery_outcomes_no_delete
                BEFORE DELETE ON mission_recovery_outcomes BEGIN
                    SELECT RAISE(ABORT, 'mission recovery outcomes are append-only');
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
            raise PermissionError("mission recovery outcome authorization is unavailable") from exc
        if allowed is not True:
            raise PermissionError("mission recovery outcome action is not authorized")

    @staticmethod
    def _summary(report: dict[str, Any]) -> dict[str, Any]:
        status = report["quality_gate_status"]
        return {
            "evidence_status": report["evidence_status"],
            "finding_count": report["finding_count"],
            "incomplete_subtasks": sorted(report["incomplete_subtasks"]),
            "failed_subtasks": sorted(report["failed_subtasks"]),
            "review_count": report["independent_review_count"],
            "required_reviews": report["required_independent_reviews"],
            "review_status": report["review_status"],
            "quality_gate_status": status,
            "dissent_preserved": report["dissent_preserved"],
            "approval_granted": False,
            "mission_accepted": False,
            "externally_verified": False,
        }

    @staticmethod
    def _compare(before: dict[str, Any], after: dict[str, Any]) -> tuple[str, list[str]]:
        before_issues = len(before["incomplete_subtasks"]) + len(before["failed_subtasks"])
        after_issues = len(after["incomplete_subtasks"]) + len(after["failed_subtasks"])
        before_reviews = min(before["review_count"], before["required_reviews"])
        after_reviews = min(after["review_count"], after["required_reviews"])
        before_gate = before_reviews >= before["required_reviews"] and before["quality_gate_status"] in _TERMINAL_GOOD
        after_gate = after_reviews >= after["required_reviews"] and after["quality_gate_status"] in _TERMINAL_GOOD

        # Detect clear negative movement before applying the completeness gate:
        # a newly failed/incomplete task or lost review coverage is itself
        # useful regression evidence, even though the after snapshot is partial.
        if (
            after_issues > before_issues
            or after_reviews < before_reviews
            or (before["evidence_status"] == "complete" and after["evidence_status"] != "complete")
            or (before_gate and not after_gate)
        ):
            return "observed_regression", [
                "after_snapshot_has_more_unresolved_work_or_weaker_review_coverage"
            ]

        # Positive/no-change classifications require complete evidence on both
        # sides; otherwise absence of a detected regression is not proof of gain.
        if before["evidence_status"] != "complete" or after["evidence_status"] != "complete":
            return "insufficient_data", ["both_snapshots_must_have_complete_evidence"]
        if (
            after_issues < before_issues
            or after_reviews > before_reviews
            or (not before_gate and after_gate)
        ):
            return "observed_improvement", [
                "after_snapshot_has_fewer_unresolved_items_or_stronger_review_coverage"
            ]
        if not after_gate:
            return "insufficient_data", ["after_snapshot_lacks_complete_independent_review_gate"]
        if before["review_status"] != after["review_status"]:
            return "no_observed_change", [
                "review_state_changed_without_established_directional_improvement"
            ]
        return "no_observed_change", ["no_measured_change_in_evidence_or_review_state"]

    def record(
        self, *, actor_id: str, before_snapshot_id: str, after_snapshot_id: str,
        idempotency_key: str, plan_id: str | None = None,
    ) -> dict[str, Any]:
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            raise ValueError("actor_id is invalid")
        if not isinstance(before_snapshot_id, str) or not _RECORD.fullmatch(before_snapshot_id):
            raise ValueError("before_snapshot_id is invalid")
        if not isinstance(after_snapshot_id, str) or not _RECORD.fullmatch(after_snapshot_id):
            raise ValueError("after_snapshot_id is invalid")
        if before_snapshot_id == after_snapshot_id:
            raise ValueError("before and after snapshots must differ")
        if not isinstance(idempotency_key, str) or not _KEY.fullmatch(idempotency_key):
            raise ValueError("idempotency_key is invalid")
        if plan_id is not None and (not isinstance(plan_id, str) or not _RECORD.fullmatch(plan_id)):
            raise ValueError("plan_id is invalid")
        before_record = self.evidence.get(actor_id=actor_id, snapshot_id=before_snapshot_id)
        after_record = self.evidence.get(actor_id=actor_id, snapshot_id=after_snapshot_id)
        before_snapshot, after_snapshot = before_record["snapshot"], after_record["snapshot"]
        mission_id = before_snapshot["mission_id"]
        if after_snapshot["mission_id"] != mission_id:
            raise MissionRecoveryOutcomeConflict("snapshots must belong to the same mission")
        if after_snapshot["mission_version"] <= before_snapshot["mission_version"]:
            raise MissionRecoveryOutcomeConflict("after snapshot must reflect a later mission version")
        self._require(actor_id, "mission:recovery:outcome:record", mission_id)
        if plan_id is not None:
            if self.planning is None:
                raise ValueError("a configured planning store is required when plan_id is supplied")
            plan_record = self.planning.get(actor_id=actor_id, plan_id=plan_id)
            if plan_record["plan"]["mission_id"] != mission_id:
                raise MissionRecoveryOutcomeConflict("recovery plan belongs to another mission")
        with self._connect() as db:
            prior = db.execute("""
                SELECT outcome_id,before_snapshot_id,after_snapshot_id,plan_id,
                       outcome_json,outcome_sha256
                FROM mission_recovery_outcomes
                WHERE mission_id=? AND owner_id=? AND idempotency_key=?
            """, (mission_id, actor_id, idempotency_key)).fetchone()
        if prior is not None:
            if (prior["before_snapshot_id"] != before_snapshot_id
                    or prior["after_snapshot_id"] != after_snapshot_id
                    or prior["plan_id"] != plan_id):
                raise MissionRecoveryOutcomeConflict("outcome idempotency key conflicts with another observation")
            encoded_prior = prior["outcome_json"]
            if hashlib.sha256(encoded_prior.encode("utf-8")).hexdigest() != prior["outcome_sha256"]:
                raise ValueError("mission recovery outcome integrity check failed")
            return {"outcome_id": prior["outcome_id"], "outcome": json.loads(encoded_prior),
                    "outcome_sha256": prior["outcome_sha256"], "replayed": True}
        before_report = self._summary(self.quality_gate.report(
            actor_id=actor_id, snapshot_id=before_snapshot_id,
        ))
        after_report = self._summary(self.quality_gate.report(
            actor_id=actor_id, snapshot_id=after_snapshot_id,
        ))
        category, reasons = self._compare(before_report, after_report)
        outcome = {
            "schema_version": 1,
            "mission_id": mission_id,
            "plan_id": plan_id,
            "before_snapshot_id": before_snapshot_id,
            "before_snapshot_sha256": before_record["snapshot_sha256"],
            "after_snapshot_id": after_snapshot_id,
            "after_snapshot_sha256": after_record["snapshot_sha256"],
            "before": before_report,
            "after": after_report,
            "category": category,
            "interpretation": "observational_not_causal",
            "reasons": reasons,
            "automatic_actions_taken": 0,
            "approval_granted": False,
            "mission_accepted": False,
            "externally_verified": False,
        }
        encoded = json.dumps(outcome, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""
                SELECT outcome_id,before_snapshot_id,after_snapshot_id,plan_id,
                       outcome_json,outcome_sha256 FROM mission_recovery_outcomes
                WHERE mission_id=? AND owner_id=? AND idempotency_key=?
            """, (mission_id, actor_id, idempotency_key)).fetchone()
            if existing:
                if (existing["before_snapshot_id"] != before_snapshot_id
                        or existing["after_snapshot_id"] != after_snapshot_id
                        or existing["plan_id"] != plan_id):
                    raise MissionRecoveryOutcomeConflict("outcome idempotency key conflicts with another observation")
                prior_json = existing["outcome_json"]
                if hashlib.sha256(prior_json.encode("utf-8")).hexdigest() != existing["outcome_sha256"]:
                    raise ValueError("mission recovery outcome integrity check failed")
                return {"outcome_id": existing["outcome_id"], "outcome": json.loads(prior_json),
                        "outcome_sha256": existing["outcome_sha256"], "replayed": True}
            outcome_id = uuid4().hex
            db.execute("""
                INSERT INTO mission_recovery_outcomes
                (outcome_id,mission_id,owner_id,plan_id,before_snapshot_id,before_snapshot_sha256,
                 after_snapshot_id,after_snapshot_sha256,before_report_json,after_report_json,
                 outcome_category,outcome_json,outcome_sha256,idempotency_key)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (outcome_id, mission_id, actor_id, plan_id, before_snapshot_id,
                  before_record["snapshot_sha256"], after_snapshot_id,
                  after_record["snapshot_sha256"],
                  json.dumps(before_report, sort_keys=True),
                  json.dumps(after_report, sort_keys=True), category, encoded, digest, idempotency_key))
            return {"outcome_id": outcome_id, "outcome": outcome,
                    "outcome_sha256": digest, "replayed": False}


    def learning_report(
        self, *, actor_id: str, mission_id: str, min_sample: int = 3,
    ) -> dict[str, Any]:
        """Return descriptive, owner-scoped historical outcome aggregates only."""
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            raise ValueError("actor_id is invalid")
        if not isinstance(mission_id, str) or not _ID.fullmatch(mission_id):
            raise ValueError("mission_id is invalid")
        if type(min_sample) is not int or not 3 <= min_sample <= 100:
            raise ValueError("min_sample must be between 3 and 100")
        self._require(actor_id, "mission:recovery:outcome:read", mission_id)
        with self._connect() as db:
            rows = db.execute("""
                SELECT outcome_json,outcome_sha256 FROM mission_recovery_outcomes
                WHERE mission_id=? AND owner_id=? ORDER BY created_at,outcome_id
                LIMIT 1001
            """, (mission_id, actor_id)).fetchall()
        truncated = len(rows) > 1000
        rows = rows[:1000]
        counts = {
            "observed_improvement": 0, "observed_regression": 0,
            "no_observed_change": 0, "insufficient_data": 0,
        }
        before_issues = after_issues = review_before = review_after = 0
        measured = 0
        for row in rows:
            encoded = row["outcome_json"]
            if hashlib.sha256(encoded.encode("utf-8")).hexdigest() != row["outcome_sha256"]:
                raise ValueError("mission recovery outcome integrity check failed")
            item = json.loads(encoded)
            category = item.get("category")
            if category not in counts:
                raise ValueError("stored recovery outcome category is invalid")
            counts[category] += 1
            if category != "insufficient_data":
                before_issues += len(item["before"]["incomplete_subtasks"]) + len(item["before"]["failed_subtasks"])
                after_issues += len(item["after"]["incomplete_subtasks"]) + len(item["after"]["failed_subtasks"])
                review_before += min(item["before"]["review_count"], item["before"]["required_reviews"])
                review_after += min(item["after"]["review_count"], item["after"]["required_reviews"])
                measured += 1
        total = len(rows)
        return {
            "mission_id": mission_id,
            "sample_count": total,
            "minimum_sample": min_sample,
            "confidence": "insufficient_sample" if total < min_sample else "descriptive_sample_available",
            "outcome_counts": counts,
            "observed_improvement_share": (counts["observed_improvement"] / total) if total else None,
            "observed_regression_share": (counts["observed_regression"] / total) if total else None,
            "mean_unresolved_item_delta": ((after_issues - before_issues) / measured) if measured else None,
            "mean_independent_review_coverage_delta": ((review_after - review_before) / measured) if measured else None,
            "interpretation": "descriptive_historical_observation_not_causal_or_predictive",
            "policy_updates": 0,
            "automatic_actions_taken": 0,
            "approval_granted": False,
            "mission_accepted": False,
            "externally_verified": False,
            "truncated": truncated,
        }


    def specialist_activity_report(
        self, *, actor_id: str, mission_id: str, min_sample: int = 3,
    ) -> dict[str, Any]:
        """Summarize recorded participation without scoring or ranking specialists."""
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            raise ValueError("actor_id is invalid")
        if not isinstance(mission_id, str) or not _ID.fullmatch(mission_id):
            raise ValueError("mission_id is invalid")
        if type(min_sample) is not int or not 3 <= min_sample <= 100:
            raise ValueError("min_sample must be between 3 and 100")
        self._require(actor_id, "mission:recovery:outcome:read", mission_id)
        with self._connect() as db:
            snapshots = db.execute("""
                SELECT snapshot_id,snapshot_json,snapshot_sha256
                FROM mission_evidence_snapshots
                WHERE mission_id=? AND owner_id=?
                ORDER BY created_at,snapshot_id LIMIT 1001
            """, (mission_id, actor_id)).fetchall()
        truncated = len(snapshots) > 1000
        snapshots = snapshots[:1000]
        activity: dict[str, dict[str, Any]] = {}
        snapshot_ids = []
        for row in snapshots:
            encoded = row["snapshot_json"]
            if hashlib.sha256(encoded.encode("utf-8")).hexdigest() != row["snapshot_sha256"]:
                raise ValueError("mission evidence snapshot integrity check failed")
            snapshot = json.loads(encoded)
            if snapshot.get("mission_id") != mission_id:
                raise ValueError("stored snapshot mission binding is invalid")
            snapshot_ids.append(row["snapshot_id"])
            contributors_in_snapshot = set()
            for finding in snapshot.get("findings", []):
                specialist = finding.get("specialist")
                if not isinstance(specialist, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}", specialist):
                    raise ValueError("stored specialist identity is invalid")
                item = activity.setdefault(specialist, {
                    "specialist_id": specialist, "evidence_contributions": 0,
                    "distinct_snapshots": 0, "review_submissions": 0,
                    "review_dispositions": {"agree": 0, "disagree": 0, "needs_more_evidence": 0},
                })
                item["evidence_contributions"] += 1
                contributors_in_snapshot.add(specialist)
            for specialist in contributors_in_snapshot:
                activity[specialist]["distinct_snapshots"] += 1
        review_total = 0
        if snapshot_ids:
            with self._connect() as db:
                for offset in range(0, len(snapshot_ids), 400):
                    batch = snapshot_ids[offset:offset + 400]
                    placeholders = ",".join("?" for _ in batch)
                    reviews = db.execute(
                        f"""SELECT reviewer_agent_id,disposition FROM mission_specialist_reviews
                            WHERE owner_id=? AND snapshot_id IN ({placeholders})""",
                        (actor_id, *batch),
                    ).fetchall()
                    for review in reviews:
                        reviewer = review["reviewer_agent_id"]
                        item = activity.setdefault(reviewer, {
                            "specialist_id": reviewer, "evidence_contributions": 0,
                            "distinct_snapshots": 0, "review_submissions": 0,
                            "review_dispositions": {"agree": 0, "disagree": 0, "needs_more_evidence": 0},
                        })
                        item["review_submissions"] += 1
                        item["review_dispositions"][review["disposition"]] += 1
                        review_total += 1
        participants = sorted(activity.values(), key=lambda item: item["specialist_id"])
        total_contributions = sum(item["evidence_contributions"] for item in participants)
        total_participations = total_contributions + review_total
        return {
            "mission_id": mission_id,
            "snapshot_count": len(snapshots),
            "participant_count": len(participants),
            "evidence_contribution_count": total_contributions,
            "independent_review_submission_count": review_total,
            "minimum_sample": min_sample,
            "confidence": "insufficient_sample" if total_participations < min_sample else "descriptive_activity_available",
            "participants": participants,
            "interpretation": "recorded_participation_counts_not_quality_or_performance_scores",
            "ranking": False,
            "automatic_assignment_changes": 0,
            "policy_updates": 0,
            "truncated": truncated,
        }


    def specialist_execution_report(
        self, *, actor_id: str, mission_id: str, min_sample: int = 3,
    ) -> dict[str, Any]:
        """Report authoritative assigned-task outcomes without ranking specialists.

        Assignment comes from the canonical mission plan; execution state comes
        from the owner-authorized TaskRuntime read. Snapshot participation and
        reviewer dispositions are deliberately not used as success signals.
        """
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            raise ValueError("actor_id is invalid")
        if not isinstance(mission_id, str) or not _ID.fullmatch(mission_id):
            raise ValueError("mission_id is invalid")
        if type(min_sample) is not int or not 3 <= min_sample <= 100:
            raise ValueError("min_sample must be between 3 and 100")
        self._require(actor_id, "mission:recovery:outcome:read", mission_id)

        mission = self.evidence.missions.get(mission_id=mission_id, owner_id=actor_id)
        subtasks = self.evidence.missions.list_subtasks(
            mission_id=mission_id, owner_id=actor_id,
        )
        links = self.evidence.missions.list_task_links(
            mission_id=mission_id, owner_id=actor_id,
        )
        assignments = {
            item["subtask_id"]: item["executor_agent_id"]
            for item in mission.plan["subtasks"]
        }
        subtask_state = {item["subtask_id"]: item["state"] for item in subtasks}
        report: dict[str, dict[str, Any]] = {}
        for specialist in set(assignments.values()):
            report[specialist] = {
                "specialist_id": specialist,
                "assigned_subtasks": 0,
                "unlinked_subtasks": 0,
                "completed_subtasks": 0,
                "needs_work_subtasks": 0,
                "cancelled_subtasks": 0,
                "running_subtasks": 0,
                "pending_subtasks": 0,
                "linked_task_attempts": 0,
                "succeeded_task_attempts": 0,
                "failed_task_attempts": 0,
                "cancelled_task_attempts": 0,
                "interrupted_task_attempts": 0,
                "active_task_attempts": 0,
            }
        for subtask_id, specialist in assignments.items():
            item = report[specialist]
            item["assigned_subtasks"] += 1
            state = subtask_state.get(subtask_id)
            if state == "succeeded":
                item["completed_subtasks"] += 1
            elif state == "needs_work":
                item["needs_work_subtasks"] += 1
            elif state == "cancelled":
                item["cancelled_subtasks"] += 1
            elif state == "running":
                item["running_subtasks"] += 1
            elif state == "pending":
                item["pending_subtasks"] += 1

        linked_by_subtask: dict[str, int] = {}
        for link in links:
            subtask_id = link["subtask_id"]
            specialist = assignments.get(subtask_id)
            if specialist is None or link["executor_agent_id"] != specialist:
                raise ValueError("stored mission task assignment binding is invalid")
            task = self.evidence.runtime.get(actor_id=actor_id, task_id=link["task_id"])
            if task.owner_id != actor_id:
                raise PermissionError("mission task owner binding is invalid")
            item = report[specialist]
            item["linked_task_attempts"] += 1
            linked_by_subtask[subtask_id] = linked_by_subtask.get(subtask_id, 0) + 1
            state_key = {
                "succeeded": "succeeded_task_attempts",
                "failed": "failed_task_attempts",
                "cancelled": "cancelled_task_attempts",
                "interrupted": "interrupted_task_attempts",
                "queued": "active_task_attempts",
                "running": "active_task_attempts",
                "waiting_approval": "active_task_attempts",
            }.get(task.state)
            if state_key is None:
                raise ValueError("workflow task state is unsupported")
            item[state_key] += 1

        for subtask_id, specialist in assignments.items():
            if not linked_by_subtask.get(subtask_id):
                report[specialist]["unlinked_subtasks"] += 1

        participants = sorted(report.values(), key=lambda item: item["specialist_id"])
        terminal_attempts = sum(
            item["succeeded_task_attempts"] + item["failed_task_attempts"]
            + item["cancelled_task_attempts"] + item["interrupted_task_attempts"]
            for item in participants
        )
        return {
            "mission_id": mission_id,
            "assigned_subtask_count": len(assignments),
            "linked_task_attempt_count": sum(item["linked_task_attempts"] for item in participants),
            "terminal_task_attempt_count": terminal_attempts,
            "minimum_sample": min_sample,
            "confidence": "insufficient_sample" if terminal_attempts < min_sample
                          else "descriptive_execution_data_available",
            "participants": participants,
            "interpretation": "authoritative_assignment_and_workflow_state_counts_not_quality_scores",
            "ranking": False,
            "automatic_reassignment": False,
            "policy_updates": 0,
        }


    def specialist_capability_coverage_report(
        self, *, actor_id: str, mission_id: str,
    ) -> dict[str, Any]:
        """Compare explicit task requirements with registered specialist declarations.

        Registry declarations are metadata, not proof of competence or task
        success. Both mission authorization and coordinator agent:read policy
        are enforced by their respective stores.
        """
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            raise ValueError("actor_id is invalid")
        if not isinstance(mission_id, str) or not _ID.fullmatch(mission_id):
            raise ValueError("mission_id is invalid")
        if self.specialist_coordinator is None:
            raise RuntimeError("specialist capability registry is not configured")
        self._require(actor_id, "mission:recovery:outcome:read", mission_id)
        mission = self.evidence.missions.get(mission_id=mission_id, owner_id=actor_id)
        agents = self.specialist_coordinator.list_agents(actor_id=actor_id)
        by_id = {item["agent_id"]: item for item in agents}
        rows = []
        for subtask in mission.plan["subtasks"]:
            specialist_id = subtask["executor_agent_id"]
            required = tuple(sorted(subtask.get("required_capabilities", ())))
            agent = by_id.get(specialist_id)
            declared = tuple(sorted(agent["capabilities"])) if agent and agent["enabled"] else ()
            covered = tuple(item for item in required if item in declared)
            missing = tuple(item for item in required if item not in declared)
            if agent is None or not agent["enabled"]:
                status = "specialist_unavailable"
            elif not required:
                status = "requirements_not_declared"
            elif missing:
                status = "capability_gap"
            else:
                status = "declared_capabilities_cover_requirements"
            rows.append({
                "subtask_id": subtask["subtask_id"],
                "specialist_id": specialist_id,
                "required_capabilities": required,
                "declared_capabilities": declared,
                "covered_capabilities": covered,
                "missing_capabilities": missing,
                "status": status,
                "declaration_is_verified_competence": False,
            })
        total_required = sum(len(item["required_capabilities"]) for item in rows)
        total_covered = sum(len(item["covered_capabilities"]) for item in rows)
        return {
            "mission_id": mission_id,
            "subtask_count": len(rows),
            "subtasks_with_declared_requirements": sum(bool(item["required_capabilities"]) for item in rows),
            "required_capability_count": total_required,
            "covered_capability_count": total_covered,
            "missing_capability_count": total_required - total_covered,
            "coverage_ratio": (total_covered / total_required) if total_required else None,
            "subtasks": rows,
            "interpretation": "registry_declarations_compared_with_explicit_plan_requirements_not_verified_competence",
            "automatic_rerouting": False,
            "automatic_reassignment": False,
            "policy_updates": 0,
        }


    def get(self, *, actor_id: str, outcome_id: str) -> dict[str, Any]:
        if not isinstance(actor_id, str) or not _ID.fullmatch(actor_id):
            raise ValueError("actor_id is invalid")
        if not isinstance(outcome_id, str) or not _RECORD.fullmatch(outcome_id):
            raise ValueError("outcome_id is invalid")
        with self._connect() as db:
            row = db.execute("""
                SELECT mission_id,outcome_json,outcome_sha256,created_at
                FROM mission_recovery_outcomes WHERE outcome_id=? AND owner_id=?
            """, (outcome_id, actor_id)).fetchone()
        if row is None:
            raise KeyError("mission recovery outcome not found")
        self._require(actor_id, "mission:recovery:outcome:read", row["mission_id"])
        encoded = row["outcome_json"]
        if hashlib.sha256(encoded.encode("utf-8")).hexdigest() != row["outcome_sha256"]:
            raise ValueError("mission recovery outcome integrity check failed")
        return {"outcome_id": outcome_id, "outcome": json.loads(encoded),
                "outcome_sha256": row["outcome_sha256"], "created_at": row["created_at"]}

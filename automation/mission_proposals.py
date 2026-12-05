"""Durable, non-executable mission proposals for JARVIS planning.

A proposal is a review artifact, not an authorized specialist plan. This module
never routes agents, creates workflow tasks, approves work, or dispatches.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid
from typing import Callable, Iterable

from automation.agent_coordinator import (
    AgentPlanError, SpecialistAgentCoordinator, SubtaskSpec,
)
from automation.workflow_store import WorkflowConflict


@dataclass(frozen=True)
class MissionApprovalIntent:
    proposal_id: str
    owner_id: str
    proposal_digest: str
    approver_id: str
    approved_at: str
    plan_idempotency_key: str


@dataclass(frozen=True)
class MissionProposal:
    proposal_id: str
    owner_id: str
    idempotency_key: str
    objective: str
    summary: str
    status: str
    created_at: str
    proposal_digest: str
    subtasks: tuple[SubtaskSpec, ...]
    plan_id: str | None = None


class MissionProposalStore:
    """Store bounded proposals under the authenticated owner's identity."""

    def __init__(
        self, database_path: str, *,
        authorize: Callable[[str, str, str], bool],
        max_subtasks: int = 20,
    ) -> None:
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be non-empty text")
        if not callable(authorize):
            raise TypeError("trusted authorization callback required")
        if type(max_subtasks) is not int or not 1 <= max_subtasks <= 20:
            raise ValueError("max_subtasks must be between 1 and 20")
        self.database_path = str(Path(database_path).expanduser())
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        self.authorize = authorize
        self.max_subtasks = max_subtasks
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_digest TEXT NOT NULL,
                    objective TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending_review','rejected')),
                    subtasks_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(owner_id, idempotency_key)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_mission_proposals_owner_created
                ON mission_proposals(owner_id, created_at DESC)
            """)
            # Approval is a separate durable intent. It deliberately does not
            # create an agent plan or workflow task in this transaction.
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_approvals (
                    proposal_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    proposal_digest TEXT NOT NULL,
                    approver_id TEXT NOT NULL,
                    approved_at TEXT NOT NULL,
                    plan_idempotency_key TEXT NOT NULL UNIQUE,
                    plan_id TEXT,
                    materialized_at TEXT,
                    FOREIGN KEY(proposal_id) REFERENCES mission_proposals(proposal_id)
                )
            """)
            approval_columns = {row["name"] for row in db.execute("PRAGMA table_info(mission_approvals)")}
            for column in ("plan_id", "materialized_at"):
                if column not in approval_columns:
                    db.execute("ALTER TABLE mission_approvals ADD COLUMN " + column + " TEXT")

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        return _Connection(db)

    def _allowed(self, owner_id: str, action: str) -> bool:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200:
            return False
        return self.authorize(owner_id.strip(), action, "")

    @staticmethod
    def _text(value: str, name: str, maximum: int) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > maximum or "\x00" in value:
            raise ValueError(f"{name} must be non-empty bounded text")
        return value.strip()

    def create(
        self, *, owner_id: str, idempotency_key: str, objective: str,
        summary: str, subtasks: Iterable[SubtaskSpec],
    ) -> MissionProposal:
        if not self._allowed(owner_id, "mission:propose"):
            raise PermissionError("mission proposal is not authorized")
        key = self._text(idempotency_key, "idempotency_key", 200)
        objective = self._text(objective, "objective", 4000)
        summary = self._text(summary, "summary", 2000)
        items = SpecialistAgentCoordinator._validate_subtasks(subtasks, self.max_subtasks)
        if any(item.acceptance_criteria for item in items):
            raise AgentPlanError("proposal evidence criteria must be added through a trusted acceptance-contract path")
        payload = [
            {
                "subtask_id": item.subtask_id,
                "description": item.description.strip(),
                "required_capabilities": sorted(item.required_capabilities),
                "required_permissions": sorted(item.required_permissions),
                "depends_on": sorted(item.depends_on),
                "requires_approval": item.requires_approval,
            }
            for item in sorted(items, key=lambda item: item.subtask_id)
        ]
        canonical = json.dumps(
            {"objective": objective, "summary": summary, "subtasks": payload},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        owner = owner_id.strip()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                """SELECT p.*, a.proposal_digest AS approval_digest, a.plan_id AS materialized_plan_id
                   FROM mission_proposals p LEFT JOIN mission_approvals a
                   ON a.proposal_id=p.proposal_id
                   WHERE p.owner_id=? AND p.idempotency_key=?""",
                (owner, key),
            ).fetchone()
            if existing is not None:
                if existing["request_digest"] != digest:
                    raise WorkflowConflict("idempotency key already identifies a different mission proposal")
                return self._read(existing)
            proposal_id = uuid.uuid4().hex
            created_at = datetime.now(timezone.utc).isoformat()
            db.execute("""
                INSERT INTO mission_proposals(
                    proposal_id, owner_id, idempotency_key, request_digest,
                    objective, summary, status, subtasks_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending_review', ?, ?)
            """, (proposal_id, owner, key, digest, objective, summary,
                  json.dumps(payload, ensure_ascii=False, sort_keys=True), created_at))
            return self._read(db.execute(
                """SELECT p.*, a.proposal_digest AS approval_digest, a.plan_id AS materialized_plan_id
                   FROM mission_proposals p LEFT JOIN mission_approvals a
                   ON a.proposal_id=p.proposal_id WHERE p.proposal_id=?""",
                (proposal_id,),
            ).fetchone())

    def list_for_owner(self, *, owner_id: str, limit: int = 25) -> tuple[MissionProposal, ...]:
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("limit must be between 1 and 50")
        if not self._allowed(owner_id, "mission:read"):
            raise PermissionError("mission proposal listing is not authorized")
        with self._connect() as db:
            rows = db.execute("""
                SELECT p.*, a.proposal_digest AS approval_digest, a.plan_id AS materialized_plan_id
                FROM mission_proposals p LEFT JOIN mission_approvals a
                ON a.proposal_id=p.proposal_id WHERE p.owner_id=?
                ORDER BY p.created_at DESC, p.rowid DESC LIMIT ?
            """, (owner_id.strip(), limit)).fetchall()
            return tuple(self._read(row) for row in rows)

    def get(self, *, owner_id: str, proposal_id: str) -> MissionProposal:
        if not self._allowed(owner_id, "mission:read"):
            raise PermissionError("mission proposal read is not authorized")
        with self._connect() as db:
            row = db.execute(
                """SELECT p.*, a.proposal_digest AS approval_digest, a.plan_id AS materialized_plan_id
                   FROM mission_proposals p LEFT JOIN mission_approvals a
                   ON a.proposal_id=p.proposal_id
                   WHERE p.proposal_id=? AND p.owner_id=?""",
                (proposal_id, owner_id.strip()),
            ).fetchone()
            if row is None:
                raise KeyError("mission proposal not found")
            return self._read(row)

    def approve(
        self, *, owner_id: str, proposal_id: str, expected_digest: str,
    ) -> MissionProposal:
        """Atomically record owner approval for one exact proposal revision.

        The returned status is approved_pending_plan. Materializing a specialist
        plan is a separate idempotent operation and is intentionally not done here.
        """
        if not self._allowed(owner_id, "mission:approve"):
            raise PermissionError("mission approval is not authorized")
        owner = self._text(owner_id, "owner_id", 200)
        pid = self._text(proposal_id, "proposal_id", 64)
        digest = self._text(expected_digest, "expected_digest", 64)
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            raise ValueError("expected_digest must be a SHA-256 hex digest")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM mission_proposals WHERE proposal_id=? AND owner_id=?",
                (pid, owner),
            ).fetchone()
            if row is None:
                raise KeyError("mission proposal not found")
            if row["request_digest"] != digest:
                raise WorkflowConflict("mission proposal changed since it was reviewed")
            existing = db.execute(
                "SELECT * FROM mission_approvals WHERE proposal_id=?", (pid,)
            ).fetchone()
            if existing is not None:
                if existing["proposal_digest"] != digest or existing["owner_id"] != owner:
                    raise WorkflowConflict("mission approval conflicts with the recorded revision")
            else:
                if row["status"] != "pending_review":
                    raise WorkflowConflict("mission proposal is not awaiting review")
                approved_at = datetime.now(timezone.utc).isoformat()
                plan_key = "mission-approved-" + hashlib.sha256(
                    (pid + "\\0" + digest).encode("utf-8")
                ).hexdigest()
                db.execute(
                    """INSERT INTO mission_approvals(
                        proposal_id, owner_id, proposal_digest, approver_id,
                        approved_at, plan_idempotency_key
                    ) VALUES (?, ?, ?, ?, ?, ?)""",
                    (pid, owner, digest, owner, approved_at, plan_key),
                )
            approved = db.execute(
                """SELECT p.*, a.proposal_digest AS approval_digest, a.plan_id AS materialized_plan_id
                   FROM mission_proposals p JOIN mission_approvals a
                   ON a.proposal_id=p.proposal_id WHERE p.proposal_id=?""",
                (pid,),
            ).fetchone()
            return self._read(approved)

    def get_approval_intent(
        self, *, owner_id: str, proposal_id: str,
    ) -> MissionApprovalIntent:
        """Return the durable plan-materialization intent to trusted workers."""
        if not self._allowed(owner_id, "mission:read"):
            raise PermissionError("mission approval intent read is not authorized")
        owner = self._text(owner_id, "owner_id", 200)
        pid = self._text(proposal_id, "proposal_id", 64)
        with self._connect() as db:
            row = db.execute(
                """SELECT a.* FROM mission_approvals a
                   JOIN mission_proposals p ON p.proposal_id=a.proposal_id
                   WHERE a.proposal_id=? AND a.owner_id=? AND p.owner_id=?""",
                (pid, owner, owner),
            ).fetchone()
            if row is None:
                raise KeyError("mission approval intent not found")
            return MissionApprovalIntent(
                proposal_id=row["proposal_id"], owner_id=row["owner_id"],
                proposal_digest=row["proposal_digest"], approver_id=row["approver_id"],
                approved_at=row["approved_at"],
                plan_idempotency_key=row["plan_idempotency_key"],
            )

    def record_plan_materialized(
        self, *, owner_id: str, proposal_id: str, proposal_digest: str, plan_id: str,
    ) -> MissionProposal:
        """Record coordinator success; safe to replay after a cross-store crash."""
        if not self._allowed(owner_id, "mission:materialize"):
            raise PermissionError("mission materialization is not authorized")
        owner = self._text(owner_id, "owner_id", 200)
        pid = self._text(proposal_id, "proposal_id", 64)
        digest = self._text(proposal_digest, "proposal_digest", 64)
        plan = self._text(plan_id, "plan_id", 100)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT p.request_digest, a.owner_id, a.proposal_digest, a.plan_id
                   FROM mission_proposals p JOIN mission_approvals a
                   ON a.proposal_id=p.proposal_id
                   WHERE p.proposal_id=? AND p.owner_id=? AND a.owner_id=?""",
                (pid, owner, owner),
            ).fetchone()
            if row is None:
                raise KeyError("approved mission proposal not found")
            if row["request_digest"] != digest or row["proposal_digest"] != digest:
                raise WorkflowConflict("materialized plan does not match approved proposal")
            if row["plan_id"] is not None and row["plan_id"] != plan:
                raise WorkflowConflict("proposal already references a different plan")
            if row["plan_id"] is None:
                db.execute(
                    """UPDATE mission_approvals SET plan_id=?, materialized_at=?
                       WHERE proposal_id=? AND owner_id=? AND plan_id IS NULL""",
                    (plan, datetime.now(timezone.utc).isoformat(), pid, owner),
                )
            result = db.execute(
                """SELECT p.*, a.proposal_digest AS approval_digest,
                          a.plan_id AS materialized_plan_id
                   FROM mission_proposals p JOIN mission_approvals a
                   ON a.proposal_id=p.proposal_id WHERE p.proposal_id=?""",
                (pid,),
            ).fetchone()
            return self._read(result)

    @staticmethod
    def _read(row: sqlite3.Row) -> MissionProposal:
        subtasks = tuple(
            SubtaskSpec(
                subtask_id=item["subtask_id"],
                description=item["description"],
                required_capabilities=tuple(item["required_capabilities"]),
                required_permissions=tuple(item["required_permissions"]),
                depends_on=tuple(item["depends_on"]),
                requires_approval=item["requires_approval"],
            )
            for item in json.loads(row["subtasks_json"])
        )
        return MissionProposal(
            proposal_id=row["proposal_id"], owner_id=row["owner_id"],
            idempotency_key=row["idempotency_key"], objective=row["objective"],
            summary=row["summary"],
            created_at=row["created_at"], proposal_digest=row["request_digest"],
            subtasks=subtasks,
            status=(
                "plan_materialized" if row["materialized_plan_id"] is not None
                else "approved_pending_plan" if row["approval_digest"] is not None
                else row["status"]
            ),
            plan_id=row["materialized_plan_id"],
        )


class _Connection:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
    def __enter__(self):
        return self.db
    def __exit__(self, exc_type, exc, tb):
        try:
            self.db.commit() if exc_type is None else self.db.rollback()
        finally:
            self.db.close()
        return False

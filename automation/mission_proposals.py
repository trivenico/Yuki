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
                "SELECT * FROM mission_proposals WHERE owner_id=? AND idempotency_key=?",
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
                "SELECT * FROM mission_proposals WHERE proposal_id=?", (proposal_id,)
            ).fetchone())

    def list_for_owner(self, *, owner_id: str, limit: int = 25) -> tuple[MissionProposal, ...]:
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("limit must be between 1 and 50")
        if not self._allowed(owner_id, "mission:read"):
            raise PermissionError("mission proposal listing is not authorized")
        with self._connect() as db:
            rows = db.execute("""
                SELECT * FROM mission_proposals WHERE owner_id=?
                ORDER BY created_at DESC, rowid DESC LIMIT ?
            """, (owner_id.strip(), limit)).fetchall()
            return tuple(self._read(row) for row in rows)

    def get(self, *, owner_id: str, proposal_id: str) -> MissionProposal:
        if not self._allowed(owner_id, "mission:read"):
            raise PermissionError("mission proposal read is not authorized")
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM mission_proposals WHERE proposal_id=? AND owner_id=?",
                (proposal_id, owner_id.strip()),
            ).fetchone()
            if row is None:
                raise KeyError("mission proposal not found")
            return self._read(row)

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
            summary=row["summary"], status=row["status"],
            created_at=row["created_at"], proposal_digest=row["request_digest"],
            subtasks=subtasks,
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

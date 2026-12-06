"""Immutable, evidence-bound mission remediation proposals and human decisions.

This ledger never enqueues work or marks a mission successful. Approved
proposals are authorization records for a later, separately composed executor.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import re
import sqlite3
from typing import Callable
from uuid import uuid4

from automation.mission_evidence_store import MissionEvidenceStore

_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_CATEGORIES = {"missing_evidence", "execution_failed", "review_rework"}


class MissionRemediationConflict(RuntimeError):
    """A proposal or decision conflicts with durable remediation state."""


class MissionRemediationStore:
    def __init__(
        self, evidence: MissionEvidenceStore, *,
        authorize: Callable[[str, str, str], bool],
        human_approver: Callable[[str, str, str, str], bool],
    ):
        if not isinstance(evidence, MissionEvidenceStore):
            raise TypeError("a concrete MissionEvidenceStore is required")
        if not callable(authorize) or not callable(human_approver):
            raise TypeError("trusted authorization and human approver callbacks are required")
        self.evidence = evidence
        self.missions = evidence.missions
        self.database_path = evidence.database_path
        self._authorize = authorize
        self._human_approver = human_approver
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_remediation_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    snapshot_id TEXT NOT NULL,
                    snapshot_sha256 TEXT NOT NULL,
                    mission_version INTEGER NOT NULL,
                    subtask_id TEXT NOT NULL,
                    specialist_id TEXT NOT NULL,
                    category TEXT NOT NULL CHECK(category IN
                        ('missing_evidence','execution_failed','review_rework')),
                    proposed_by TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_sha256 TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(mission_id, owner_id, idempotency_key)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_remediation_decisions (
                    decision_id TEXT PRIMARY KEY,
                    proposal_id TEXT NOT NULL REFERENCES mission_remediation_proposals(proposal_id),
                    mission_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    decided_by TEXT NOT NULL,
                    decision TEXT NOT NULL CHECK(decision IN ('approved','rejected')),
                    rationale TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_sha256 TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(proposal_id),
                    UNIQUE(owner_id, idempotency_key)
                )
            """)
            for table in ("mission_remediation_proposals", "mission_remediation_decisions"):
                db.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS {table}_no_update
                    BEFORE UPDATE ON {table} BEGIN
                        SELECT RAISE(ABORT, 'mission remediation records are append-only');
                    END
                """)
                db.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS {table}_no_delete
                    BEFORE DELETE ON {table} BEGIN
                        SELECT RAISE(ABORT, 'mission remediation records are append-only');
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

    @staticmethod
    def _identity(value: str, field: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError(f"{field} is invalid")
        return value

    @staticmethod
    def _require(callback, args, message):
        try:
            allowed = callback(*args)
        except Exception as exc:
            raise PermissionError(message) from exc
        if allowed is not True:
            raise PermissionError(message)

    def _target_state(self, *, owner_id: str, snapshot: dict, subtask_id: str, category: str):
        mission = self.missions.get(
            mission_id=snapshot["mission_id"], owner_id=owner_id,
        )
        if mission.version != snapshot["mission_version"]:
            raise MissionRemediationConflict("evidence snapshot is stale against the current mission version")
        rows = self.missions.list_subtasks(
            mission_id=mission.mission_id, owner_id=owner_id,
        )
        target = next((row for row in rows if row["subtask_id"] == subtask_id), None)
        if target is None:
            raise KeyError("mission subtask not found")
        eligible = (
            category == "missing_evidence" and subtask_id in snapshot["incomplete_subtasks"]
            or category == "execution_failed" and subtask_id in snapshot["failed_subtasks"]
            or category == "review_rework" and target["state"] == "needs_work"
        )
        if not eligible:
            raise MissionRemediationConflict("snapshot and current mission state do not justify this remediation")
        return mission, target

    def propose(
        self, *, owner_id: str, actor_id: str, snapshot_id: str,
        subtask_id: str, category: str, idempotency_key: str,
    ) -> dict:
        owner = self._identity(owner_id, "owner_id")
        actor = self._identity(actor_id, "actor_id")
        sid = self._identity(subtask_id, "subtask_id")
        if not isinstance(idempotency_key, str) or not _KEY.fullmatch(idempotency_key):
            raise ValueError("idempotency_key is invalid")
        if category not in _CATEGORIES:
            raise ValueError("unsupported remediation category")
        snapshot_record = self.evidence.get(actor_id=owner, snapshot_id=snapshot_id)
        snapshot = snapshot_record["snapshot"]
        mission, target = self._target_state(
            owner_id=owner, snapshot=snapshot, subtask_id=sid, category=category,
        )
        self._require(self._authorize, (actor, "mission:remediation:propose", mission.mission_id),
                      "mission remediation proposal is not authorized")
        request = {
            "snapshot_id": snapshot_id, "snapshot_sha256": snapshot_record["snapshot_sha256"],
            "mission_version": mission.version, "subtask_id": sid,
            "specialist_id": target["executor_agent_id"], "category": category,
        }
        digest = hashlib.sha256(json.dumps(
            request, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode()).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""
                SELECT proposal_id,request_sha256 FROM mission_remediation_proposals
                WHERE mission_id=? AND owner_id=? AND idempotency_key=?
            """, (mission.mission_id, owner, idempotency_key)).fetchone()
            if existing:
                if existing["request_sha256"] != digest:
                    raise MissionRemediationConflict("proposal idempotency key conflict")
                return {"proposal_id": existing["proposal_id"], "replayed": True}
            proposal_id = uuid4().hex
            db.execute("""
                INSERT INTO mission_remediation_proposals
                (proposal_id,mission_id,owner_id,snapshot_id,snapshot_sha256,
                 mission_version,subtask_id,specialist_id,category,proposed_by,
                 idempotency_key,request_sha256)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                proposal_id, mission.mission_id, owner, snapshot_id,
                snapshot_record["snapshot_sha256"], mission.version, sid,
                target["executor_agent_id"], category, actor, idempotency_key, digest,
            ))
            return {"proposal_id": proposal_id, "replayed": False}

    def decide(
        self, *, owner_id: str, actor_id: str, proposal_id: str,
        decision: str, rationale: str, idempotency_key: str,
    ) -> dict:
        owner = self._identity(owner_id, "owner_id")
        actor = self._identity(actor_id, "actor_id")
        if not isinstance(proposal_id, str) or not re.fullmatch(r"[0-9a-f]{32}", proposal_id):
            raise ValueError("proposal_id is invalid")
        if decision not in {"approved", "rejected"}:
            raise ValueError("decision must be approved or rejected")
        if not isinstance(rationale, str) or not rationale.strip() or len(rationale) > 2000 or "\x00" in rationale:
            raise ValueError("rationale must be bounded non-empty text")
        if not isinstance(idempotency_key, str) or not _KEY.fullmatch(idempotency_key):
            raise ValueError("idempotency_key is invalid")
        with self._connect() as db:
            proposal = db.execute("""
                SELECT * FROM mission_remediation_proposals
                WHERE proposal_id=? AND owner_id=?
            """, (proposal_id, owner)).fetchone()
        if proposal is None:
            raise KeyError("remediation proposal not found")
        mission_id = proposal["mission_id"]
        self._require(self._authorize, (actor, "mission:remediation:decide", mission_id),
                      "mission remediation decision is not authorized")
        if actor == proposal["proposed_by"]:
            raise PermissionError("proposal authors cannot approve their own remediation")
        self._require(
            self._human_approver,
            (actor, owner, mission_id, proposal["snapshot_id"]),
            "human remediation approver is not authorized",
        )
        snapshot_record = self.evidence.get(
            actor_id=owner, snapshot_id=proposal["snapshot_id"],
        )
        if snapshot_record["snapshot_sha256"] != proposal["snapshot_sha256"]:
            raise MissionRemediationConflict("proposal evidence digest changed")
        request = {
            "proposal_id": proposal_id, "decision": decision,
            "rationale": rationale,
        }
        digest = hashlib.sha256(json.dumps(
            request, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode()).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            replay = db.execute("""
                SELECT decision_id,request_sha256 FROM mission_remediation_decisions
                WHERE owner_id=? AND idempotency_key=?
            """, (owner, idempotency_key)).fetchone()
            if replay:
                if replay["request_sha256"] != digest:
                    raise MissionRemediationConflict("decision idempotency key conflict")
                return {"decision_id": replay["decision_id"], "replayed": True}
            prior = db.execute("""
                SELECT decision_id FROM mission_remediation_decisions WHERE proposal_id=?
            """, (proposal_id,)).fetchone()
            if prior:
                raise MissionRemediationConflict("proposal already has a human decision")
            # Recheck the mission and remediation predicate inside the same
            # write transaction as the immutable decision insert. This closes
            # the stale-version race between validation and persistence.
            current = db.execute("""
                SELECT m.version,m.status,s.state,s.executor_agent_id
                FROM missions m JOIN mission_subtasks s
                  ON s.mission_id=m.mission_id
                WHERE m.mission_id=? AND m.owner_id=? AND s.subtask_id=?
            """, (mission_id, owner, proposal["subtask_id"])).fetchone()
            snapshot = snapshot_record["snapshot"]
            if (
                current is None or current["version"] != proposal["mission_version"]
                or current["version"] != snapshot["mission_version"]
                or current["status"] != "active"
                or current["executor_agent_id"] != proposal["specialist_id"]
            ):
                raise MissionRemediationConflict("proposal is stale against current mission state")
            justified = (
                proposal["category"] == "missing_evidence"
                and proposal["subtask_id"] in snapshot["incomplete_subtasks"]
                or proposal["category"] == "execution_failed"
                and proposal["subtask_id"] in snapshot["failed_subtasks"]
                or proposal["category"] == "review_rework"
                and current["state"] == "needs_work"
            )
            if not justified:
                raise MissionRemediationConflict("remediation is no longer justified")
            decision_id = uuid4().hex
            db.execute("""
                INSERT INTO mission_remediation_decisions
                (decision_id,proposal_id,mission_id,owner_id,decided_by,decision,
                 rationale,idempotency_key,request_sha256)
                VALUES(?,?,?,?,?,?,?,?,?)
            """, (
                decision_id, proposal_id, mission_id, owner, actor,
                decision, rationale, idempotency_key, digest,
            ))
            return {"decision_id": decision_id, "replayed": False}

    def get(self, *, owner_id: str, actor_id: str, proposal_id: str) -> dict:
        owner = self._identity(owner_id, "owner_id")
        actor = self._identity(actor_id, "actor_id")
        with self._connect() as db:
            row = db.execute("""
                SELECT * FROM mission_remediation_proposals
                WHERE proposal_id=? AND owner_id=?
            """, (proposal_id, owner)).fetchone()
            if row is None:
                raise KeyError("remediation proposal not found")
            decision = db.execute("""
                SELECT decision_id,decided_by,decision,rationale,created_at
                FROM mission_remediation_decisions WHERE proposal_id=?
            """, (proposal_id,)).fetchone()
        self._require(self._authorize, (actor, "mission:remediation:read", row["mission_id"]),
                      "mission remediation report is not authorized")
        return {
            "proposal_id": row["proposal_id"], "mission_id": row["mission_id"],
            "snapshot_id": row["snapshot_id"], "snapshot_sha256": row["snapshot_sha256"],
            "mission_version": row["mission_version"], "subtask_id": row["subtask_id"],
            "assigned_specialist": row["specialist_id"], "category": row["category"],
            "proposed_by": row["proposed_by"], "created_at": row["created_at"],
            "decision": None if decision is None else dict(decision),
            "execution_started": False, "task_created": False,
            "mission_accepted": False,
        }

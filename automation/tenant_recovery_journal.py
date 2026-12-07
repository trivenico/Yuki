"""Append-only, tenant-scoped journal for proposed task recovery decisions.

The journal records recommendations and owner decisions only. It never
executes recovery actions, retries tasks, recovers leases, or replays effects.
The host supplies an authoritative snapshot loader and authorization callbacks.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
from pathlib import Path
from typing import Callable, Mapping

from core.sqlite_file_security import prepare_private_sqlite_path
from automation.task_ownership import TaskOwnerContext
from automation.tenant_recovery_classifier import (
    FailureClass, RecoveryAssessment, RecoveryAction, classify_recovery,
)

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_DIGEST = re.compile(r"^[a-f0-9]{64}$")
_SNAPSHOT_KEYS = {
    "task_id", "task_version", "plan_version", "task_state",
    "approval_complete", "lease_expired", "evidence_digest",
}


class TenantRecoveryJournalError(ValueError):
    """Invalid, stale, conflicting, or unauthorized recovery journal operation."""


@dataclass(frozen=True, slots=True)
class TenantRecoveryDecision:
    decision_id: str
    tenant_id: str
    owner_principal_id: str
    plan_id: str
    subtask_id: str
    task_id: str
    task_version: int
    plan_version: int
    task_state: str
    action: str
    reason_code: str
    requires_owner_approval: bool
    requires_lease_recovery_authorization: bool
    evidence_digest: str
    created_at: str


@dataclass(frozen=True, slots=True)
class TenantRecoveryDecisionEvent:
    event_id: str
    decision_id: str
    event_type: str
    actor_id: str
    session_digest: str | None
    created_at: str


class TenantRecoveryDecisionJournal:
    """Durable append-only recovery proposals and owner-decision receipts."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        authorize: Callable[[str, str, str], bool],
        authorize_owner_session: Callable[[str, str, str, str], bool],
        load_snapshot: Callable[[TaskOwnerContext, str, str], Mapping[str, object]],
    ) -> None:
        if not callable(authorize) or not callable(authorize_owner_session):
            raise TypeError("trusted authorization callbacks are required")
        if not callable(load_snapshot):
            raise TypeError("authoritative snapshot loader is required")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.authorize = authorize
        self.authorize_owner_session = authorize_owner_session
        self.load_snapshot = load_snapshot
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS tenant_recovery_decisions (
                    decision_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    plan_id TEXT NOT NULL,
                    subtask_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    task_version INTEGER NOT NULL CHECK(task_version >= 0),
                    plan_version INTEGER NOT NULL CHECK(plan_version >= 0),
                    task_state TEXT NOT NULL,
                    action TEXT NOT NULL,
                    reason_code TEXT NOT NULL,
                    requires_owner_approval INTEGER NOT NULL CHECK(requires_owner_approval IN (0,1)),
                    requires_lease_recovery_authorization INTEGER NOT NULL CHECK(requires_lease_recovery_authorization IN (0,1)),
                    evidence_digest TEXT NOT NULL CHECK(length(evidence_digest)=64),
                    created_at TEXT NOT NULL,
                    UNIQUE(tenant_id, owner_principal_id, plan_id, subtask_id,
                           task_id, task_version, plan_version, evidence_digest)
                );
                CREATE TRIGGER IF NOT EXISTS trg_recovery_decisions_no_update
                BEFORE UPDATE ON tenant_recovery_decisions
                BEGIN SELECT RAISE(ABORT, 'recovery decisions are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_recovery_decisions_no_delete
                BEFORE DELETE ON tenant_recovery_decisions
                BEGIN SELECT RAISE(ABORT, 'recovery decisions are immutable'); END;
                CREATE TABLE IF NOT EXISTS tenant_recovery_decision_events (
                    event_id TEXT PRIMARY KEY,
                    decision_id TEXT NOT NULL REFERENCES tenant_recovery_decisions(decision_id),
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    event_type TEXT NOT NULL CHECK(event_type IN ('owner_approved','owner_rejected')),
                    actor_id TEXT NOT NULL,
                    session_digest TEXT NOT NULL CHECK(length(session_digest)=64),
                    created_at TEXT NOT NULL,
                    UNIQUE(decision_id, event_type)
                );
                CREATE TRIGGER IF NOT EXISTS trg_recovery_events_no_update
                BEFORE UPDATE ON tenant_recovery_decision_events
                BEGIN SELECT RAISE(ABORT, 'recovery decision events are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_recovery_events_no_delete
                BEFORE DELETE ON tenant_recovery_decision_events
                BEGIN SELECT RAISE(ABORT, 'recovery decision events are immutable'); END;
                CREATE TABLE IF NOT EXISTS tenant_recovery_processing (
                    decision_id TEXT PRIMARY KEY REFERENCES tenant_recovery_decisions(decision_id),
                    tenant_id TEXT NOT NULL,
                    owner_principal_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('started','succeeded','failed')),
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    outcome_digest TEXT CHECK(outcome_digest IS NULL OR length(outcome_digest)=64),
                    error_type TEXT,
                    CHECK(
                        (status='started' AND finished_at IS NULL AND outcome_digest IS NULL AND error_type IS NULL)
                        OR (status='succeeded' AND finished_at IS NOT NULL AND outcome_digest IS NOT NULL AND error_type IS NULL)
                        OR (status='failed' AND finished_at IS NOT NULL AND outcome_digest IS NULL AND error_type IS NOT NULL)
                    )
                );
                CREATE TRIGGER IF NOT EXISTS trg_recovery_processing_transition
                BEFORE UPDATE ON tenant_recovery_processing
                WHEN NOT (
                    OLD.status='started'
                    AND NEW.status IN ('succeeded','failed')
                    AND OLD.decision_id=NEW.decision_id
                    AND OLD.tenant_id=NEW.tenant_id
                    AND OLD.owner_principal_id=NEW.owner_principal_id
                    AND OLD.started_at=NEW.started_at
                )
                BEGIN SELECT RAISE(ABORT, 'invalid recovery processing transition'); END;
                CREATE TRIGGER IF NOT EXISTS trg_recovery_processing_no_delete
                BEFORE DELETE ON tenant_recovery_processing
                BEGIN SELECT RAISE(ABORT, 'recovery processing receipts are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_recovery_single_owner_decision
                BEFORE INSERT ON tenant_recovery_decision_events
                WHEN EXISTS (
                    SELECT 1 FROM tenant_recovery_decision_events
                    WHERE decision_id=NEW.decision_id
                )
                BEGIN SELECT RAISE(ABORT, 'owner decision already recorded'); END;
            """)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def _allowed(self, actor_id: str, action: str, plan_id: str) -> bool:
        try:
            return self.authorize(actor_id, action, plan_id) is True
        except Exception:
            return False

    @staticmethod
    def _id(value: object, field: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError(f"{field} must be a canonical identifier")
        return value

    def _snapshot(self, owner: TaskOwnerContext, plan_id: str, subtask_id: str) -> dict:
        try:
            raw = self.load_snapshot(owner, plan_id, subtask_id)
        except Exception as exc:
            raise TenantRecoveryJournalError("authoritative recovery snapshot unavailable") from exc
        if not isinstance(raw, Mapping) or set(raw) != _SNAPSHOT_KEYS:
            raise TenantRecoveryJournalError("authoritative recovery snapshot schema invalid")
        snapshot = dict(raw)
        for key in ("task_version", "plan_version"):
            if type(snapshot[key]) is not int or snapshot[key] < 0:
                raise TenantRecoveryJournalError("authoritative version is invalid")
        if type(snapshot["approval_complete"]) is not bool or type(snapshot["lease_expired"]) is not bool:
            raise TenantRecoveryJournalError("authoritative approval or lease state is invalid")
        if not isinstance(snapshot["task_state"], str):
            raise TenantRecoveryJournalError("authoritative task state is invalid")
        if not isinstance(snapshot["evidence_digest"], str) or not _DIGEST.fullmatch(snapshot["evidence_digest"]):
            raise TenantRecoveryJournalError("authoritative evidence digest is invalid")
        snapshot["task_id"] = self._id(snapshot["task_id"], "task_id")
        return snapshot

    @staticmethod
    def _decision(row: sqlite3.Row) -> TenantRecoveryDecision:
        return TenantRecoveryDecision(
            decision_id=row["decision_id"], tenant_id=row["tenant_id"],
            owner_principal_id=row["owner_principal_id"], plan_id=row["plan_id"],
            subtask_id=row["subtask_id"], task_id=row["task_id"],
            task_version=row["task_version"], plan_version=row["plan_version"],
            task_state=row["task_state"], action=row["action"],
            reason_code=row["reason_code"],
            requires_owner_approval=bool(row["requires_owner_approval"]),
            requires_lease_recovery_authorization=bool(row["requires_lease_recovery_authorization"]),
            evidence_digest=row["evidence_digest"], created_at=row["created_at"],
        )

    def propose(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        subtask_id: str, failure_class: FailureClass = FailureClass.UNKNOWN,
        retry_attempts: int = 0, retry_limit: int = 3,
        verification_rejected: bool = False,
    ) -> TenantRecoveryDecision:
        """Classify a fresh authoritative snapshot and persist its proposal."""
        self._id(plan_id, "plan_id")
        self._id(subtask_id, "subtask_id")
        if not self._allowed(actor_id, "agent:recovery:propose", plan_id):
            raise PermissionError("recovery proposal is not authorized")
        snap = self._snapshot(owner, plan_id, subtask_id)
        assessment = classify_recovery(
            task_state=snap["task_state"],
            approval_complete=snap["approval_complete"],
            lease_expired=snap["lease_expired"],
            failure_class=failure_class,
            retry_attempts=retry_attempts,
            retry_limit=retry_limit,
            verification_rejected=verification_rejected,
        )
        canonical = json.dumps({
            "tenant": owner.tenant_id, "principal": owner.owner_principal_id,
            "plan": plan_id, "subtask": subtask_id, **snap,
            "action": assessment.action.value, "reason": assessment.reason_code,
        }, sort_keys=True, separators=(",", ":"))
        decision_id = hashlib.sha256(canonical.encode()).hexdigest()
        created = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            existing = db.execute("""
                SELECT decision_id, action, reason_code
                FROM tenant_recovery_decisions
                WHERE tenant_id=? AND owner_principal_id=? AND plan_id=? AND subtask_id=?
                  AND task_id=? AND task_version=? AND plan_version=? AND evidence_digest=?
            """, (
                owner.tenant_id, owner.owner_principal_id, plan_id, subtask_id,
                snap["task_id"], snap["task_version"], snap["plan_version"],
                snap["evidence_digest"],
            )).fetchone()
            if existing is not None and (
                existing["decision_id"] != decision_id
                or existing["action"] != assessment.action.value
                or existing["reason_code"] != assessment.reason_code
            ):
                raise TenantRecoveryJournalError(
                    "a different assessment already exists for this unchanged snapshot"
                )
            db.execute("""
                INSERT OR IGNORE INTO tenant_recovery_decisions (
                    decision_id, tenant_id, owner_principal_id, plan_id, subtask_id,
                    task_id, task_version, plan_version, task_state, action,
                    reason_code, requires_owner_approval,
                    requires_lease_recovery_authorization, evidence_digest, created_at
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """, (
                decision_id, owner.tenant_id, owner.owner_principal_id, plan_id,
                subtask_id, snap["task_id"], snap["task_version"], snap["plan_version"],
                snap["task_state"], assessment.action.value, assessment.reason_code,
                int(assessment.requires_owner_approval),
                int(assessment.requires_lease_recovery_authorization),
                snap["evidence_digest"], created,
            ))
            row = db.execute("""
                SELECT * FROM tenant_recovery_decisions
                WHERE decision_id=? AND tenant_id=? AND owner_principal_id=?
            """, (decision_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if row is None:
                raise TenantRecoveryJournalError("recovery decision persistence failed")
            return self._decision(row)

    def record_owner_decision(
        self, *, owner: TaskOwnerContext, actor_id: str, session_id: str,
        plan_id: str, decision_id: str, approved: bool,
    ) -> TenantRecoveryDecisionEvent:
        """Append owner consent/rejection; approval is not an execution command."""
        if actor_id != owner.owner_principal_id:
            raise PermissionError("only the authenticated plan owner may decide")
        self._id(plan_id, "plan_id")
        self._id(decision_id, "decision_id")
        if type(approved) is not bool:
            raise TypeError("approved must be a boolean")
        if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 256 or "\x00" in session_id:
            raise ValueError("authenticated session_id is required")
        action = "agent:recovery:approve" if approved else "agent:recovery:reject"
        try:
            authorized = (
                self.authorize(actor_id, action, plan_id) is True
                and self.authorize_owner_session(actor_id, session_id, action, plan_id) is True
            )
        except Exception as exc:
            raise PermissionError("recovery owner decision is not authorized") from exc
        if not authorized:
            raise PermissionError("recovery owner decision is not authorized")
        with self._connect() as db:
            row = db.execute("""
                SELECT * FROM tenant_recovery_decisions
                WHERE decision_id=? AND plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (decision_id, plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if row is None:
                raise KeyError("tenant recovery decision not found")
            decision = self._decision(row)
            if not decision.requires_owner_approval:
                raise TenantRecoveryJournalError("this recovery proposal does not require owner approval")
            snap = self._snapshot(owner, plan_id, decision.subtask_id)
            if (
                snap["task_id"] != decision.task_id
                or snap["task_version"] != decision.task_version
                or snap["plan_version"] != decision.plan_version
                or snap["evidence_digest"] != decision.evidence_digest
                or snap["task_state"] != decision.task_state
            ):
                raise TenantRecoveryJournalError("recovery proposal is stale; create a new assessment")
            event_type = "owner_approved" if approved else "owner_rejected"
            now = datetime.now(timezone.utc).isoformat()
            session_digest = hashlib.sha256(session_id.encode()).hexdigest()
            event_id = hashlib.sha256(
                f"{decision_id}:{event_type}:{owner.tenant_id}:{owner.owner_principal_id}".encode()
            ).hexdigest()
            try:
                db.execute("""
                    INSERT INTO tenant_recovery_decision_events
                    (event_id, decision_id, tenant_id, owner_principal_id,
                     event_type, actor_id, session_digest, created_at)
                    VALUES (?,?,?,?,?,?,?,?)
                """, (
                    event_id, decision_id, owner.tenant_id, owner.owner_principal_id,
                    event_type, actor_id, session_digest, now,
                ))
            except sqlite3.IntegrityError as exc:
                raise TenantRecoveryJournalError("owner decision already recorded") from exc
            return TenantRecoveryDecisionEvent(
                event_id, decision_id, event_type, actor_id, session_digest, now
            )


    def claim_processing(
        self, *, owner: TaskOwnerContext, actor_id: str,
        plan_id: str, decision_id: str,
    ) -> bool:
        """Atomically claim a decision once; uncertain started claims never auto-replay."""
        if not self._allowed(actor_id, "agent:recovery:process", plan_id):
            raise PermissionError("recovery decision processing is not authorized")
        with self._connect() as db:
            row = db.execute("""
                SELECT decision_id FROM tenant_recovery_decisions
                WHERE decision_id=? AND plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (decision_id, plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if row is None:
                raise KeyError("tenant recovery decision not found")
            cursor = db.execute("""
                INSERT OR IGNORE INTO tenant_recovery_processing
                (decision_id, tenant_id, owner_principal_id, status, started_at)
                VALUES (?,?,?,'started',?)
            """, (
                decision_id, owner.tenant_id, owner.owner_principal_id,
                datetime.now(timezone.utc).isoformat(),
            ))
            return cursor.rowcount == 1

    def finish_processing(
        self, *, owner: TaskOwnerContext, actor_id: str,
        plan_id: str, decision_id: str,
        outcome_digest: str | None = None,
        error_type: str | None = None,
    ) -> None:
        """Persist the terminal receipt for a claimed decision exactly once."""
        if not self._allowed(actor_id, "agent:recovery:process", plan_id):
            raise PermissionError("recovery decision processing is not authorized")
        if (outcome_digest is None) == (error_type is None):
            raise ValueError("provide exactly one outcome_digest or error_type")
        if outcome_digest is not None and not _DIGEST.fullmatch(outcome_digest):
            raise ValueError("outcome_digest must be a SHA-256 digest")
        if error_type is not None and (
            not isinstance(error_type, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", error_type)
        ):
            raise ValueError("error_type must be a bounded exception type name")
        status = "succeeded" if outcome_digest is not None else "failed"
        with self._connect() as db:
            cursor = db.execute("""
                UPDATE tenant_recovery_processing
                SET status=?, finished_at=?, outcome_digest=?, error_type=?
                WHERE decision_id=? AND tenant_id=? AND owner_principal_id=? AND status='started'
            """, (
                status, datetime.now(timezone.utc).isoformat(), outcome_digest,
                error_type, decision_id, owner.tenant_id, owner.owner_principal_id,
            ))
            if cursor.rowcount != 1:
                raise TenantRecoveryJournalError("recovery processing claim is absent or already terminal")

    def get_processing_status(
        self, *, owner: TaskOwnerContext, actor_id: str,
        plan_id: str, decision_id: str,
    ) -> str | None:
        if not self._allowed(actor_id, "agent:read", plan_id):
            raise PermissionError("recovery decision read is not authorized")
        with self._connect() as db:
            row = db.execute("""
                SELECT p.status FROM tenant_recovery_processing p
                JOIN tenant_recovery_decisions d ON d.decision_id=p.decision_id
                WHERE p.decision_id=? AND d.plan_id=? AND p.tenant_id=? AND p.owner_principal_id=?
            """, (decision_id, plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            return None if row is None else row["status"]

    def get(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        decision_id: str,
    ) -> TenantRecoveryDecision:
        if not self._allowed(actor_id, "agent:read", plan_id):
            raise PermissionError("recovery decision read is not authorized")
        with self._connect() as db:
            row = db.execute("""
                SELECT * FROM tenant_recovery_decisions
                WHERE decision_id=? AND plan_id=? AND tenant_id=? AND owner_principal_id=?
            """, (decision_id, plan_id, owner.tenant_id, owner.owner_principal_id)).fetchone()
            if row is None:
                raise KeyError("tenant recovery decision not found")
            return self._decision(row)


    def list_ready_for_processing(
        self, *, owner: TaskOwnerContext, actor_id: str, limit: int,
    ) -> tuple[tuple[str, str], ...]:
        """List approved, supported, unclaimed decisions for this exact owner."""
        if type(owner) is not TaskOwnerContext:
            raise TypeError("owner must be a trusted TaskOwnerContext")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be between 1 and 100")
        if not self._allowed(actor_id, "agent:read", "recovery-registry"):
            raise PermissionError("recovery registry read is not authorized")
        supported = (
            RecoveryAction.PROPOSE_RETRY_FOR_OWNER_APPROVAL.value,
            RecoveryAction.REQUEST_AUTHORIZED_LEASE_RECOVERY.value,
        )
        with self._connect() as db:
            rows = db.execute("""
                SELECT d.plan_id, d.decision_id
                FROM tenant_recovery_decisions d
                WHERE d.tenant_id=? AND d.owner_principal_id=?
                  AND d.requires_owner_approval=1
                  AND d.action IN (?,?)
                  AND EXISTS (
                    SELECT 1 FROM tenant_recovery_decision_events e
                    WHERE e.decision_id=d.decision_id
                      AND e.tenant_id=d.tenant_id
                      AND e.owner_principal_id=d.owner_principal_id
                      AND e.event_type='owner_approved'
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM tenant_recovery_decision_events e
                    WHERE e.decision_id=d.decision_id
                      AND e.tenant_id=d.tenant_id
                      AND e.owner_principal_id=d.owner_principal_id
                      AND e.event_type='owner_rejected'
                  )
                  AND NOT EXISTS (
                    SELECT 1 FROM tenant_recovery_processing p
                    WHERE p.decision_id=d.decision_id
                      AND p.tenant_id=d.tenant_id
                      AND p.owner_principal_id=d.owner_principal_id
                  )
                ORDER BY d.created_at, d.decision_id
                LIMIT ?
            """, (
                owner.tenant_id, owner.owner_principal_id,
                supported[0], supported[1], limit,
            )).fetchall()
            return tuple((row["plan_id"], row["decision_id"]) for row in rows)

    def list_events(
        self, *, owner: TaskOwnerContext, actor_id: str, plan_id: str,
        decision_id: str,
    ) -> tuple[TenantRecoveryDecisionEvent, ...]:
        if not self._allowed(actor_id, "agent:read", plan_id):
            raise PermissionError("recovery decision read is not authorized")
        with self._connect() as db:
            rows = db.execute("""
                SELECT event_id, decision_id, event_type, actor_id, session_digest, created_at
                FROM tenant_recovery_decision_events
                WHERE decision_id=? AND tenant_id=? AND owner_principal_id=?
                ORDER BY created_at, rowid
            """, (decision_id, owner.tenant_id, owner.owner_principal_id)).fetchall()
            return tuple(TenantRecoveryDecisionEvent(
                row["event_id"], row["decision_id"], row["event_type"],
                row["actor_id"], row["session_digest"], row["created_at"],
            ) for row in rows)

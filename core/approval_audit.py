"""Durable metadata-only approval and MCP execution audit events."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path

from core.sqlite_file_security import prepare_private_sqlite_path
import sqlite3
import uuid
import re
from typing import Any

_ALLOWED_EVENTS = frozenset({
    "requested", "approved", "denied", "invalid_snapshot", "executed",
    "execution_failed", "execution_started", "outcome_unknown",
    "recovery_resolved_executed", "recovery_resolved_not_executed", "recovery_unresolved",
})
_ZERO_HASH = "0" * 64


class SQLiteApprovalAuditLog:
    """Append-only API; bearer IDs and actor identifiers are hashed at rest."""

    def __init__(self, database_path: str):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be a non-empty path.")
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS approval_audit_events (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL,
                pending_id TEXT NOT NULL DEFAULT '[redacted]', actor_hash TEXT NOT NULL,
                skill_id TEXT NOT NULL, created_at TEXT NOT NULL, previous_hash TEXT NOT NULL,
                event_hash TEXT NOT NULL, pending_id_hash TEXT, resolution_reason_hash TEXT,
                subject_actor_hash TEXT, resolution_started_event_id INTEGER)""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(approval_audit_events)")}
            for column, definition in (("resolution_reason_hash", "TEXT"), ("subject_actor_hash", "TEXT"), ("resolution_started_event_id", "INTEGER")):
                if column not in columns:
                    db.execute(f"ALTER TABLE approval_audit_events ADD COLUMN {column} {definition}")
            if "payload_hash" not in columns:
                db.execute("ALTER TABLE approval_audit_events ADD COLUMN payload_hash TEXT")
            if "execution_id" not in columns:
                db.execute("ALTER TABLE approval_audit_events ADD COLUMN execution_id TEXT")
            if "call_id" not in columns:
                db.execute("ALTER TABLE approval_audit_events ADD COLUMN call_id TEXT")
            if "pending_id_hash" not in columns:
                db.execute("BEGIN IMMEDIATE")
                try:
                    db.execute("ALTER TABLE approval_audit_events ADD COLUMN pending_id_hash TEXT")
                    rows = db.execute("SELECT event_id, pending_id FROM approval_audit_events ORDER BY event_id ASC").fetchall()
                    for event_id, old_id in rows:
                        db.execute("UPDATE approval_audit_events SET pending_id_hash=?, pending_id='[redacted]' WHERE event_id=?",
                                   (self._digest(old_id), event_id))
                    self._rebuild_chain(db)
                    db.execute("COMMIT")
                except Exception:
                    db.execute("ROLLBACK")
                    raise
            db.execute("CREATE INDEX IF NOT EXISTS idx_approval_audit_created ON approval_audit_events(created_at, event_id)")

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        try:
            db.execute("PRAGMA busy_timeout=5000")
            yield db
        finally:
            db.close()

    @staticmethod
    def _digest(value: str) -> str:
        return hashlib.sha256(value.encode("utf-8")).hexdigest()

    @classmethod
    def _event_hash(cls, event_type, pending_id_hash, actor_hash, skill_id, created_at, previous_hash,
                    resolution_reason_hash=None, subject_actor_hash=None, resolution_started_event_id=None,
                    payload_hash=None, execution_id=None, call_id=None):
        event = {"event_type": event_type, "pending_id_hash": pending_id_hash,
                 "actor_hash": actor_hash, "skill_id": skill_id, "created_at": created_at,
                 "previous_hash": previous_hash}
        if payload_hash is not None:
            event["payload_hash"] = payload_hash
        if execution_id is not None or call_id is not None:
            event["execution_id"] = execution_id
            event["call_id"] = call_id
        if resolution_reason_hash is not None or subject_actor_hash is not None or resolution_started_event_id is not None:
            event.update({"resolution_reason_hash": resolution_reason_hash,
                          "subject_actor_hash": subject_actor_hash,
                          "resolution_started_event_id": resolution_started_event_id})
        return cls._digest(json.dumps(event, sort_keys=True, separators=(",", ":"), ensure_ascii=False))

    @classmethod
    def _rebuild_chain(cls, db):
        previous_hash = _ZERO_HASH
        rows = db.execute("""SELECT event_id,event_type,pending_id_hash,actor_hash,skill_id,created_at,
            resolution_reason_hash,subject_actor_hash,resolution_started_event_id,payload_hash,
            execution_id,call_id FROM approval_audit_events ORDER BY event_id""").fetchall()
        for (event_id, event_type, pending_id_hash, actor_hash, skill_id, created_at,
             reason_hash, subject_hash, started_id, payload_hash, execution_id, call_id) in rows:
            if not pending_id_hash:
                pending_id_hash = cls._digest("[redacted]")
                db.execute("UPDATE approval_audit_events SET pending_id_hash=? WHERE event_id=?", (pending_id_hash, event_id))
            event_hash = cls._event_hash(
                event_type, pending_id_hash, actor_hash, skill_id, created_at, previous_hash,
                reason_hash, subject_hash, started_id, payload_hash, execution_id, call_id,
            )
            db.execute("UPDATE approval_audit_events SET previous_hash=?,event_hash=? WHERE event_id=?", (previous_hash, event_hash, event_id))
            previous_hash = event_hash

    def append(self, *, event_type: str, pending_id: str, actor: str, skill_id: str,
               payload_hash: str | None = None, execution_id: str | None = None,
               call_id: str | None = None) -> int:
        if not isinstance(event_type, str) or event_type not in _ALLOWED_EVENTS:
            raise ValueError("Unsupported approval audit event type.")
        for name, value, limit in (("pending_id", pending_id, 128), ("actor", actor, 256), ("skill_id", skill_id, 120)):
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                raise ValueError(f"{name} must be a non-empty bounded string.")
        if payload_hash is not None and (not isinstance(payload_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", payload_hash)):
            raise ValueError("payload_hash must be a lowercase SHA-256 digest.")
        if (execution_id is None) != (call_id is None):
            raise ValueError("execution_id_and_call_id_must_be_paired")
        if execution_id is not None and (
            not isinstance(execution_id, str) or not re.fullmatch(r"[a-f0-9]{64}", execution_id)
            or not isinstance(call_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", call_id)
        ):
            raise ValueError("invalid_execution_correlation")
        created_at = datetime.now(timezone.utc).isoformat()
        pending_hash, actor_hash = self._digest(pending_id), self._digest(actor)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                previous = db.execute("SELECT event_hash FROM approval_audit_events ORDER BY event_id DESC LIMIT 1").fetchone()
                previous_hash = previous[0] if previous else _ZERO_HASH
                event_hash = self._event_hash(event_type, pending_hash, actor_hash, skill_id, created_at, previous_hash,
                                              payload_hash=payload_hash, execution_id=execution_id, call_id=call_id)
                cursor = db.execute("""INSERT INTO approval_audit_events
                    (event_type,pending_id,actor_hash,skill_id,created_at,previous_hash,event_hash,pending_id_hash,payload_hash,execution_id,call_id)
                    VALUES (?,'[redacted]',?,?,?,?,?,?,?,?,?)""",
                    (event_type, actor_hash, skill_id, created_at, previous_hash, event_hash, pending_hash, payload_hash, execution_id, call_id))
                db.execute("COMMIT")
                return int(cursor.lastrowid)
            except Exception:
                db.execute("ROLLBACK")
                raise

    def list_events(self, *, limit: int = 1000) -> list[dict[str, Any]]:
        if type(limit) is not int or not 1 <= limit <= 10000:
            raise ValueError("limit must be between 1 and 10000.")
        with self._connect() as db:
            rows = db.execute("""SELECT event_id,event_type,pending_id_hash,actor_hash,skill_id,
                created_at,previous_hash,event_hash,payload_hash,execution_id,call_id
                FROM approval_audit_events ORDER BY event_id DESC LIMIT ?""", (limit,)).fetchall()
        keys = ("event_id","event_type","pending_id_hash","actor_hash","skill_id","created_at","previous_hash","event_hash","payload_hash","execution_id","call_id")
        return [dict(zip(keys, row)) for row in rows]

    def list_recovery_candidates(self, *, limit: int = 1000) -> list[dict[str, Any]]:
        """Return started executions without a later definitive terminal event.

        Only opaque identifiers and metadata are returned. An outcome_unknown
        event remains a candidate because it requires reconciliation, not retry.
        """
        if type(limit) is not int or not 1 <= limit <= 10000:
            raise ValueError("limit must be between 1 and 10000.")
        with self._connect() as db:
            rows = db.execute("""
                WITH lifecycle AS (
                    SELECT pending_id_hash, actor_hash, skill_id,
                        MAX(CASE WHEN event_type = 'execution_started' THEN event_id END) AS started_id,
                        MAX(CASE WHEN event_type IN ('executed', 'execution_failed')
                                 THEN event_id END) AS terminal_id,
                        MAX(CASE WHEN event_type = 'outcome_unknown' THEN event_id END) AS unknown_id
                    FROM approval_audit_events
                    GROUP BY pending_id_hash, actor_hash, skill_id
                )
                SELECT pending_id_hash, actor_hash, skill_id, started_id,
                       unknown_id,
                       EXISTS (SELECT 1 FROM approval_audit_events resolution
                           WHERE resolution.event_type = 'recovery_unresolved'
                             AND resolution.pending_id_hash = lifecycle.pending_id_hash
                             AND resolution.skill_id = lifecycle.skill_id
                             AND resolution.subject_actor_hash = lifecycle.actor_hash
                             AND resolution.resolution_started_event_id = lifecycle.started_id) AS unresolved,
                       (SELECT created_at FROM approval_audit_events
                        WHERE event_id = started_id) AS started_at,
                       (SELECT execution_id FROM approval_audit_events
                        WHERE event_id = started_id) AS execution_id,
                       (SELECT call_id FROM approval_audit_events
                        WHERE event_id = started_id) AS call_id,
                       (SELECT payload_hash FROM approval_audit_events
                        WHERE event_id = started_id) AS payload_hash
                FROM lifecycle
                WHERE started_id IS NOT NULL
                  AND started_id > COALESCE(terminal_id, 0)
                  AND NOT EXISTS (
                    SELECT 1 FROM approval_audit_events resolution
                    WHERE resolution.event_type IN ('recovery_resolved_executed',
                        'recovery_resolved_not_executed')
                      AND resolution.pending_id_hash = lifecycle.pending_id_hash
                      AND resolution.skill_id = lifecycle.skill_id
                      AND resolution.subject_actor_hash = lifecycle.actor_hash
                      AND resolution.resolution_started_event_id = lifecycle.started_id
                  )
                ORDER BY started_id ASC
                LIMIT ?
            """, (limit,)).fetchall()
        candidates = []
        for pending_hash, actor_hash, skill_id, started_id, unknown_id, unresolved, started_at, execution_id, call_id, payload_hash in rows:
            candidates.append({
                "pending_id_hash": pending_hash,
                "actor_hash": actor_hash,
                "skill_id": skill_id,
                "started_event_id": started_id,
                "started_at": started_at,
                "execution_id": execution_id,
                "call_id": call_id,
                "payload_hash": payload_hash,
                "status": (
                    "unresolved" if unresolved else
                    "outcome_unknown" if unknown_id is not None and unknown_id > started_id
                    else "interrupted"
                ),
            })
        return candidates

    def _append_recovery_resolution(self, *, candidate, operator_id: str, decision: str, reason: str, evidence_digest: str | None = None) -> int:
        """Append a privileged, reasoned resolution without exposing bearer IDs."""
        if not isinstance(candidate, dict) or set(candidate) != {"pending_id_hash", "actor_hash", "skill_id", "started_event_id"}:
            raise ValueError("invalid_recovery_candidate")
        for key in ("pending_id_hash", "actor_hash"):
            if not isinstance(candidate[key], str) or not re.fullmatch(r"[a-f0-9]{64}", candidate[key]):
                raise ValueError("invalid_recovery_candidate")
        if not isinstance(candidate["skill_id"], str) or not candidate["skill_id"].strip() or len(candidate["skill_id"]) > 120:
            raise ValueError("invalid_recovery_candidate")
        if type(candidate["started_event_id"]) is not int or candidate["started_event_id"] < 1:
            raise ValueError("invalid_recovery_candidate")
        if not isinstance(operator_id, str) or not operator_id.strip() or len(operator_id) > 256:
            raise ValueError("invalid_operator_identity")
        if decision not in {"executed", "not_executed", "unresolved"}:
            raise ValueError("invalid_recovery_decision")
        if not isinstance(reason, str) or len(reason.strip()) < 12 or len(reason) > 2000:
            raise ValueError("recovery_reason_required")
        if evidence_digest is not None and (
            not isinstance(evidence_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", evidence_digest)
        ):
            raise ValueError("invalid_recovery_evidence_digest")
        if decision in {"executed", "not_executed"} and candidate["skill_id"].startswith("mcp:") and evidence_digest is None:
            raise ValueError("provider_receipt_evidence_required")
        event_type = {"executed": "recovery_resolved_executed", "not_executed": "recovery_resolved_not_executed", "unresolved": "recovery_unresolved"}[decision]
        created_at = datetime.now(timezone.utc).isoformat()
        operator_hash = self._digest(operator_id)
        reason_hash = self._digest(reason.strip())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                # Verify the chain while holding the same write lock used to
                # append the decision. A separate preflight verification leaves
                # a race in which the candidate can become stale before commit.
                chain_rows = db.execute("""SELECT event_type,pending_id_hash,actor_hash,skill_id,created_at,
                    previous_hash,event_hash,resolution_reason_hash,subject_actor_hash,
                    resolution_started_event_id,payload_hash,execution_id,call_id
                    FROM approval_audit_events ORDER BY event_id ASC""").fetchall()
                previous_hash = _ZERO_HASH
                for chain_row in chain_rows:
                    (event_type_value, pending_hash_value, actor_hash_value, skill_id_value,
                     created_at_value, stored_previous, stored_hash, reason_hash_value,
                     subject_hash_value, started_id_value, payload_hash_value,
                     execution_id_value, call_id_value) = chain_row
                    if not all(isinstance(value, str) for value in (
                        pending_hash_value, actor_hash_value, skill_id_value,
                        created_at_value, stored_previous, stored_hash,
                    )):
                        raise RuntimeError("approval_audit_integrity_check_failed")
                    if not hmac.compare_digest(stored_previous, previous_hash):
                        raise RuntimeError("approval_audit_integrity_check_failed")
                    expected_hash = self._event_hash(
                        event_type_value, pending_hash_value, actor_hash_value,
                        skill_id_value, created_at_value, stored_previous,
                        reason_hash_value, subject_hash_value, started_id_value,
                        payload_hash_value, execution_id_value, call_id_value,
                    )
                    if not hmac.compare_digest(expected_hash, stored_hash):
                        raise RuntimeError("approval_audit_integrity_check_failed")
                    previous_hash = stored_hash

                lifecycle = db.execute("""SELECT
                    MAX(CASE WHEN event_type='execution_started' THEN event_id END),
                    MAX(CASE WHEN event_type IN ('executed','execution_failed') THEN event_id END)
                    FROM approval_audit_events
                    WHERE pending_id_hash=? AND actor_hash=? AND skill_id=?""",
                    (candidate["pending_id_hash"], candidate["actor_hash"], candidate["skill_id"])).fetchone()
                if (lifecycle is None or lifecycle[0] != candidate["started_event_id"]
                        or lifecycle[1] is not None and lifecycle[1] > candidate["started_event_id"]):
                    raise ValueError("recovery_candidate_stale")
                exists = db.execute("SELECT 1 FROM approval_audit_events WHERE event_id=? AND event_type='execution_started' AND pending_id_hash=? AND actor_hash=? AND skill_id=?",
                    (candidate["started_event_id"], candidate["pending_id_hash"], candidate["actor_hash"], candidate["skill_id"])).fetchone()
                if exists is None:
                    raise ValueError("recovery_candidate_stale")
                prior = db.execute("SELECT 1 FROM approval_audit_events WHERE event_type IN ('recovery_resolved_executed','recovery_resolved_not_executed') AND pending_id_hash=? AND subject_actor_hash=? AND skill_id=? AND resolution_started_event_id=?",
                    (candidate["pending_id_hash"], candidate["actor_hash"], candidate["skill_id"], candidate["started_event_id"])).fetchone()
                if prior is not None:
                    raise ValueError("recovery_already_resolved")
                previous = db.execute("SELECT event_hash FROM approval_audit_events ORDER BY event_id DESC LIMIT 1").fetchone()
                previous_hash = previous[0] if previous else _ZERO_HASH
                event_hash = self._event_hash(event_type, candidate["pending_id_hash"], operator_hash,
                    candidate["skill_id"], created_at, previous_hash, reason_hash,
                    candidate["actor_hash"], candidate["started_event_id"],
                    payload_hash=evidence_digest)
                cursor = db.execute("INSERT INTO approval_audit_events (event_type,pending_id,actor_hash,skill_id,created_at,previous_hash,event_hash,pending_id_hash,resolution_reason_hash,subject_actor_hash,resolution_started_event_id,payload_hash) VALUES (?,'[redacted]',?,?,?,?,?,?,?,?,?,?)",
                    (event_type, operator_hash, candidate["skill_id"], created_at, previous_hash,
                     event_hash, candidate["pending_id_hash"], reason_hash, candidate["actor_hash"],
                     candidate["started_event_id"], evidence_digest))
                db.execute("COMMIT")
                return int(cursor.lastrowid)
            except Exception:
                db.execute("ROLLBACK")
                raise

    def verify_chain(self) -> bool:
        with self._connect() as db:
            rows = db.execute("""SELECT event_type,pending_id_hash,actor_hash,skill_id,created_at,
                previous_hash,event_hash,resolution_reason_hash,subject_actor_hash,resolution_started_event_id,
                payload_hash,execution_id,call_id FROM approval_audit_events ORDER BY event_id ASC""").fetchall()
        previous_hash = _ZERO_HASH
        for event_type, pending_hash, actor_hash, skill_id, created_at, stored_previous, stored_hash, reason_hash, subject_hash, started_id, payload_hash, execution_id, call_id in rows:
            if not all(isinstance(value, str) for value in (pending_hash, actor_hash, skill_id, created_at, stored_previous, stored_hash)):
                return False
            if not hmac.compare_digest(stored_previous, previous_hash):
                return False
            expected = self._event_hash(event_type, pending_hash, actor_hash, skill_id, created_at, stored_previous, reason_hash, subject_hash, started_id, payload_hash, execution_id, call_id)
            if not hmac.compare_digest(expected, stored_hash):
                return False
            previous_hash = stored_hash
        return True


class MCPExecutionAudit:
    """Append-only lifecycle callback with exact per-tool identity."""

    _EVENTS = frozenset({"execution_started", "executed", "execution_failed", "outcome_unknown"})

    def __init__(self, audit_log: SQLiteApprovalAuditLog, *, owner_id: str,
                 provider_id: str, account_id: str):
        for label, value in (("owner_id", owner_id), ("provider_id", provider_id),
                             ("account_id", account_id)):
            if not isinstance(value, str) or not value.strip() or len(value) > 256:
                raise ValueError("invalid_" + label)
        if not isinstance(audit_log, SQLiteApprovalAuditLog):
            raise TypeError("trusted_sqlite_approval_audit_required")
        self._log, self._owner = audit_log, owner_id
        self._provider, self._account = provider_id, account_id

    def __call__(self, event: str, invocation_id: str, tool_name: str) -> int:
        # Compatibility path for existing three-argument callback consumers.
        return self._record(event, invocation_id, tool_name, None)

    def record_execution(self, event: str, invocation_id: str, tool_name: str,
                         payload_hash: str, *, execution_id: str | None = None,
                         call_id: str | None = None) -> int:
        if not isinstance(payload_hash, str) or not re.fullmatch(r"[a-f0-9]{64}", payload_hash):
            raise ValueError("mcp_payload_hash_required")
        return self._record(event, invocation_id, tool_name, payload_hash, execution_id, call_id)

    def _record(self, event: str, invocation_id: str, tool_name: str,
                payload_hash: str | None, execution_id: str | None = None,
                call_id: str | None = None) -> int:
        if event not in self._EVENTS:
            raise ValueError("unsupported_mcp_execution_event")
        if not isinstance(invocation_id, str) or not re.fullmatch(r"[a-f0-9]{32}", invocation_id):
            raise ValueError("invalid_mcp_invocation_id")
        if not isinstance(tool_name, str) or not tool_name.strip() or len(tool_name) > 128:
            raise ValueError("invalid_mcp_tool_name")
        scope = json.dumps([self._provider, self._account], separators=(",", ":"))
        tool_digest = hashlib.sha256(tool_name.encode("utf-8")).hexdigest()
        scope_digest = hashlib.sha256(scope.encode("utf-8")).hexdigest()[:32]
        # Keep a verifiable tool-name digest and a non-reversible provider/account
        # scope digest within the audit schema's bounded skill_id field.
        skill_id = "mcp:" + tool_digest + ":" + scope_digest
        return self._log.append(event_type=event, pending_id=invocation_id,
                                actor=self._owner, skill_id=skill_id,
                                payload_hash=payload_hash, execution_id=execution_id,
                                call_id=call_id)


class MCPToolPolicyAudit:
    """Adapter from MCP policy decisions to the existing metadata-only audit log."""

    _EVENTS = {
        "requested": "requested",
        "owner_approved": "approved",
        "authorized_read_only": "approved",
        "denied": "denied",
    }

    def __init__(self, audit_log: SQLiteApprovalAuditLog):
        if not isinstance(audit_log, SQLiteApprovalAuditLog):
            raise TypeError("trusted_sqlite_approval_audit_required")
        self._log = audit_log

    def __call__(self, event: dict[str, Any]) -> int:
        if not isinstance(event, dict):
            raise ValueError("invalid_mcp_policy_audit_event")
        event_type = self._EVENTS.get(event.get("event"))
        owner, provider, account, tool = (
            event.get("owner_id"), event.get("provider_id"),
            event.get("account_id"), event.get("tool_name"),
        )
        for value in (owner, provider, account, tool):
            if not isinstance(value, str) or not value.strip() or len(value) > 256:
                raise ValueError("invalid_mcp_policy_audit_identity")
        # A policy decision has its own correlation token. The execution client
        # creates a separate invocation token immediately before dispatch.
        return self._log.append(
            event_type=event_type,
            pending_id=uuid.uuid4().hex,
            actor=owner,
            skill_id=":".join((provider, account, tool))[:120],
        ) if event_type else (_ for _ in ()).throw(ValueError("unsupported_mcp_policy_audit_event"))

"""Owner-authorized, predecessor-bound successor review proposals.

This store opens and approves correction intent only. It does not create tasks,
dispatch reviewers, read evidence bytes, or mutate the mission's active decision.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import re
import secrets
import sqlite3
from typing import Callable, Iterable

from core.sqlite_file_security import prepare_private_sqlite_path
from automation.successor_review_manifest import (
    SuccessorManifestError, canonical_manifest_digest, normalize_manifest,
    proposal_manifest_binding,
)

_ID = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.:-]{0,99}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_ALLOWED_PREDECESSOR_OUTCOMES = frozenset({"failed", "inconclusive", "evidence_insufficient"})
_MAX_EVIDENCE_REFS = 20


class ReviewSuccessorConflict(RuntimeError):
    """The predecessor, mission, or proposal changed since it was inspected."""


@dataclass(frozen=True, slots=True)
class ReviewSuccessorProposal:
    successor_review_id: str
    owner_id: str
    plan_id: str
    subtask_id: str
    executor_agent_id: str
    reviewer_agent_id: str
    evidence_refs: tuple[str, ...]
    evidence_manifest: tuple[tuple[str, str, str, str], ...]
    manifest_digest: str
    supersedes_review_id: str
    supersedes_decision_digest: str
    source_task_id: str
    mission_version: int
    mission_id: str
    idempotency_key: str
    status: str
    version: int
    created_at: str
    updated_at: str
    approved_by: str | None = None
    approved_at: str | None = None


class ReviewSuccessorProposalStore:
    """Persist explicit owner correction intent with one-successor CAS semantics.

    predecessor_scope is a trusted server-side resolver. It must return the
    immutable predecessor's owner/plan/subtask/review/digest/outcome/evidence,
    plus the current source task ID, mission version and source task state.
    Caller-supplied predecessor metadata is never trusted.
    """

    def __init__(
        self, database_path: str, *,
        authorize: Callable[[str, str, str], bool],
        predecessor_scope: Callable[[str, str], dict],
        reviewer_eligible: Callable[[str, str, str], bool],
        manifest_resolver: Callable[[str, dict, tuple[str, ...]], Iterable[tuple]],
        audit: Callable[[dict], None],
    ) -> None:
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be non-empty text.")
        for name, callback in (("authorize", authorize), ("predecessor_scope", predecessor_scope),
                               ("reviewer_eligible", reviewer_eligible),
                               ("manifest_resolver", manifest_resolver), ("audit", audit)):
            if not callable(callback):
                raise TypeError(f"{name} callback is required.")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._authorize = authorize
        self._predecessor_scope = predecessor_scope
        self._reviewer_eligible = reviewer_eligible
        self._manifest_resolver = manifest_resolver
        self._audit = audit
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS independent_review_successors (
                    successor_review_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    plan_id TEXT NOT NULL,
                    subtask_id TEXT NOT NULL,
                    executor_agent_id TEXT NOT NULL,
                    reviewer_agent_id TEXT NOT NULL,
                    evidence_refs_json TEXT NOT NULL,
                    evidence_manifest_json TEXT,
                    manifest_digest TEXT NOT NULL,
                    supersedes_review_id TEXT NOT NULL UNIQUE,
                    supersedes_decision_digest TEXT NOT NULL,
                    source_task_id TEXT NOT NULL,
                    mission_version INTEGER NOT NULL CHECK(mission_version >= 1),
                    mission_id TEXT,
                    idempotency_key TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN (
                        'pending_approval','approved_pending_task','rejected'
                    )),
                    version INTEGER NOT NULL CHECK(version >= 1),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    approved_by TEXT,
                    approved_at TEXT,
                    UNIQUE(owner_id, idempotency_key),
                    UNIQUE(owner_id, plan_id, subtask_id, manifest_digest)
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(independent_review_successors)")}
            if "evidence_manifest_json" not in columns:
                db.execute("ALTER TABLE independent_review_successors ADD COLUMN evidence_manifest_json TEXT")
            if "mission_id" not in columns:
                db.execute("ALTER TABLE independent_review_successors ADD COLUMN mission_id TEXT")
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_review_successors_owner_created
                ON independent_review_successors(owner_id, created_at DESC)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS review_successor_audit_outbox (
                    event_id TEXT PRIMARY KEY,
                    event_json TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT
                )
            """)
            db.executescript("""
                DROP TRIGGER IF EXISTS trg_review_successor_immutable_fields;
                CREATE TRIGGER trg_review_successor_immutable_fields
                BEFORE UPDATE ON independent_review_successors
                WHEN
                    NEW.successor_review_id IS NOT OLD.successor_review_id OR
                    NEW.owner_id IS NOT OLD.owner_id OR
                    NEW.plan_id IS NOT OLD.plan_id OR
                    NEW.subtask_id IS NOT OLD.subtask_id OR
                    NEW.executor_agent_id IS NOT OLD.executor_agent_id OR
                    NEW.reviewer_agent_id IS NOT OLD.reviewer_agent_id OR
                    NEW.evidence_refs_json IS NOT OLD.evidence_refs_json OR
                    NEW.evidence_manifest_json IS NOT OLD.evidence_manifest_json OR
                    NEW.manifest_digest IS NOT OLD.manifest_digest OR
                    NEW.supersedes_review_id IS NOT OLD.supersedes_review_id OR
                    NEW.supersedes_decision_digest IS NOT OLD.supersedes_decision_digest OR
                    NEW.source_task_id IS NOT OLD.source_task_id OR
                    NEW.mission_version IS NOT OLD.mission_version OR
                    NEW.mission_id IS NOT OLD.mission_id OR
                    NEW.idempotency_key IS NOT OLD.idempotency_key OR
                    NEW.created_at IS NOT OLD.created_at
                BEGIN
                    SELECT RAISE(ABORT, 'successor proposal fields are immutable');
                END;

                CREATE TRIGGER IF NOT EXISTS trg_review_successor_status_transition
                BEFORE UPDATE ON independent_review_successors
                WHEN (
                    NEW.status IS NOT OLD.status OR
                    NEW.version IS NOT OLD.version OR
                    NEW.approved_by IS NOT OLD.approved_by OR
                    NEW.approved_at IS NOT OLD.approved_at
                ) AND NOT (
                    OLD.status = 'pending_approval' AND
                    NEW.status = 'approved_pending_task' AND
                    NEW.version = OLD.version + 1 AND
                    OLD.approved_by IS NULL AND NEW.approved_by IS NOT NULL AND
                    OLD.approved_at IS NULL AND NEW.approved_at IS NOT NULL
                )
                BEGIN
                    SELECT RAISE(ABORT, 'invalid successor proposal transition');
                END;

                CREATE TRIGGER IF NOT EXISTS trg_review_successor_no_delete
                BEFORE DELETE ON independent_review_successors
                BEGIN
                    SELECT RAISE(ABORT, 'successor proposal records are immutable');
                END;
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

    def flush_audit_outbox(self, *, limit: int = 50) -> int:
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100")
        with self._connect() as db:
            rows = db.execute(
                "SELECT event_id, event_json FROM review_successor_audit_outbox "
                "WHERE delivered_at IS NULL ORDER BY created_at, event_id LIMIT ?",
                (limit,),
            ).fetchall()
        delivered = 0
        for row in rows:
            try:
                event = json.loads(row["event_json"])
                event["event_id"] = row["event_id"]
                self._audit(event)
            except Exception:
                with self._connect() as db:
                    db.execute(
                        "UPDATE review_successor_audit_outbox SET attempts=attempts+1 WHERE event_id=?",
                        (row["event_id"],),
                    )
                continue
            with self._connect() as db:
                db.execute(
                    "UPDATE review_successor_audit_outbox SET attempts=attempts+1, delivered_at=? "
                    "WHERE event_id=? AND delivered_at IS NULL",
                    (datetime.now(timezone.utc).isoformat(), row["event_id"]),
                )
            delivered += 1
        return delivered

    @staticmethod
    def _identifier(value: str, field: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError(f"{field} must be a bounded identifier.")
        return value

    @staticmethod
    def _digest(value: str, field: str) -> str:
        if not isinstance(value, str) or not _SHA256.fullmatch(value):
            raise ValueError(f"{field} must be a lowercase SHA-256 digest.")
        return value

    @staticmethod
    def _owner(value: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
            raise ValueError("owner_id must be bounded non-empty text.")
        return value.strip()

    def _allowed(self, owner: str, action: str, resource: str) -> bool:
        try:
            return self._authorize(owner, action, resource) is True
        except Exception:
            return False

    def _reviewer_is_eligible(self, owner: str, reviewer: str, executor: str) -> bool:
        try:
            return self._reviewer_eligible(owner, reviewer, executor) is True
        except Exception:
            return False

    def _resolve_predecessor(self, owner: str, review_id: str) -> dict:
        try:
            scope = self._predecessor_scope(owner, review_id)
        except Exception as exc:
            raise ReviewSuccessorConflict("predecessor decision is unavailable.") from exc
        if not isinstance(scope, dict):
            raise ReviewSuccessorConflict("trusted predecessor scope is invalid.")
        required = ("owner_id", "plan_id", "subtask_id", "review_id", "decision_digest",
                    "outcome", "evidence_refs", "executor_agent_id", "source_task_id",
                    "mission_version", "mission_id", "source_task_state")
        if any(key not in scope for key in required):
            raise ReviewSuccessorConflict("trusted predecessor scope is incomplete.")
        if (
            scope["owner_id"] != owner or scope["review_id"] != review_id
            or scope["outcome"] not in _ALLOWED_PREDECESSOR_OUTCOMES
            or scope["source_task_state"] != "succeeded"
            or type(scope["mission_version"]) is not int or scope["mission_version"] < 1
        ):
            raise ReviewSuccessorConflict("predecessor is not eligible for owner correction.")
        self._identifier(scope["mission_id"], "mission_id")
        self._identifier(scope["plan_id"], "plan_id")
        self._identifier(scope["subtask_id"], "subtask_id")
        self._identifier(scope["executor_agent_id"], "executor_agent_id")
        self._identifier(scope["source_task_id"], "source_task_id")
        self._digest(scope["decision_digest"], "supersedes_decision_digest")
        refs = self._normalise_refs(scope["evidence_refs"])
        scope = dict(scope)
        scope["evidence_refs"] = refs
        return scope

    @classmethod
    def _normalise_refs(cls, refs: Iterable[str]) -> tuple[str, ...]:
        if isinstance(refs, (str, bytes)):
            raise ValueError("evidence_refs must be a sequence of identifiers.")
        try:
            values = tuple(cls._identifier(item, "evidence_ref") for item in refs)
        except TypeError as exc:
            raise ValueError("evidence_refs must be iterable.") from exc
        if not 1 <= len(values) <= _MAX_EVIDENCE_REFS or len(set(values)) != len(values):
            raise ValueError("evidence_refs must contain 1-20 unique references.")
        return tuple(sorted(values))

    @staticmethod
    def _read(row: sqlite3.Row) -> ReviewSuccessorProposal:
        if row["mission_id"] is None:
            raise ReviewSuccessorConflict(
                "legacy proposal has no canonical mission binding; fail closed."
            )
        if row["evidence_manifest_json"] is None:
            raise ReviewSuccessorConflict(
                "legacy proposal has no immutable approved evidence manifest; fail closed."
            )
        return ReviewSuccessorProposal(
            successor_review_id=row["successor_review_id"], owner_id=row["owner_id"],
            plan_id=row["plan_id"], subtask_id=row["subtask_id"],
            executor_agent_id=row["executor_agent_id"], reviewer_agent_id=row["reviewer_agent_id"],
            evidence_refs=tuple(json.loads(row["evidence_refs_json"])),
            evidence_manifest=normalize_manifest(json.loads(row["evidence_manifest_json"])),
            manifest_digest=row["manifest_digest"], supersedes_review_id=row["supersedes_review_id"],
            supersedes_decision_digest=row["supersedes_decision_digest"],
            source_task_id=row["source_task_id"], mission_version=row["mission_version"],
            mission_id=row["mission_id"],
            idempotency_key=row["idempotency_key"], status=row["status"], version=row["version"],
            created_at=row["created_at"], updated_at=row["updated_at"],
            approved_by=row["approved_by"], approved_at=row["approved_at"],
        )

    @staticmethod
    def _manifest_digest(*, binding: dict, manifest: tuple[tuple[str, str, str, str], ...]) -> str:
        return canonical_manifest_digest(binding=binding, manifest=manifest)

    @staticmethod
    def _binding(*, owner: str, plan: str, subtask: str, executor: str, reviewer: str,
                 refs: tuple[str, ...], predecessor_id: str, predecessor_digest: str,
                 source_task_id: str, mission_version: int, mission_id: str) -> dict:
        return proposal_manifest_binding(
            owner_id=owner, plan_id=plan, subtask_id=subtask,
            executor_agent_id=executor, reviewer_agent_id=reviewer,
            evidence_refs=refs, supersedes_review_id=predecessor_id,
            supersedes_decision_digest=predecessor_digest,
            source_task_id=source_task_id, mission_version=mission_version,
            mission_id=mission_id,
        )

    def create(
        self, *, owner_id: str, supersedes_review_id: str,
        executor_agent_id: str | None = None, reviewer_agent_id: str,
        evidence_refs: Iterable[str], idempotency_key: str, confirm: bool,
    ) -> ReviewSuccessorProposal:
        owner = self._owner(owner_id)
        predecessor_id = self._identifier(supersedes_review_id, "supersedes_review_id")
        if confirm is not True:
            raise ValueError("explicit owner confirmation is required.")
        if not self._allowed(owner, "agent:review:reopen", predecessor_id):
            raise PermissionError("opening a successor review is not authorized.")
        requested_executor = (
            self._identifier(executor_agent_id, "executor_agent_id")
            if executor_agent_id is not None else None
        )
        reviewer = self._identifier(reviewer_agent_id, "reviewer_agent_id")
        idem = self._identifier(idempotency_key, "idempotency_key")
        refs = self._normalise_refs(evidence_refs)
        predecessor = self._resolve_predecessor(owner, predecessor_id)
        executor = predecessor["executor_agent_id"]
        if requested_executor is not None and requested_executor != executor:
            raise ReviewSuccessorConflict("successor executor does not match the authoritative mission executor.")
        if executor == reviewer:
            raise ValueError("independent reviewer must differ from the executor.")
        if not self._reviewer_is_eligible(owner, reviewer, executor):
            raise ReviewSuccessorConflict("reviewer is not currently enabled and review-capable.")
        if set(refs) & set(predecessor["evidence_refs"]):
            raise ValueError("successor review requires fresh evidence references.")
        plan = predecessor["plan_id"]
        subtask = predecessor["subtask_id"]
        predecessor_digest = predecessor["decision_digest"]
        try:
            evidence_manifest = normalize_manifest(
                self._manifest_resolver(owner, predecessor, refs)
            )
        except (SuccessorManifestError, TypeError, ValueError) as exc:
            raise ReviewSuccessorConflict("trusted successor evidence manifest is invalid.") from exc
        except Exception as exc:
            raise ReviewSuccessorConflict("trusted successor evidence manifest is unavailable.") from exc
        manifest_refs = tuple(sorted({entry[1] for entry in evidence_manifest}))
        if manifest_refs != refs:
            raise ReviewSuccessorConflict("trusted successor manifest references do not match the requested evidence scope.")
        binding = self._binding(
            owner=owner, plan=plan, subtask=subtask, executor=executor, reviewer=reviewer,
            refs=refs, predecessor_id=predecessor_id, predecessor_digest=predecessor_digest,
            source_task_id=predecessor["source_task_id"],
            mission_version=predecessor["mission_version"],
            mission_id=predecessor["mission_id"],
        )
        manifest = self._manifest_digest(binding=binding, manifest=evidence_manifest)
        evidence_manifest_json = json.dumps(evidence_manifest, separators=(",", ":"), ensure_ascii=False)
        now = datetime.now(timezone.utc).isoformat()
        try:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                existing = db.execute(
                    "SELECT * FROM independent_review_successors WHERE owner_id=? AND idempotency_key=?",
                    (owner, idem),
                ).fetchone()
                if existing is not None:
                    if (
                        existing["supersedes_review_id"] != predecessor_id
                        or existing["manifest_digest"] != manifest
                    ):
                        raise ReviewSuccessorConflict("idempotency key was used for a different successor proposal.")
                    row = existing
                    successor_id = row["successor_review_id"]
                else:
                    successor_id = secrets.token_hex(16)
                    db.execute("""
                        INSERT INTO independent_review_successors(
                            successor_review_id, owner_id, plan_id, subtask_id,
                            executor_agent_id, reviewer_agent_id, evidence_refs_json, evidence_manifest_json,
                            manifest_digest, supersedes_review_id, supersedes_decision_digest, source_task_id,
                            mission_version, mission_id, idempotency_key, status, version, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending_approval', 1, ?, ?)
                    """, (
                        successor_id, owner, plan, subtask, executor, reviewer, json.dumps(refs),
                        evidence_manifest_json, manifest, predecessor_id, predecessor_digest, predecessor["source_task_id"],
                        predecessor["mission_version"], predecessor["mission_id"], idem, now, now,
                    ))
                    row = db.execute(
                        "SELECT * FROM independent_review_successors WHERE successor_review_id=?",
                        (successor_id,),
                    ).fetchone()
                event_id = "successor-proposed:" + successor_id
                event = {
                    "actor_id": owner, "action": "independent_review.successor_proposed",
                    "resource": predecessor_id, "successor_review_id": successor_id,
                    "recorded_at": row["created_at"],
                }
                db.execute(
                    "INSERT OR IGNORE INTO review_successor_audit_outbox(event_id, event_json, created_at) "
                    "VALUES (?, ?, ?)",
                    (event_id, json.dumps(event, sort_keys=True, separators=(",", ":")), now),
                )
        except sqlite3.IntegrityError as exc:
            raise ReviewSuccessorConflict("a successor already exists for this predecessor or manifest.") from exc
        self.flush_audit_outbox(limit=10)
        return self._read(row)

    def get(self, *, owner_id: str, successor_review_id: str) -> ReviewSuccessorProposal:
        owner = self._owner(owner_id)
        successor = self._identifier(successor_review_id, "successor_review_id")
        if not self._allowed(owner, "agent:review:read", successor):
            raise PermissionError("successor review read is not authorized.")
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM independent_review_successors WHERE owner_id=? AND successor_review_id=?",
                (owner, successor),
            ).fetchone()
        if row is None:
            raise KeyError("successor review proposal not found.")
        return self._read(row)

    def approve(
        self, *, owner_id: str, successor_review_id: str,
        expected_digest: str, expected_version: int, confirm: bool,
    ) -> ReviewSuccessorProposal:
        owner = self._owner(owner_id)
        successor = self._identifier(successor_review_id, "successor_review_id")
        digest = self._digest(expected_digest, "expected_digest")
        if confirm is not True:
            raise ValueError("explicit owner confirmation is required.")
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("expected_version must be a positive integer.")
        if not self._allowed(owner, "agent:review:reopen", successor):
            raise PermissionError("successor review approval is not authorized.")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM independent_review_successors WHERE owner_id=? AND successor_review_id=?",
                (owner, successor),
            ).fetchone()
            if row is None:
                raise KeyError("successor review proposal not found.")
            if row["manifest_digest"] != digest or row["version"] != expected_version:
                raise ReviewSuccessorConflict("successor proposal digest or version changed.")
            if row["status"] != "pending_approval":
                raise ReviewSuccessorConflict("successor proposal is not awaiting approval.")
            if row["evidence_manifest_json"] is None:
                raise ReviewSuccessorConflict("legacy proposal has no approved manifest; fail closed.")
            predecessor = self._resolve_predecessor(owner, row["supersedes_review_id"])
            stored_manifest = normalize_manifest(json.loads(row["evidence_manifest_json"]))
            refs = tuple(json.loads(row["evidence_refs_json"]))
            try:
                current_manifest = normalize_manifest(
                    self._manifest_resolver(owner, predecessor, refs)
                )
            except Exception as exc:
                raise ReviewSuccessorConflict("trusted successor manifest cannot be revalidated.") from exc
            binding = self._binding(
                owner=owner, plan=row["plan_id"], subtask=row["subtask_id"],
                executor=row["executor_agent_id"], reviewer=row["reviewer_agent_id"],
                refs=refs, predecessor_id=row["supersedes_review_id"],
                predecessor_digest=row["supersedes_decision_digest"],
                source_task_id=row["source_task_id"], mission_version=row["mission_version"],
                mission_id=row["mission_id"],
            )
            recomputed_digest = self._manifest_digest(binding=binding, manifest=stored_manifest)
            if current_manifest != stored_manifest or recomputed_digest != row["manifest_digest"]:
                raise ReviewSuccessorConflict("approved successor manifest changed or failed digest verification.")
            if (
                predecessor["plan_id"] != row["plan_id"]
                or predecessor["subtask_id"] != row["subtask_id"]
                or predecessor["decision_digest"] != row["supersedes_decision_digest"]
                or predecessor["source_task_id"] != row["source_task_id"]
                or predecessor["executor_agent_id"] != row["executor_agent_id"]
                or predecessor["mission_version"] != row["mission_version"]
                or predecessor["mission_id"] != row["mission_id"]
                or not self._reviewer_is_eligible(owner, row["reviewer_agent_id"], row["executor_agent_id"])
                or set(json.loads(row["evidence_refs_json"])) & set(predecessor["evidence_refs"])
            ):
                raise ReviewSuccessorConflict("predecessor or fresh evidence scope changed.")
            cursor = db.execute("""
                UPDATE independent_review_successors
                SET status='approved_pending_task', version=version+1,
                    approved_by=?, approved_at=?, updated_at=?
                WHERE owner_id=? AND successor_review_id=? AND version=? AND status='pending_approval'
            """, (owner, now, now, owner, successor, expected_version))
            if cursor.rowcount != 1:
                raise ReviewSuccessorConflict("successor approval lost a concurrent update.")
            updated = db.execute(
                "SELECT * FROM independent_review_successors WHERE successor_review_id=?",
                (successor,),
            ).fetchone()
            event_id = "successor-approved:" + successor + ":" + str(updated["version"])
            event = {
                "actor_id": owner, "action": "independent_review.successor_approved",
                "resource": successor, "predecessor_review_id": updated["supersedes_review_id"],
                "recorded_at": updated["approved_at"],
            }
            db.execute(
                "INSERT OR IGNORE INTO review_successor_audit_outbox(event_id, event_json, created_at) "
                "VALUES (?, ?, ?)",
                (event_id, json.dumps(event, sort_keys=True, separators=(",", ":")), now),
            )
        self.flush_audit_outbox(limit=10)
        return self._read(updated)

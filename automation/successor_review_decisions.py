"""Append-only decisions for successor reviews, bound to predecessor digests."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
from typing import Callable, Iterable

from core.sqlite_file_security import prepare_private_sqlite_path
from automation.successor_review_manifest import (
    SuccessorManifestError, canonical_manifest_digest, normalize_manifest,
    proposal_manifest_binding,
)

_ID = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.:-]{0,99}$")
_SHA = re.compile(r"^[a-f0-9]{64}$")
_TASK = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9_.:-]{0,199}$")
_STATES = frozenset({"verified", "failed", "inconclusive", "evidence_insufficient"})
_MAX_CRITERIA = 20
_MAX_RATIONALE = 1000


class SuccessorDecisionDenied(PermissionError):
    """Trusted review or task scope does not authorize this decision."""


class SuccessorDecisionConflict(RuntimeError):
    """A different immutable decision already exists for this successor."""


@dataclass(frozen=True, slots=True)
class SuccessorCriterionAssessment:
    criterion_id: str
    status: str
    evidence_refs: tuple[str, ...]
    rationale: str
    acceptance_statement: str


@dataclass(frozen=True, slots=True)
class SuccessorReviewDecision:
    decision_id: int
    owner_id: str
    review_id: str
    reviewer_agent_id: str
    reviewer_task_id: str
    plan_id: str
    mission_id: str
    subtask_id: str
    executor_agent_id: str
    supersedes_review_id: str
    supersedes_decision_digest: str
    manifest_digest: str
    outcome: str
    assessments: tuple[SuccessorCriterionAssessment, ...]
    decision_digest: str
    created_at: str


class SuccessorReviewDecisionStore:
    """Record one immutable, independently task-bound successor decision.

    review_scope must derive all values from trusted server-side records and
    authenticate the worker/reviewer binding. It must never accept scope values
    from the model's assessment payload.
    """

    def __init__(
        self, database_path: str, *,
        authorize: Callable[[str, str, str], bool],
        review_scope: Callable[[str, str], dict],
        task_state: Callable[[str, str], str],
        audit: Callable[[dict], None],
    ) -> None:
        for name, callback in (("authorize", authorize), ("review_scope", review_scope),
                               ("task_state", task_state), ("audit", audit)):
            if not callable(callback):
                raise TypeError(f"{name} callback is required")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._authorize, self._review_scope = authorize, review_scope
        self._task_state, self._audit = task_state, audit
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS successor_review_decisions (
                    decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner_id TEXT NOT NULL,
                    review_id TEXT NOT NULL UNIQUE,
                    reviewer_agent_id TEXT NOT NULL,
                    reviewer_task_id TEXT NOT NULL UNIQUE,
                    plan_id TEXT NOT NULL,
                    mission_id TEXT,
                    subtask_id TEXT NOT NULL,
                    executor_agent_id TEXT NOT NULL,
                    supersedes_review_id TEXT NOT NULL,
                    supersedes_decision_digest TEXT NOT NULL,
                    manifest_digest TEXT NOT NULL,
                    outcome TEXT NOT NULL CHECK(outcome IN (
                        'verified','failed','inconclusive','evidence_insufficient'
                    )),
                    assessments_json TEXT NOT NULL,
                    decision_digest TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(successor_review_decisions)")}
            if "mission_id" not in columns:
                db.execute("ALTER TABLE successor_review_decisions ADD COLUMN mission_id TEXT")
            db.execute("""
                CREATE TABLE IF NOT EXISTS successor_review_audit_outbox (
                    event_id TEXT PRIMARY KEY,
                    event_json TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT
                )
            """)
            db.executescript("""
                CREATE TRIGGER IF NOT EXISTS trg_successor_decision_no_update
                BEFORE UPDATE ON successor_review_decisions
                BEGIN SELECT RAISE(ABORT, 'successor decisions are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS trg_successor_decision_no_delete
                BEFORE DELETE ON successor_review_decisions
                BEGIN SELECT RAISE(ABORT, 'successor decisions are immutable'); END;
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        try:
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

    @staticmethod
    def _id(value, field):
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError(f"{field} must be a bounded identifier")
        return value

    @staticmethod
    def _digest(value, field):
        if not isinstance(value, str) or not _SHA.fullmatch(value):
            raise ValueError(f"{field} must be a lowercase SHA-256 digest")
        return value

    def _audit_event(self, actor, review, outcome):
        try:
            self._audit({
                "actor_id": actor, "action": "successor_review.decision",
                "resource": review, "outcome": outcome,
                "recorded_at": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as exc:
            raise SuccessorDecisionDenied("successor decision audit is unavailable") from exc

    def flush_audit_outbox(self, *, limit: int = 50) -> int:
        """Deliver durable decision audit events; callback delivery is retryable."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("limit must be an integer from 1 to 100")
        with self._connect() as db:
            rows = db.execute(
                "SELECT event_id, event_json FROM successor_review_audit_outbox "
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
                        "UPDATE successor_review_audit_outbox SET attempts=attempts+1 WHERE event_id=?",
                        (row["event_id"],),
                    )
                continue
            with self._connect() as db:
                db.execute(
                    "UPDATE successor_review_audit_outbox SET attempts=attempts+1, delivered_at=? "
                    "WHERE event_id=? AND delivered_at IS NULL",
                    (datetime.now(timezone.utc).isoformat(), row["event_id"]),
                )
            delivered += 1
        return delivered

    @staticmethod
    def _outcome(items):
        statuses = {item.status for item in items}
        if "failed" in statuses:
            return "failed"
        if "evidence_insufficient" in statuses:
            return "evidence_insufficient"
        if "inconclusive" in statuses:
            return "inconclusive"
        return "verified"

    def _normalise(self, assessments: Iterable[SuccessorCriterionAssessment], manifest):
        if isinstance(assessments, (str, bytes)):
            raise ValueError("assessments must be structured criterion assessments")
        values = tuple(assessments)
        if not 1 <= len(values) <= _MAX_CRITERIA or len(values) != len(manifest):
            raise ValueError("assessment count must exactly match approved criteria")
        expected = {row[0]: (row[1], row[3]) for row in manifest}
        seen, result = set(), []
        for item in values:
            if not isinstance(item, SuccessorCriterionAssessment):
                raise TypeError("each assessment must be a SuccessorCriterionAssessment")
            cid = self._id(item.criterion_id, "criterion_id")
            if cid in seen or cid not in expected:
                raise ValueError("criterion IDs must exactly match the approved manifest")
            seen.add(cid)
            if item.status not in _STATES:
                raise ValueError("unsupported criterion status")
            if not isinstance(item.evidence_refs, tuple) or not item.evidence_refs:
                raise ValueError("each assessment must cite approved evidence")
            refs = tuple(self._id(x, "evidence_ref") for x in item.evidence_refs)
            if len(set(refs)) != len(refs) or refs != (expected[cid][0],):
                raise ValueError("assessment evidence references must exactly match the approved criterion evidence")
            if item.acceptance_statement != expected[cid][1]:
                raise ValueError("assessment does not bind the exact approved acceptance statement")
            if (
                not isinstance(item.rationale, str) or not item.rationale.strip()
                or len(item.rationale) > _MAX_RATIONALE or "\x00" in item.rationale
                or any(ord(ch) < 32 and ch not in "\n\t" for ch in item.rationale)
            ):
                raise ValueError("rationale must be bounded safe text")
            result.append(SuccessorCriterionAssessment(
                cid, item.status, refs, item.rationale.strip(), item.acceptance_statement,
            ))
        if seen != set(expected):
            raise ValueError("every approved criterion must be assessed exactly once")
        return tuple(sorted(result, key=lambda x: x.criterion_id))

    @staticmethod
    def _read(row):
        if row["mission_id"] is None:
            raise SuccessorDecisionDenied("legacy decision has no canonical mission binding")
        raw = json.loads(row["assessments_json"])
        assessments = tuple(SuccessorCriterionAssessment(
            x["criterion_id"], x["status"], tuple(x["evidence_refs"]),
            x["rationale"], x["acceptance_statement"],
        ) for x in raw)
        return SuccessorReviewDecision(
            row["decision_id"], row["owner_id"], row["review_id"],
            row["reviewer_agent_id"], row["reviewer_task_id"], row["plan_id"],
            row["mission_id"], row["subtask_id"], row["executor_agent_id"], row["supersedes_review_id"],
            row["supersedes_decision_digest"], row["manifest_digest"],
            row["outcome"], assessments, row["decision_digest"], row["created_at"],
        )

    def record(self, *, reviewer_agent_id: str, review_id: str, assessments):
        reviewer = self._id(reviewer_agent_id, "reviewer_agent_id")
        review = self._id(review_id, "review_id")
        try:
            allowed = self._authorize(reviewer, "agent:review:decide", review) is True
        except Exception:
            allowed = False
        if not allowed:
            self._audit_event(reviewer, review, "denied")
            raise SuccessorDecisionDenied("successor review decision is not authorized")
        try:
            scope = self._review_scope(reviewer, review)
        except Exception as exc:
            self._audit_event(reviewer, review, "scope_unavailable")
            raise SuccessorDecisionDenied("trusted successor review scope is unavailable") from exc
        if not isinstance(scope, dict):
            raise SuccessorDecisionDenied("trusted successor review scope is invalid")
        owner = scope.get("owner_id")
        if not isinstance(owner, str) or not owner.strip() or len(owner) > 200 or "\x00" in owner:
            raise SuccessorDecisionDenied("trusted owner scope is invalid")
        owner = owner.strip()
        fields = {
            "reviewer_agent_id": reviewer,
            "plan_id": self._id(scope.get("plan_id"), "plan_id"),
            "mission_id": self._id(scope.get("mission_id"), "mission_id"),
            "subtask_id": self._id(scope.get("subtask_id"), "subtask_id"),
            "executor_agent_id": self._id(scope.get("executor_agent_id"), "executor_agent_id"),
            "supersedes_review_id": self._id(scope.get("supersedes_review_id"), "supersedes_review_id"),
            "supersedes_decision_digest": self._digest(scope.get("supersedes_decision_digest"), "supersedes_decision_digest"),
            "manifest_digest": self._digest(scope.get("manifest_digest"), "manifest_digest"),
        }
        source_task_id = self._id(scope.get("source_task_id"), "source_task_id")
        mission_version = scope.get("mission_version")
        if type(mission_version) is not int or mission_version < 1:
            raise SuccessorDecisionDenied("trusted mission version is invalid")
        task_id = scope.get("reviewer_task_id")
        if not isinstance(task_id, str) or not _TASK.fullmatch(task_id):
            raise SuccessorDecisionDenied("trusted reviewer task binding is invalid")
        if scope.get("review_id") != review or scope.get("reviewer_agent_id") != reviewer:
            raise SuccessorDecisionDenied("reviewer identity or review binding changed")
        if reviewer == fields["executor_agent_id"]:
            raise SuccessorDecisionDenied("reviewer must be independent of the executor")
        manifest_raw = scope.get("evidence_manifest")
        try:
            manifest = normalize_manifest(manifest_raw)
        except (SuccessorManifestError, TypeError, ValueError) as exc:
            raise SuccessorDecisionDenied("trusted successor manifest is invalid") from exc
        successor_refs_for_binding = scope.get("successor_evidence_refs")
        if (
            not isinstance(successor_refs_for_binding, (tuple, list))
            or any(not isinstance(ref, str) or not _ID.fullmatch(ref) for ref in successor_refs_for_binding)
            or len(set(successor_refs_for_binding)) != len(successor_refs_for_binding)
        ):
            raise SuccessorDecisionDenied("approved successor evidence scope is invalid")
        binding = proposal_manifest_binding(
            owner_id=owner,
            plan_id=fields["plan_id"],
            subtask_id=fields["subtask_id"],
            executor_agent_id=fields["executor_agent_id"],
            reviewer_agent_id=reviewer,
            evidence_refs=successor_refs_for_binding,
            supersedes_review_id=fields["supersedes_review_id"],
            supersedes_decision_digest=fields["supersedes_decision_digest"],
            source_task_id=source_task_id,
            mission_version=mission_version,
            mission_id=fields["mission_id"],
        )
        if canonical_manifest_digest(binding=binding, manifest=manifest) != fields["manifest_digest"]:
            raise SuccessorDecisionDenied(
                "trusted review manifest does not match the owner-approved proposal digest"
            )
        # The predecessor must be the exact failed/inconclusive decision being superseded.
        if (
            scope.get("predecessor_decision_digest") != fields["supersedes_decision_digest"]
            or scope.get("predecessor_outcome") not in {"failed", "inconclusive", "evidence_insufficient"}
        ):
            raise SuccessorDecisionDenied("predecessor decision is no longer eligible or its digest changed")
        predecessor_refs = scope.get("predecessor_evidence_refs")
        if not isinstance(predecessor_refs, (tuple, list)):
            raise SuccessorDecisionDenied("predecessor evidence scope is unavailable")
        if set(x[1] for x in manifest) & set(predecessor_refs):
            raise SuccessorDecisionDenied("successor decision must cite fresh evidence")
        successor_refs = scope.get("successor_evidence_refs")
        if not isinstance(successor_refs, (tuple, list)):
            raise SuccessorDecisionDenied("approved successor evidence scope is unavailable")
        if (
            any(not isinstance(ref, str) or not _ID.fullmatch(ref) for ref in successor_refs)
            or len(set(successor_refs)) != len(successor_refs)
            or set(x[1] for x in manifest) != set(successor_refs)
        ):
            raise SuccessorDecisionDenied("successor evidence scope does not match its approved proposal")
        try:
            state = self._task_state(reviewer, task_id)
        except Exception:
            state = None
        if state != "succeeded":
            self._audit_event(reviewer, review, "review_task_not_succeeded")
            raise SuccessorDecisionDenied("reviewer task must be authoritatively succeeded")
        normalised = self._normalise(assessments, manifest)
        outcome = self._outcome(normalised)
        payload = [{
            "criterion_id": x.criterion_id, "status": x.status,
            "evidence_refs": x.evidence_refs, "rationale": x.rationale,
            "acceptance_statement": x.acceptance_statement,
        } for x in normalised]
        canonical_data = {
            "owner_id": owner, "review_id": review, **fields,
            "reviewer_task_id": task_id, "supersedes_review_id": fields["supersedes_review_id"],
            "supersedes_decision_digest": fields["supersedes_decision_digest"],
            "manifest_digest": fields["manifest_digest"], "outcome": outcome,
            "assessments": payload,
        }
        digest = hashlib.sha256(json.dumps(
            canonical_data, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM successor_review_decisions WHERE review_id=?", (review,),
            ).fetchone()
            if existing is not None:
                if existing["decision_digest"] != digest:
                    raise SuccessorDecisionConflict("a different immutable decision already exists")
                result = self._read(existing)
            else:
                try:
                    db.execute("""
                        INSERT INTO successor_review_decisions(
                            owner_id, review_id, reviewer_agent_id, reviewer_task_id,
                            plan_id, mission_id, subtask_id, executor_agent_id, supersedes_review_id,
                            supersedes_decision_digest, manifest_digest, outcome,
                            assessments_json, decision_digest, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        owner, review, reviewer, task_id, fields["plan_id"], fields["mission_id"], fields["subtask_id"],
                        fields["executor_agent_id"], fields["supersedes_review_id"],
                        fields["supersedes_decision_digest"], fields["manifest_digest"],
                        outcome, json.dumps(payload, sort_keys=True, separators=(",", ":")),
                        digest, now,
                    ))
                except sqlite3.IntegrityError as exc:
                    raise SuccessorDecisionConflict("successor decision conflicts with an existing immutable record") from exc
                row = db.execute(
                    "SELECT * FROM successor_review_decisions WHERE review_id=?", (review,),
                ).fetchone()
                result = self._read(row)
            audit_event_id = "successor-decision:" + digest
            audit_payload = {
                "actor_id": reviewer, "action": "successor_review.decision",
                "resource": review, "outcome": outcome,
                "decision_digest": digest, "recorded_at": result.created_at,
            }
            db.execute(
                "INSERT OR IGNORE INTO successor_review_audit_outbox(event_id, event_json, created_at) "
                "VALUES (?, ?, ?)",
                (audit_event_id, json.dumps(audit_payload, sort_keys=True, separators=(",", ":")), now),
            )
        # The committed outbox is authoritative. Sink outages do not turn a
        # committed decision into an apparent failure; delivery is retried.
        self.flush_audit_outbox(limit=10)
        return result

    def get(self, *, owner_id: str, review_id: str):
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200 or "\x00" in owner_id:
            raise ValueError("owner_id must be bounded non-empty text")
        owner = owner_id.strip()
        review = self._id(review_id, "review_id")
        try:
            allowed = self._authorize(owner, "agent:review:read", review) is True
        except Exception:
            allowed = False
        if not allowed:
            raise SuccessorDecisionDenied("successor decision read is not authorized")
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM successor_review_decisions WHERE owner_id=? AND review_id=?",
                (owner, review),
            ).fetchone()
        if row is None:
            raise KeyError("successor review decision not found")
        return self._read(row)

"""Append-only, task-bound decisions from independent reviewers.

This ledger records a structured assessment produced by a trusted reviewer-worker
adapter. It does not itself decide semantic correctness or update mission state.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
import uuid
from typing import Callable, Iterable

from core.sqlite_file_security import prepare_private_sqlite_path

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_TASK_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_CRITERION_STATES = frozenset({"verified", "failed", "inconclusive", "evidence_insufficient"})
_DECISION_STATES = frozenset({"verified", "failed", "inconclusive", "evidence_insufficient"})
_MAX_CRITERIA = 20
_MAX_RATIONALE = 1000


class IndependentReviewDecisionDenied(PermissionError):
    """The caller or reviewer task is not authorized to record a decision."""


class IndependentReviewDecisionConflict(RuntimeError):
    """A decision already exists or the immutable review scope changed."""


@dataclass(frozen=True, slots=True)
class ReviewCriterionAssessment:
    criterion_id: str
    status: str
    evidence_refs: tuple[str, ...]
    rationale: str
    acceptance_statement: str | None = None


@dataclass(frozen=True, slots=True)
class IndependentReviewDecision:
    decision_id: int
    owner_id: str
    review_id: str
    reviewer_agent_id: str
    reviewer_task_id: str
    manifest_digest: str
    outcome: str
    assessments: tuple[ReviewCriterionAssessment, ...]
    decision_digest: str
    created_at: str


class IndependentReviewDecisionStore:
    """Persist one immutable decision for the exact approved reviewer task.

    review_scope is a trusted application callback. It must return the current
    owner, reviewer ID, reviewer task ID, approved manifest digest, and criterion
    manifest for this review. It must not trust worker-supplied scope values.
    """

    def __init__(
        self, database_path: str, *,
        authorize: Callable[[str, str, str], bool],
        review_scope: Callable[[str, str], dict],
        task_state: Callable[[str, str], str],
        audit: Callable[[dict], None],
    ) -> None:
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be non-empty text.")
        for name, callback in (
            ("authorize", authorize), ("review_scope", review_scope),
            ("task_state", task_state), ("audit", audit),
        ):
            if not callable(callback):
                raise TypeError(f"{name} callback is required.")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._authorize, self._review_scope = authorize, review_scope
        self._task_state, self._audit = task_state, audit
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS independent_review_decisions (
                    decision_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    owner_id TEXT NOT NULL,
                    review_id TEXT NOT NULL UNIQUE,
                    reviewer_agent_id TEXT NOT NULL,
                    reviewer_task_id TEXT NOT NULL UNIQUE,
                    manifest_digest TEXT NOT NULL,
                    outcome TEXT NOT NULL CHECK(outcome IN (
                        'verified','failed','inconclusive','evidence_insufficient'
                    )),
                    assessments_json TEXT NOT NULL,
                    decision_digest TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_review_decisions_owner_created
                ON independent_review_decisions(owner_id, created_at DESC)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS independent_review_decision_audit_outbox (
                    event_id TEXT PRIMARY KEY,
                    actor_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    recorded_at TEXT NOT NULL,
                    delivered_at TEXT
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_review_decision_audit_pending
                ON independent_review_decision_audit_outbox(delivered_at, recorded_at)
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

    @staticmethod
    def _owner(value: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
            raise ValueError("owner_id must be bounded non-empty text.")
        return value.strip()

    @staticmethod
    def _identifier(value: str, field: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError(f"{field} must be a bounded identifier.")
        return value

    @staticmethod
    def _queue_audit_event(db: sqlite3.Connection, actor: str, review_id: str, outcome: str) -> None:
        db.execute("""
            INSERT INTO independent_review_decision_audit_outbox(
                event_id, actor_id, action, resource, outcome, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?)
        """, (
            uuid.uuid4().hex, actor, "independent_review.decision", review_id,
            outcome, datetime.now(timezone.utc).isoformat(),
        ))

    def _audit_event(self, actor: str, review_id: str, outcome: str) -> None:
        # Queue non-decision audit events durably; delivery is independently retryable.
        with self._connect() as db:
            self._queue_audit_event(db, actor, review_id, outcome)
        self.flush_audit_outbox()

    def flush_audit_outbox(self, *, limit: int = 100) -> int:
        """Deliver pending audit events at least once; sinks must deduplicate event_id."""
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer between 1 and 1000.")
        with self._connect() as db:
            rows = db.execute("""
                SELECT event_id, actor_id, action, resource, outcome, recorded_at
                FROM independent_review_decision_audit_outbox
                WHERE delivered_at IS NULL
                ORDER BY recorded_at, event_id LIMIT ?
            """, (limit,)).fetchall()
        delivered = 0
        for row in rows:
            event = dict(row)
            try:
                self._audit(event)
            except Exception:
                # A crash after sink acceptance can cause a duplicate; event_id is stable.
                break
            with self._connect() as db:
                db.execute("""
                    UPDATE independent_review_decision_audit_outbox
                    SET delivered_at=?
                    WHERE event_id=? AND delivered_at IS NULL
                """, (datetime.now(timezone.utc).isoformat(), row["event_id"]))
            delivered += 1
        return delivered

    @staticmethod
    def _normalise_assessments(
        assessments: Iterable[ReviewCriterionAssessment], manifest: tuple[tuple[str, str, str, str], ...],
    ) -> tuple[ReviewCriterionAssessment, ...]:
        if isinstance(assessments, (str, bytes)):
            raise ValueError("assessments must be a sequence of criterion assessments.")
        try:
            values = tuple(assessments)
        except TypeError as exc:
            raise ValueError("assessments must be iterable.") from exc
        if not 1 <= len(values) <= _MAX_CRITERIA or len(values) != len(manifest):
            raise ValueError("assessment count must exactly match the approved criteria.")
        expected = {criterion_id: (evidence_ref, statement) for criterion_id, evidence_ref, _digest, statement in manifest}
        seen: set[str] = set()
        normalised: list[ReviewCriterionAssessment] = []
        for item in values:
            if not isinstance(item, ReviewCriterionAssessment):
                raise TypeError("each assessment must be a ReviewCriterionAssessment.")
            criterion_id = IndependentReviewDecisionStore._identifier(item.criterion_id, "criterion_id")
            if criterion_id in seen or criterion_id not in expected:
                raise ValueError("assessment criterion IDs must exactly match the approved manifest.")
            seen.add(criterion_id)
            if not isinstance(item.status, str) or item.status not in _CRITERION_STATES:
                raise ValueError("unsupported criterion assessment status.")
            if not isinstance(item.evidence_refs, tuple) or not item.evidence_refs:
                raise ValueError("each assessment must cite at least one evidence reference.")
            refs = tuple(sorted(set(
                IndependentReviewDecisionStore._identifier(ref, "evidence_ref")
                for ref in item.evidence_refs
            )))
            if expected[criterion_id][0] not in refs:
                raise ValueError("assessment must cite its approved criterion evidence reference.")
            if item.acceptance_statement != expected[criterion_id][1]:
                raise ValueError("assessment must bind the exact approved acceptance statement")
            if not isinstance(item.rationale, str) or not item.rationale.strip() or len(item.rationale) > _MAX_RATIONALE or "\x00" in item.rationale:
                raise ValueError("rationale must be non-empty bounded text.")
            normalised.append(ReviewCriterionAssessment(
                criterion_id, item.status, refs, item.rationale.strip(), item.acceptance_statement,
            ))
        if seen != set(expected):
            raise ValueError("every approved criterion must have exactly one assessment.")
        return tuple(sorted(normalised, key=lambda item: item.criterion_id))

    @staticmethod
    def _derive_outcome(assessments: tuple[ReviewCriterionAssessment, ...]) -> str:
        statuses = {item.status for item in assessments}
        if "failed" in statuses:
            return "failed"
        if "evidence_insufficient" in statuses:
            return "evidence_insufficient"
        if "inconclusive" in statuses:
            return "inconclusive"
        return "verified"

    @staticmethod
    def _read(row: sqlite3.Row) -> IndependentReviewDecision:
        items = json.loads(row["assessments_json"])
        assessments = tuple(ReviewCriterionAssessment(
            item["criterion_id"], item["status"], tuple(item["evidence_refs"]), item["rationale"], item.get("acceptance_statement"),
        ) for item in items)
        return IndependentReviewDecision(
            row["decision_id"], row["owner_id"], row["review_id"],
            row["reviewer_agent_id"], row["reviewer_task_id"],
            row["manifest_digest"], row["outcome"], assessments,
            row["decision_digest"], row["created_at"],
        )

    def record(
        self, *, reviewer_agent_id: str, review_id: str,
        assessments: Iterable[ReviewCriterionAssessment],
    ) -> IndependentReviewDecision:
        reviewer = self._identifier(reviewer_agent_id, "reviewer_agent_id")
        review = self._identifier(review_id, "review_id")
        try:
            authorized = self._authorize(reviewer, "agent:review:decide", review) is True
        except Exception:
            authorized = False
        if not authorized:
            self._audit_event(reviewer, review, "denied")
            raise IndependentReviewDecisionDenied("review decision is not authorized.")

        try:
            scope = self._review_scope(reviewer, review)
        except Exception as exc:
            self._audit_event(reviewer, review, "scope_unavailable")
            raise IndependentReviewDecisionDenied("approved review scope is unavailable.") from exc
        if not isinstance(scope, dict):
            raise IndependentReviewDecisionDenied("trusted review scope is invalid.")
        owner = self._owner(scope.get("owner_id"))
        scoped_reviewer = self._identifier(scope.get("reviewer_agent_id"), "reviewer_agent_id")
        task_id = scope.get("reviewer_task_id")
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise IndependentReviewDecisionDenied("reviewer task identity is invalid.")
        digest = scope.get("manifest_digest")
        if (
            scoped_reviewer != reviewer or not isinstance(digest, str)
            or not _SHA256.fullmatch(digest)
        ):
            raise IndependentReviewDecisionDenied("reviewer identity or manifest digest does not match.")
        manifest_raw = scope.get("evidence_manifest")
        if not isinstance(manifest_raw, (list, tuple)) or not 1 <= len(manifest_raw) <= _MAX_CRITERIA:
            raise IndependentReviewDecisionDenied("approved review manifest is invalid.")
        manifest = tuple(sorted(tuple(item) for item in manifest_raw))
        if any(
            len(item) != 4 or not _ID.fullmatch(item[0]) or not _ID.fullmatch(item[1])
            or not isinstance(item[2], str) or not _SHA256.fullmatch(item[2])
            or not isinstance(item[3], str) or not item[3].strip() or len(item[3]) > 1000
            or "\x00" in item[3] or any(ord(char) < 32 and char not in "\n\t" for char in item[3])
            for item in manifest
        ):
            raise IndependentReviewDecisionDenied("approved review manifest is malformed.")
        try:
            task_state = self._task_state(reviewer, task_id)
        except Exception:
            task_state = None
        if task_state != "succeeded":
            self._audit_event(reviewer, review, "review_task_not_succeeded")
            raise IndependentReviewDecisionDenied("reviewer task must be authoritatively succeeded.")
        normalised = self._normalise_assessments(assessments, manifest)
        outcome = self._derive_outcome(normalised)
        canonical_assessments = [
            {
                "criterion_id": item.criterion_id, "status": item.status,
                "evidence_refs": item.evidence_refs, "rationale": item.rationale,
                "acceptance_statement": item.acceptance_statement,
            } for item in normalised
        ]
        canonical = json.dumps({
            "owner_id": owner, "review_id": review, "reviewer_agent_id": reviewer,
            "reviewer_task_id": task_id, "manifest_digest": digest,
            "outcome": outcome, "assessments": canonical_assessments,
        }, sort_keys=True, separators=(",", ":"))
        decision_digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM independent_review_decisions WHERE review_id=?",
                (review,),
            ).fetchone()
            if existing is not None:
                if existing["decision_digest"] != decision_digest:
                    raise IndependentReviewDecisionConflict("an immutable decision already exists for this review.")
                decision = self._read(existing)
                self._queue_audit_event(db, reviewer, review, "idempotent_replay")
            else:
                try:
                    db.execute("""
                        INSERT INTO independent_review_decisions(
                            owner_id, review_id, reviewer_agent_id, reviewer_task_id,
                            manifest_digest, outcome, assessments_json, decision_digest, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        owner, review, reviewer, task_id, digest, outcome,
                        json.dumps(canonical_assessments, sort_keys=True, separators=(",", ":")),
                        decision_digest, now,
                    ))
                except sqlite3.IntegrityError as exc:
                    raise IndependentReviewDecisionConflict("review decision scope conflicts with an existing record.") from exc
                row = db.execute(
                    "SELECT * FROM independent_review_decisions WHERE review_id=?", (review,),
                ).fetchone()
                decision = self._read(row)
                # Decision and audit intent are committed atomically.
                self._queue_audit_event(db, reviewer, review, "recorded")
        self.flush_audit_outbox()
        return decision

    def get(self, *, owner_id: str, review_id: str) -> IndependentReviewDecision:
        owner = self._owner(owner_id)
        review = self._identifier(review_id, "review_id")
        try:
            allowed = self._authorize(owner, "agent:review:read", review) is True
        except Exception:
            allowed = False
        if not allowed:
            raise IndependentReviewDecisionDenied("review decision read is not authorized.")
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM independent_review_decisions WHERE owner_id=? AND review_id=?",
                (owner, review),
            ).fetchone()
        if row is None:
            raise KeyError("independent review decision not found.")
        return self._read(row)

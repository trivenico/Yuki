"""Independent specialist review records for immutable mission evidence snapshots.

Review dispositions are structured observations, not votes or approvals. A
separate trusted application workflow remains responsible for human approval.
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

_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
_REVIEWER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")
_DISPOSITIONS = {"agree", "disagree", "needs_more_evidence"}
_MAX_RATIONALE = 4000
_MAX_REFERENCES = 20


class MissionReviewConflict(RuntimeError):
    """An immutable review or idempotency key conflicts with prior state."""


class MissionReviewStore:
    """Persist independent, owner-scoped specialist assessments of a snapshot."""

    def __init__(
        self,
        evidence_store: MissionEvidenceStore,
        *,
        authorize: Callable[[str, str, str], bool],
        reviewer_authorized: Callable[[str, str, str, str], bool],
        reviewer_assignment_check: Callable[[str, str, str, str], bool] | None = None,
    ):
        if not isinstance(evidence_store, MissionEvidenceStore):
            raise TypeError("evidence_store must be a MissionEvidenceStore")
        if not callable(authorize) or not callable(reviewer_authorized):
            raise TypeError("explicit review and reviewer authorization callbacks are required")
        self.evidence = evidence_store
        self.database_path = evidence_store.database_path
        self._authorize = authorize
        self._reviewer_authorized = reviewer_authorized
        if reviewer_assignment_check is not None and not callable(reviewer_assignment_check):
            raise TypeError("reviewer_assignment_check must be callable")
        self._reviewer_assignment_check = reviewer_assignment_check
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_specialist_reviews (
                    review_id TEXT PRIMARY KEY,
                    mission_id TEXT NOT NULL,
                    snapshot_id TEXT NOT NULL REFERENCES mission_evidence_snapshots(snapshot_id),
                    owner_id TEXT NOT NULL,
                    reviewer_agent_id TEXT NOT NULL,
                    disposition TEXT NOT NULL CHECK(disposition IN
                        ('agree','disagree','needs_more_evidence')),
                    rationale TEXT NOT NULL,
                    evidence_refs_json TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_sha256 TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(snapshot_id, reviewer_agent_id),
                    UNIQUE(mission_id, owner_id, idempotency_key)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_mission_reviews_snapshot
                ON mission_specialist_reviews(snapshot_id, created_at, review_id)
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS mission_specialist_reviews_no_update
                BEFORE UPDATE ON mission_specialist_reviews BEGIN
                    SELECT RAISE(ABORT, 'mission specialist reviews are append-only');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS mission_specialist_reviews_no_delete
                BEFORE DELETE ON mission_specialist_reviews BEGIN
                    SELECT RAISE(ABORT, 'mission specialist reviews are append-only');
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
    def _identity(value: str, field: str, pattern: re.Pattern) -> str:
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise ValueError(f"{field} is invalid")
        return value

    def _require(self, actor_id: str, action: str, mission_id: str) -> None:
        try:
            allowed = self._authorize(actor_id, action, mission_id)
        except Exception as exc:
            raise PermissionError("mission review authorization is unavailable") from exc
        if allowed is not True:
            raise PermissionError("mission review action is not authorized")

    def submit(
        self, *, actor_id: str, snapshot_id: str, reviewer_agent_id: str,
        disposition: str, rationale: str, evidence_refs: tuple[str, ...] | list[str],
        idempotency_key: str,
    ) -> dict[str, Any]:
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or any(ord(ch) < 32 or ord(ch) == 127 for ch in actor_id):
            raise ValueError("actor_id must be bounded non-empty text")
        actor = actor_id.strip()
        reviewer = self._identity(reviewer_agent_id, "reviewer_agent_id", _REVIEWER)
        key = self._identity(idempotency_key, "idempotency_key", _KEY)
        if disposition not in _DISPOSITIONS:
            raise ValueError("unsupported review disposition")
        if (not isinstance(rationale, str) or not rationale.strip()
                or len(rationale) > _MAX_RATIONALE or "\x00" in rationale):
            raise ValueError("rationale must be bounded non-empty text")
        if not isinstance(evidence_refs, (tuple, list)) or len(evidence_refs) > _MAX_REFERENCES:
            raise ValueError("evidence_refs must contain at most 20 references")
        refs = tuple(sorted(set(
            self._identity(ref, "evidence reference", re.compile(r"^[A-Za-z0-9_.:-]{1,100}$"))
            for ref in evidence_refs
        )))
        snapshot_record = self.evidence.get(actor_id=actor, snapshot_id=snapshot_id)
        snapshot = snapshot_record["snapshot"]
        mission_id = snapshot["mission_id"]
        self._require(actor, "mission:review:submit", mission_id)
        contributors = {item["specialist"] for item in snapshot["findings"]}
        if reviewer in contributors:
            raise PermissionError("reviewer must be independent of snapshot contributors")
        try:
            reviewer_allowed = self._reviewer_authorized(actor, mission_id, reviewer, snapshot_id)
        except Exception as exc:
            raise PermissionError("reviewer assignment is unavailable") from exc
        if reviewer_allowed is not True:
            raise PermissionError("reviewer is not authorized for this mission snapshot")
        if self._reviewer_assignment_check is not None:
            try:
                assigned = self._reviewer_assignment_check(actor, mission_id, snapshot_id, reviewer)
            except Exception as exc:
                raise PermissionError("reviewer assignment check is unavailable") from exc
            if assigned is not True:
                raise PermissionError("reviewer has no active assignment for this snapshot")
        allowed_refs = {
            value
            for item in snapshot["findings"]
            for value in (item["subtask_id"], item["task_id"])
        }
        if any(ref not in allowed_refs for ref in refs):
            raise ValueError("review evidence reference is outside the snapshot")
        request = {
            "snapshot_id": snapshot_id, "reviewer_agent_id": reviewer,
            "disposition": disposition, "rationale": rationale,
            "evidence_refs": refs,
        }
        encoded = json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            replay = db.execute("""
                SELECT review_id,request_sha256 FROM mission_specialist_reviews
                WHERE mission_id=? AND owner_id=? AND idempotency_key=?
            """, (mission_id, actor, key)).fetchone()
            if replay:
                if replay["request_sha256"] != digest:
                    raise MissionReviewConflict("review idempotency key reused with different content")
                return {"review_id": replay["review_id"], "replayed": True}
            existing = db.execute("""
                SELECT review_id FROM mission_specialist_reviews
                WHERE snapshot_id=? AND reviewer_agent_id=?
            """, (snapshot_id, reviewer)).fetchone()
            if existing:
                raise MissionReviewConflict("reviewer has already submitted an immutable review")
            review_id = uuid4().hex
            db.execute("""
                INSERT INTO mission_specialist_reviews
                (review_id,mission_id,snapshot_id,owner_id,reviewer_agent_id,
                 disposition,rationale,evidence_refs_json,idempotency_key,request_sha256)
                VALUES(?,?,?,?,?,?,?,?,?,?)
            """, (review_id, mission_id, snapshot_id, actor, reviewer,
                  disposition, rationale, json.dumps(refs), key, digest))
            return {"review_id": review_id, "replayed": False}

    def report(self, *, actor_id: str, snapshot_id: str) -> dict[str, Any]:
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or any(ord(ch) < 32 or ord(ch) == 127 for ch in actor_id):
            raise ValueError("actor_id must be bounded non-empty text")
        actor = actor_id.strip()
        snapshot_record = self.evidence.get(actor_id=actor, snapshot_id=snapshot_id)
        mission_id = snapshot_record["snapshot"]["mission_id"]
        self._require(actor, "mission:review:read", mission_id)
        with self._connect() as db:
            rows = db.execute("""
                SELECT review_id,reviewer_agent_id,disposition,rationale,
                       evidence_refs_json,created_at
                FROM mission_specialist_reviews
                WHERE snapshot_id=? AND owner_id=?
                ORDER BY created_at,review_id LIMIT 50
            """, (snapshot_id, actor)).fetchall()
        reviews = [{
            "review_id": row["review_id"],
            "reviewer_agent_id": row["reviewer_agent_id"],
            "disposition": row["disposition"],
            "rationale": row["rationale"],
            "evidence_refs": json.loads(row["evidence_refs_json"]),
            "created_at": row["created_at"],
        } for row in rows]
        dispositions = {item["disposition"] for item in reviews}
        if not reviews:
            status = "awaiting_independent_review"
        elif "disagree" in dispositions:
            status = "conflicting_assessments"
        elif "needs_more_evidence" in dispositions:
            status = "additional_evidence_requested"
        elif len(reviews) == 1:
            status = "single_independent_review_no_approval_granted"
        else:
            status = "reviewers_agree_no_approval_granted"
        return {
            "snapshot_id": snapshot_id,
            "mission_id": mission_id,
            "review_count": len(reviews),
            "status": status,
            "reviews": reviews,
            "consensus_is_not_truth": True,
            "approval_granted": False,
            "human_review_required": True,
        }

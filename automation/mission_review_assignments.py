"""Durable, owner-scoped independent reviewer assignments.

Assignments identify who may review a snapshot; they never create a review,
choose a disposition, or grant approval. Delivery remains a host responsibility.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import re
import sqlite3
from typing import Callable, Iterable
from uuid import uuid4

from automation.mission_evidence_store import MissionEvidenceStore
from automation.mission_review_store import MissionReviewStore

_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
_REVIEWER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")


class MissionReviewAssignmentConflict(RuntimeError):
    """An assignment replay or reviewer assignment conflicts with durable state."""


class MissionReviewAssignmentStore:
    def __init__(
        self, evidence: MissionEvidenceStore, reviews: MissionReviewStore, *,
        authorize: Callable[[str, str, str], bool],
    ):
        if not isinstance(evidence, MissionEvidenceStore) or not isinstance(reviews, MissionReviewStore):
            raise TypeError("concrete evidence and review stores are required")
        if reviews.evidence is not evidence or reviews.database_path != evidence.database_path:
            raise ValueError("review assignment stores must share exact evidence/review stores")
        if not callable(authorize):
            raise TypeError("trusted assignment authorization callback is required")
        self.evidence, self.reviews = evidence, reviews
        self.database_path = evidence.database_path
        self._authorize = authorize
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_review_assignments (
                    assignment_id TEXT PRIMARY KEY,
                    snapshot_id TEXT NOT NULL REFERENCES mission_evidence_snapshots(snapshot_id),
                    mission_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    reviewer_agent_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_sha256 TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(snapshot_id, reviewer_agent_id),
                    UNIQUE(mission_id, owner_id, idempotency_key, reviewer_agent_id)
                )
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS mission_review_assignments_no_update
                BEFORE UPDATE ON mission_review_assignments BEGIN
                    SELECT RAISE(ABORT, 'mission review assignments are append-only');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS mission_review_assignments_no_delete
                BEFORE DELETE ON mission_review_assignments BEGIN
                    SELECT RAISE(ABORT, 'mission review assignments are append-only');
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

    def _require(self, actor: str, mission: str) -> None:
        try:
            allowed = self._authorize(actor, "mission:review:assign", mission)
        except Exception as exc:
            raise PermissionError("review assignment authorization unavailable") from exc
        if allowed is not True:
            raise PermissionError("review assignment denied")

    def assign(
        self, *, actor_id: str, snapshot_id: str,
        reviewer_agent_ids: Iterable[str], idempotency_key: str,
    ) -> dict:
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200 or any(ord(c) < 32 or ord(c) == 127 for c in actor_id):
            raise ValueError("actor_id is invalid")
        actor = actor_id.strip()
        if not isinstance(idempotency_key, str) or not _KEY.fullmatch(idempotency_key):
            raise ValueError("idempotency_key is invalid")
        if isinstance(reviewer_agent_ids, (str, bytes)):
            raise ValueError("reviewers must be an iterable of reviewer IDs")
        reviewers = tuple(reviewer_agent_ids)
        if not 1 <= len(reviewers) <= 10:
            raise ValueError("between 1 and 10 reviewers are required")
        if any(not isinstance(x, str) or not _REVIEWER.fullmatch(x) for x in reviewers):
            raise ValueError("reviewer identity is invalid")
        if len(set(reviewers)) != len(reviewers):
            raise ValueError("reviewer identities must be unique")
        reviewers = tuple(sorted(reviewers))
        snapshot_record = self.evidence.get(actor_id=actor, snapshot_id=snapshot_id)
        snapshot = snapshot_record["snapshot"]
        mission = snapshot["mission_id"]
        self._require(actor, mission)
        contributors = {item["specialist"] for item in snapshot["findings"]}
        for reviewer in reviewers:
            if reviewer in contributors:
                raise PermissionError("reviewer must be independent of snapshot contributors")
            try:
                permitted = self.reviews._reviewer_authorized(actor, mission, reviewer, snapshot_id)
            except Exception as exc:
                raise PermissionError("reviewer eligibility is unavailable") from exc
            if permitted is not True:
                raise PermissionError("reviewer is not eligible for this mission snapshot")
        request = {"snapshot_id": snapshot_id, "reviewers": reviewers}
        digest = hashlib.sha256(json.dumps(
            request, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode()).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            replay = db.execute("""
                SELECT request_sha256 FROM mission_review_assignments
                WHERE mission_id=? AND owner_id=? AND idempotency_key=?
            """, (mission, actor, idempotency_key)).fetchone()
            if replay:
                if replay["request_sha256"] != digest:
                    raise MissionReviewAssignmentConflict("assignment idempotency key conflict")
                rows = db.execute("""
                    SELECT reviewer_agent_id,assignment_id FROM mission_review_assignments
                    WHERE snapshot_id=? AND owner_id=? AND idempotency_key=?
                    ORDER BY reviewer_agent_id
                """, (snapshot_id, actor, idempotency_key)).fetchall()
                return {"assignments": [dict(row) for row in rows], "replayed": True}
            for reviewer in reviewers:
                existing = db.execute("""
                    SELECT 1 FROM mission_review_assignments
                    WHERE snapshot_id=? AND reviewer_agent_id=?
                """, (snapshot_id, reviewer)).fetchone()
                submitted = db.execute("""
                    SELECT 1 FROM mission_specialist_reviews
                    WHERE snapshot_id=? AND reviewer_agent_id=?
                """, (snapshot_id, reviewer)).fetchone()
                if existing or submitted:
                    raise MissionReviewAssignmentConflict("reviewer already assigned or submitted")
            assignments = []
            for reviewer in reviewers:
                assignment_id = uuid4().hex
                db.execute("""
                    INSERT INTO mission_review_assignments
                    (assignment_id,snapshot_id,mission_id,owner_id,reviewer_agent_id,
                     idempotency_key,request_sha256)
                    VALUES(?,?,?,?,?,?,?)
                """, (assignment_id, snapshot_id, mission, actor, reviewer, idempotency_key, digest))
                assignments.append({"assignment_id": assignment_id, "reviewer_agent_id": reviewer})
            return {"assignments": assignments, "replayed": False}

    def get_idempotent_replay(
        self, *, actor_id: str, snapshot_id: str, idempotency_key: str,
        expected_count: int,
    ) -> dict | None:
        if not isinstance(idempotency_key, str) or not _KEY.fullmatch(idempotency_key):
            raise ValueError("idempotency_key is invalid")
        if type(expected_count) is not int or not 1 <= expected_count <= 10:
            raise ValueError("expected_count must be between 1 and 10")
        snapshot = self.evidence.get(actor_id=actor_id, snapshot_id=snapshot_id)["snapshot"]
        self._require(actor_id, snapshot["mission_id"])
        with self._connect() as db:
            rows = db.execute("""
                SELECT assignment_id,reviewer_agent_id,idempotency_key
                FROM mission_review_assignments
                WHERE mission_id=? AND owner_id=? AND snapshot_id=?
                  AND idempotency_key=?
                ORDER BY reviewer_agent_id LIMIT 10
            """, (snapshot["mission_id"], actor_id, snapshot_id, idempotency_key)).fetchall()
        if not rows:
            return None
        if len(rows) != expected_count:
            raise MissionReviewAssignmentConflict("assignment idempotency key reused with a different reviewer count")
        return {
            "assignments": [
                {"assignment_id": row["assignment_id"], "reviewer_agent_id": row["reviewer_agent_id"]}
                for row in rows
            ],
            "replayed": True,
        }

    def is_assigned(self, *, actor_id: str, snapshot_id: str, reviewer_agent_id: str) -> bool:
        snapshot = self.evidence.get(actor_id=actor_id, snapshot_id=snapshot_id)["snapshot"]
        with self._connect() as db:
            row = db.execute("""
                SELECT 1 FROM mission_review_assignments
                WHERE owner_id=? AND snapshot_id=? AND reviewer_agent_id=?
            """, (actor_id, snapshot_id, reviewer_agent_id)).fetchone()
        return row is not None

    def list_assignments(self, *, actor_id: str, snapshot_id: str) -> tuple[dict, ...]:
        snapshot = self.evidence.get(actor_id=actor_id, snapshot_id=snapshot_id)["snapshot"]
        self._require(actor_id, snapshot["mission_id"])
        with self._connect() as db:
            rows = db.execute("""
                SELECT assignment_id,reviewer_agent_id,created_at
                FROM mission_review_assignments
                WHERE owner_id=? AND snapshot_id=? ORDER BY created_at,reviewer_agent_id
                LIMIT 10
            """, (actor_id, snapshot_id)).fetchall()
        return tuple(dict(row) for row in rows)


class MissionReviewAssignmentCoordinator:
    """Resolve and persist a bounded independent reviewer roster using host policy."""

    def __init__(
        self, assignments: MissionReviewAssignmentStore, *,
        resolve_candidates: Callable[[str, str, str], Iterable[str]],
    ):
        if not isinstance(assignments, MissionReviewAssignmentStore):
            raise TypeError("a concrete MissionReviewAssignmentStore is required")
        if not callable(resolve_candidates):
            raise TypeError("trusted reviewer candidate resolver is required")
        self.assignments = assignments
        self._resolve = resolve_candidates

    def assign_independent_reviewers(
        self, *, actor_id: str, snapshot_id: str,
        required_count: int = 2, idempotency_key: str,
    ) -> dict:
        if type(required_count) is not int or not 1 <= required_count <= 10:
            raise ValueError("required_count must be between 1 and 10")
        snapshot_record = self.assignments.evidence.get(
            actor_id=actor_id, snapshot_id=snapshot_id,
        )
        snapshot = snapshot_record["snapshot"]
        mission_id = snapshot["mission_id"]
        self.assignments._require(actor_id, mission_id)
        replay = self.assignments.get_idempotent_replay(
            actor_id=actor_id, snapshot_id=snapshot_id,
            idempotency_key=idempotency_key, expected_count=required_count,
        )
        if replay is not None:
            return replay
        contributors = {item["specialist"] for item in snapshot["findings"]}
        assigned = {
            item["reviewer_agent_id"]
            for item in self.assignments.list_assignments(
                actor_id=actor_id, snapshot_id=snapshot_id,
            )
        }
        reviewed = {
            item["reviewer_agent_id"]
            for item in self.assignments.reviews.report(
                actor_id=actor_id, snapshot_id=snapshot_id,
            )["reviews"]
        }
        try:
            candidates = self._resolve(actor_id, mission_id, snapshot_id)
            from itertools import islice
            bounded = list(islice(iter(candidates), 51))
        except Exception as exc:
            raise PermissionError("reviewer candidate resolution unavailable") from exc
        if len(bounded) > 50:
            raise ValueError("reviewer candidate resolver exceeded its 50-candidate bound")
        selected = []
        seen = set()
        for candidate in bounded:
            if not isinstance(candidate, str) or not _REVIEWER.fullmatch(candidate):
                raise ValueError("reviewer candidate resolver returned an invalid identity")
            if candidate in seen:
                continue
            seen.add(candidate)
            if candidate in contributors or candidate in assigned or candidate in reviewed:
                continue
            try:
                eligible = self.assignments.reviews._reviewer_authorized(
                    actor_id, mission_id, candidate, snapshot_id,
                )
            except Exception as exc:
                raise PermissionError("reviewer eligibility check unavailable") from exc
            if eligible is True:
                selected.append(candidate)
                if len(selected) == required_count:
                    break
        if len(selected) != required_count:
            raise MissionReviewAssignmentConflict("insufficient eligible independent reviewers")
        return self.assignments.assign(
            actor_id=actor_id, snapshot_id=snapshot_id,
            reviewer_agent_ids=selected, idempotency_key=idempotency_key,
        )

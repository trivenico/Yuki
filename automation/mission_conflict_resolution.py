"""Human conflict-resolution records for specialist mission reviews.

A resolution records a human disposition; it never edits source evidence or
specialist reviews, and it does not imply external verification.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import re
import sqlite3
from typing import Any, Callable
from uuid import uuid4

from automation.mission_review_store import MissionReviewStore

_KEY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
_REVIEW_ID = re.compile(r"^[0-9a-f]{32}$")
_DECISIONS = {"select_assessment", "request_more_evidence", "defer"}
_MAX_RATIONALE = 4000


class MissionResolutionConflict(RuntimeError):
    """An immutable resolution or idempotency key conflicts with prior state."""


class MissionConflictResolutionStore:
    """Append-only human decisions over conflicting independent assessments."""

    def __init__(
        self,
        review_store: MissionReviewStore,
        *,
        authorize: Callable[[str, str, str], bool],
        human_authorized: Callable[[str, str, str], bool],
    ):
        if not isinstance(review_store, MissionReviewStore):
            raise TypeError("review_store must be a MissionReviewStore")
        if not callable(authorize) or not callable(human_authorized):
            raise TypeError("explicit resolution and human authorization callbacks are required")
        self.reviews = review_store
        self.evidence = review_store.evidence
        self.database_path = review_store.database_path
        self._authorize = authorize
        self._human_authorized = human_authorized
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS mission_conflict_resolutions (
                    resolution_id TEXT PRIMARY KEY,
                    snapshot_id TEXT NOT NULL,
                    mission_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    approver_id TEXT NOT NULL,
                    decision TEXT NOT NULL CHECK(decision IN
                        ('select_assessment','request_more_evidence','defer')),
                    selected_review_id TEXT,
                    rationale TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    request_sha256 TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(mission_id, owner_id, idempotency_key)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_mission_resolutions_snapshot
                ON mission_conflict_resolutions(snapshot_id, created_at, resolution_id)
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS mission_conflict_resolutions_no_update
                BEFORE UPDATE ON mission_conflict_resolutions BEGIN
                    SELECT RAISE(ABORT, 'mission conflict resolutions are append-only');
                END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS mission_conflict_resolutions_no_delete
                BEFORE DELETE ON mission_conflict_resolutions BEGIN
                    SELECT RAISE(ABORT, 'mission conflict resolutions are append-only');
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
    def _actor(value: str) -> str:
        if (not isinstance(value, str) or not value.strip() or len(value) > 200
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
            raise ValueError("approver_id must be bounded non-empty text")
        return value.strip()

    def _require(self, callback: Callable, args: tuple, message: str) -> None:
        try:
            allowed = callback(*args)
        except Exception as exc:
            raise PermissionError(message) from exc
        if allowed is not True:
            raise PermissionError(message)

    def resolve(
        self, *, actor_id: str, snapshot_id: str, decision: str,
        selected_review_id: str | None, rationale: str, idempotency_key: str,
    ) -> dict[str, Any]:
        actor = self._actor(actor_id)
        if not isinstance(snapshot_id, str) or not re.fullmatch(r"[0-9a-f]{32}", snapshot_id):
            raise ValueError("snapshot_id is invalid")
        if decision not in _DECISIONS:
            raise ValueError("unsupported human resolution decision")
        if not isinstance(rationale, str) or not rationale.strip() or len(rationale) > _MAX_RATIONALE or "\x00" in rationale:
            raise ValueError("rationale must be bounded non-empty text")
        if not isinstance(idempotency_key, str) or not _KEY.fullmatch(idempotency_key):
            raise ValueError("idempotency_key is invalid")
        snapshot_record = self.evidence.get(actor_id=actor, snapshot_id=snapshot_id)
        mission_id = snapshot_record["snapshot"]["mission_id"]
        report = self.reviews.report(actor_id=actor, snapshot_id=snapshot_id)
        if report["status"] not in {"conflicting_assessments", "additional_evidence_requested"}:
            raise ValueError("snapshot has no unresolved specialist review conflict")
        if decision == "select_assessment":
            if not isinstance(selected_review_id, str) or not _REVIEW_ID.fullmatch(selected_review_id):
                raise ValueError("selected_review_id is required for select_assessment")
            if selected_review_id not in {item["review_id"] for item in report["reviews"]}:
                raise ValueError("selected review is not part of this snapshot")
        elif selected_review_id is not None:
            raise ValueError("selected_review_id is only valid for select_assessment")
        self._require(self._authorize, (actor, "mission:conflict:resolve", mission_id),
                      "mission conflict resolution is not authorized")
        self._require(self._human_authorized, (actor, mission_id, snapshot_id),
                      "human approver is not authorized for this snapshot")
        request = {
            "snapshot_id": snapshot_id, "decision": decision,
            "selected_review_id": selected_review_id, "rationale": rationale,
        }
        encoded = json.dumps(request, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            replay = db.execute("""
                SELECT resolution_id,request_sha256 FROM mission_conflict_resolutions
                WHERE mission_id=? AND owner_id=? AND idempotency_key=?
            """, (mission_id, actor, idempotency_key)).fetchone()
            if replay:
                if replay["request_sha256"] != digest:
                    raise MissionResolutionConflict("resolution idempotency key reused with different content")
                return {"resolution_id": replay["resolution_id"], "replayed": True}
            resolution_id = uuid4().hex
            db.execute("""
                INSERT INTO mission_conflict_resolutions
                (resolution_id,snapshot_id,mission_id,owner_id,approver_id,decision,
                 selected_review_id,rationale,idempotency_key,request_sha256)
                VALUES(?,?,?,?,?,?,?,?,?,?)
            """, (resolution_id, snapshot_id, mission_id, actor, actor, decision,
                  selected_review_id, rationale, idempotency_key, digest))
            return {"resolution_id": resolution_id, "replayed": False}

    def report(self, *, actor_id: str, snapshot_id: str) -> dict[str, Any]:
        actor = self._actor(actor_id)
        snapshot = self.evidence.get(actor_id=actor, snapshot_id=snapshot_id)["snapshot"]
        mission_id = snapshot["mission_id"]
        self._require(self._authorize, (actor, "mission:conflict:read", mission_id),
                      "mission conflict report is not authorized")
        review_report = self.reviews.report(actor_id=actor, snapshot_id=snapshot_id)
        with self._connect() as db:
            rows = db.execute("""
                SELECT resolution_id,approver_id,decision,selected_review_id,
                       rationale,created_at
                FROM mission_conflict_resolutions
                WHERE snapshot_id=? AND owner_id=?
                ORDER BY created_at,resolution_id LIMIT 50
            """, (snapshot_id, actor)).fetchall()
        resolutions = [{
            "resolution_id": row["resolution_id"],
            "approver_id": row["approver_id"],
            "decision": row["decision"],
            "selected_review_id": row["selected_review_id"],
            "rationale": row["rationale"],
            "created_at": row["created_at"],
        } for row in rows]
        return {
            "snapshot_id": snapshot_id,
            "mission_id": mission_id,
            "specialist_reviews": review_report["reviews"],
            "resolutions": resolutions,
            "dissent_preserved": True,
            "source_reviews_modified": False,
            "externally_verified": False,
            "approval_granted": False,
        }

"""Versioned, human-reviewed skill improvement proposal ledger.

This ledger stores metadata and evidence digests only. It never stores skill
source, imports candidate code, changes the skill registry, or activates a
proposal. Approval is a review decision, not an execution permission.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Iterator

from core.sqlite_file_security import prepare_private_sqlite_path

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SKILL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
_RATIONALES = frozenset({"bug_fix", "reliability", "security", "capability", "documentation"})
_EVIDENCE_KINDS = frozenset({"test", "benchmark", "security_review", "incident", "human_review"})
_MAX_EVIDENCE = 20
_MAX_ACTOR = 128


class SkillProposalError(ValueError):
    """Invalid proposal input or lifecycle transition."""


class SkillImprovementProposalStore:
    """Owner-scoped, append-audited proposal ledger with reviewer separation."""

    def __init__(self, database: str | Path):
        self.database = prepare_private_sqlite_path(database)
        with self._connect() as db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS skill_improvement_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    skill_name TEXT NOT NULL,
                    base_manifest_sha256 TEXT NOT NULL,
                    proposed_artifact_sha256 TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version > 0),
                    rationale TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    author_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN
                        ('pending_review','approved','rejected','rolled_back')),
                    reviewer_id TEXT,
                    review_evidence_sha256 TEXT,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(owner_id, skill_name, version)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_skill_proposals_owner_created
                ON skill_improvement_proposals(owner_id, created_at DESC)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS skill_improvement_proposal_events (
                    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    proposal_id TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(proposal_id) REFERENCES skill_improvement_proposals(proposal_id)
                )
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS skill_proposal_events_no_update
                BEFORE UPDATE ON skill_improvement_proposal_events
                BEGIN SELECT RAISE(ABORT, 'proposal audit events are immutable'); END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS skill_proposal_events_no_delete
                BEFORE DELETE ON skill_improvement_proposal_events
                BEGIN SELECT RAISE(ABORT, 'proposal audit events are immutable'); END
            """)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.database, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA foreign_keys=ON")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _actor(value: Any, field: str) -> str:
        if (not isinstance(value, str) or not value.strip() or len(value) > _MAX_ACTOR
                or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise SkillProposalError(f"{field}_invalid")
        return value.strip()

    @staticmethod
    def _digest(value: Any, field: str) -> str:
        if not isinstance(value, str) or not _SHA256.fullmatch(value):
            raise SkillProposalError(f"{field}_must_be_sha256")
        return value

    @classmethod
    def _evidence(cls, evidence: Any) -> list[dict[str, str]]:
        if not isinstance(evidence, list) or not 1 <= len(evidence) <= _MAX_EVIDENCE:
            raise SkillProposalError("evidence_must_contain_1_to_20_items")
        result = []
        seen = set()
        for item in evidence:
            if not isinstance(item, dict) or set(item) != {"kind", "sha256"}:
                raise SkillProposalError("evidence_item_schema_invalid")
            kind = item["kind"]
            digest = cls._digest(item["sha256"], "evidence_sha256")
            if not isinstance(kind, str) or kind not in _EVIDENCE_KINDS:
                raise SkillProposalError("evidence_kind_invalid")
            if (kind, digest) in seen:
                raise SkillProposalError("duplicate_evidence")
            seen.add((kind, digest))
            result.append({"kind": kind, "sha256": digest})
        return result

    @staticmethod
    def _summary(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "proposal_id": row["proposal_id"],
            "owner_id": row["owner_id"],
            "skill_name": row["skill_name"],
            "base_manifest_sha256": row["base_manifest_sha256"],
            "proposed_artifact_sha256": row["proposed_artifact_sha256"],
            "version": row["version"],
            "rationale": row["rationale"],
            "evidence": json.loads(row["evidence_json"]),
            "author_id": row["author_id"],
            "status": row["status"],
            "reviewer_id": row["reviewer_id"],
            "review_evidence_sha256": row["review_evidence_sha256"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _audit(
        db: sqlite3.Connection, *, proposal_id: str, owner_id: str,
        actor_id: str, event_type: str, details: dict[str, Any],
    ) -> None:
        db.execute("""
            INSERT INTO skill_improvement_proposal_events
                (proposal_id, owner_id, actor_id, event_type, details_json)
            VALUES (?, ?, ?, ?, ?)
        """, (proposal_id, owner_id, actor_id, event_type,
              json.dumps(details, sort_keys=True, separators=(",", ":"))))

    def submit(
        self, *, owner_id: str, author_id: str, skill_name: str,
        base_manifest_sha256: str, proposed_artifact_sha256: str,
        version: int, rationale: str, evidence: list[dict[str, str]],
    ) -> dict[str, Any]:
        owner = self._actor(owner_id, "owner_id")
        author = self._actor(author_id, "author_id")
        if not isinstance(skill_name, str) or not _SKILL_NAME.fullmatch(skill_name):
            raise SkillProposalError("skill_name_invalid")
        base_digest = self._digest(base_manifest_sha256, "base_manifest_sha256")
        proposed_digest = self._digest(proposed_artifact_sha256, "proposed_artifact_sha256")
        if base_digest == proposed_digest:
            raise SkillProposalError("proposal_must_change_artifact_digest")
        if type(version) is not int or not 1 <= version <= 2**31 - 1:
            raise SkillProposalError("version_invalid")
        if not isinstance(rationale, str) or rationale not in _RATIONALES:
            raise SkillProposalError("rationale_invalid")
        evidence_items = self._evidence(evidence)
        proposal_id = uuid.uuid4().hex
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                INSERT INTO skill_improvement_proposals (
                    proposal_id, owner_id, skill_name, base_manifest_sha256,
                    proposed_artifact_sha256, version, rationale, evidence_json,
                    author_id, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending_review')
            """, (proposal_id, owner, skill_name, base_digest, proposed_digest,
                  version, rationale, json.dumps(evidence_items, sort_keys=True), author))
            self._audit(db, proposal_id=proposal_id, owner_id=owner, actor_id=author,
                        event_type="submitted", details={
                            "base_manifest_sha256": base_digest,
                            "proposed_artifact_sha256": proposed_digest,
                            "version": version, "rationale": rationale,
                            "evidence_count": len(evidence_items),
                        })
            row = db.execute(
                "SELECT * FROM skill_improvement_proposals WHERE proposal_id=? AND owner_id=?",
                (proposal_id, owner),
            ).fetchone()
        return self._summary(row)

    def review(
        self, *, owner_id: str, proposal_id: str, reviewer_id: str,
        decision: str, review_evidence_sha256: str,
    ) -> dict[str, Any]:
        owner = self._actor(owner_id, "owner_id")
        reviewer = self._actor(reviewer_id, "reviewer_id")
        if not isinstance(decision, str) or decision not in {"approved", "rejected"}:
            raise SkillProposalError("review_decision_invalid")
        review_digest = self._digest(review_evidence_sha256, "review_evidence_sha256")
        if not isinstance(proposal_id, str) or not re.fullmatch(r"[0-9a-f]{32}", proposal_id):
            raise SkillProposalError("proposal_id_invalid")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM skill_improvement_proposals WHERE proposal_id=? AND owner_id=?",
                (proposal_id, owner),
            ).fetchone()
            if row is None:
                raise KeyError("proposal_not_found")
            if row["status"] != "pending_review":
                raise SkillProposalError("proposal_not_pending_review")
            if row["author_id"] == reviewer:
                raise SkillProposalError("author_cannot_review_own_proposal")
            db.execute("""
                UPDATE skill_improvement_proposals
                SET status=?, reviewer_id=?, review_evidence_sha256=?,
                    updated_at=CURRENT_TIMESTAMP
                WHERE proposal_id=? AND owner_id=? AND status='pending_review'
            """, (decision, reviewer, review_digest, proposal_id, owner))
            self._audit(db, proposal_id=proposal_id, owner_id=owner, actor_id=reviewer,
                        event_type=decision, details={
                            "proposed_artifact_sha256": row["proposed_artifact_sha256"],
                            "review_evidence_sha256": review_digest,
                        })
            updated = db.execute(
                "SELECT * FROM skill_improvement_proposals WHERE proposal_id=? AND owner_id=?",
                (proposal_id, owner),
            ).fetchone()
        return self._summary(updated)

    def mark_rolled_back(
        self, *, owner_id: str, proposal_id: str, actor_id: str,
        rollback_evidence_sha256: str,
    ) -> dict[str, Any]:
        owner = self._actor(owner_id, "owner_id")
        actor = self._actor(actor_id, "actor_id")
        rollback_digest = self._digest(rollback_evidence_sha256, "rollback_evidence_sha256")
        if not isinstance(proposal_id, str) or not re.fullmatch(r"[0-9a-f]{32}", proposal_id):
            raise SkillProposalError("proposal_id_invalid")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM skill_improvement_proposals WHERE proposal_id=? AND owner_id=?",
                (proposal_id, owner),
            ).fetchone()
            if row is None:
                raise KeyError("proposal_not_found")
            if row["status"] != "approved":
                raise SkillProposalError("only_approved_proposals_can_be_rolled_back")
            db.execute("""
                UPDATE skill_improvement_proposals
                SET status='rolled_back', updated_at=CURRENT_TIMESTAMP
                WHERE proposal_id=? AND owner_id=? AND status='approved'
            """, (proposal_id, owner))
            self._audit(db, proposal_id=proposal_id, owner_id=owner, actor_id=actor,
                        event_type="rolled_back", details={
                            "proposed_artifact_sha256": row["proposed_artifact_sha256"],
                            "rollback_evidence_sha256": rollback_digest,
                        })
            updated = db.execute(
                "SELECT * FROM skill_improvement_proposals WHERE proposal_id=? AND owner_id=?",
                (proposal_id, owner),
            ).fetchone()
        return self._summary(updated)

    def get(self, *, owner_id: str, proposal_id: str) -> dict[str, Any] | None:
        owner = self._actor(owner_id, "owner_id")
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM skill_improvement_proposals WHERE proposal_id=? AND owner_id=?",
                (proposal_id, owner),
            ).fetchone()
        return self._summary(row) if row is not None else None

    def list_owner(self, *, owner_id: str, limit: int = 50) -> tuple[dict[str, Any], ...]:
        owner = self._actor(owner_id, "owner_id")
        if type(limit) is not int or not 1 <= limit <= 100:
            raise SkillProposalError("limit_must_be_between_1_and_100")
        with self._connect() as db:
            rows = db.execute(
                "SELECT * FROM skill_improvement_proposals WHERE owner_id=? "
                "ORDER BY created_at DESC, proposal_id DESC LIMIT ?",
                (owner, limit),
            ).fetchall()
        return tuple(self._summary(row) for row in rows)

    def list_events(self, *, owner_id: str, proposal_id: str) -> tuple[dict[str, Any], ...]:
        owner = self._actor(owner_id, "owner_id")
        with self._connect() as db:
            rows = db.execute(
                "SELECT event_id, actor_id, event_type, details_json, created_at "
                "FROM skill_improvement_proposal_events "
                "WHERE owner_id=? AND proposal_id=? ORDER BY event_id",
                (owner, proposal_id),
            ).fetchall()
        return tuple({
            "event_id": row["event_id"], "actor_id": row["actor_id"],
            "event_type": row["event_type"], "details": json.loads(row["details_json"]),
            "created_at": row["created_at"],
        } for row in rows)

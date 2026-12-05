"""Owner-scoped, digest-bound independent-review proposals.

This store records review intent only. It never creates workflow tasks, reads
artifact bytes, dispatches specialists, or changes mission verification state.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import uuid
from typing import Callable, Iterable

from core.sqlite_file_security import prepare_private_sqlite_path

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$")
_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_MAX_EVIDENCE_REFS = 20


class IndependentReviewConflict(RuntimeError):
    """The review proposal changed or is no longer in the expected state."""


@dataclass(frozen=True)
class IndependentReviewProposal:
    review_id: str
    owner_id: str
    plan_id: str
    subtask_id: str
    executor_agent_id: str
    reviewer_agent_id: str
    evidence_refs: tuple[str, ...]
    evidence_manifest: tuple[tuple[str, str, str, str], ...]
    evidence_manifest_digest: str
    status: str
    version: int
    created_at: str
    updated_at: str
    approved_by: str | None = None
    approved_at: str | None = None


class IndependentReviewProposalStore:
    """Persist immutable review scope and explicit owner approval intent."""

    def __init__(self, database_path: str, *, authorize: Callable[[str, str, str], bool]):
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be non-empty text")
        if not callable(authorize):
            raise TypeError("trusted authorization callback required")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.authorize = authorize
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS independent_review_proposals (
                    review_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    plan_id TEXT NOT NULL,
                    subtask_id TEXT NOT NULL,
                    executor_agent_id TEXT NOT NULL,
                    reviewer_agent_id TEXT NOT NULL,
                    evidence_refs_json TEXT NOT NULL,
                    evidence_manifest_json TEXT NOT NULL DEFAULT '[]',
                    evidence_manifest_digest TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN (
                        'pending_approval', 'approved_pending_task', 'rejected'
                    )),
                    version INTEGER NOT NULL CHECK(version >= 1),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    approved_by TEXT,
                    approved_at TEXT,
                    UNIQUE(owner_id, plan_id, subtask_id, evidence_manifest_digest)
                )
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(independent_review_proposals)")}
            if "evidence_manifest_json" not in columns:
                db.execute("ALTER TABLE independent_review_proposals ADD COLUMN evidence_manifest_json TEXT NOT NULL DEFAULT '[]'")
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_independent_review_owner_created
                ON independent_review_proposals(owner_id, created_at DESC)
            """)

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return _Connection(db)

    def _allowed(self, owner_id: str, action: str, resource_id: str = "") -> bool:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200 or "\x00" in owner_id:
            return False
        try:
            return self.authorize(owner_id.strip(), action, resource_id) is True
        except Exception:
            return False

    @staticmethod
    def _identifier(value: str, name: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError(f"{name} must be a bounded identifier")
        return value

    @classmethod
    def _evidence_refs(cls, refs: Iterable[str]) -> tuple[str, ...]:
        if isinstance(refs, (str, bytes)):
            raise ValueError("evidence_refs must be a sequence of identifiers")
        try:
            values = tuple(refs)
        except TypeError as exc:
            raise ValueError("evidence_refs must be iterable") from exc
        if not 1 <= len(values) <= _MAX_EVIDENCE_REFS:
            raise ValueError("evidence_refs must contain 1-20 references")
        for value in values:
            cls._identifier(value, "evidence reference")
        if len(set(values)) != len(values):
            raise ValueError("evidence references must be unique")
        return tuple(sorted(values))

    @staticmethod
    def _read(row: sqlite3.Row) -> IndependentReviewProposal:
        return IndependentReviewProposal(
            review_id=row["review_id"], owner_id=row["owner_id"],
            plan_id=row["plan_id"], subtask_id=row["subtask_id"],
            executor_agent_id=row["executor_agent_id"],
            reviewer_agent_id=row["reviewer_agent_id"],
            evidence_refs=tuple(json.loads(row["evidence_refs_json"])),
            evidence_manifest=tuple(tuple(item) for item in json.loads(row["evidence_manifest_json"])),
            evidence_manifest_digest=row["evidence_manifest_digest"],
            status=row["status"], version=row["version"],
            created_at=row["created_at"], updated_at=row["updated_at"],
            approved_by=row["approved_by"], approved_at=row["approved_at"],
        )

    def create(
        self, *, owner_id: str, plan_id: str, subtask_id: str,
        executor_agent_id: str, reviewer_agent_id: str,
        evidence_refs: Iterable[str],
        evidence_manifest: Iterable[tuple[str, str, str, str]],
    ) -> IndependentReviewProposal:
        if not self._allowed(owner_id, "agent:review:propose", plan_id):
            raise PermissionError("independent review proposal is not authorized")
        plan = self._identifier(plan_id, "plan_id")
        subtask = self._identifier(subtask_id, "subtask_id")
        executor = self._identifier(executor_agent_id, "executor_agent_id")
        reviewer = self._identifier(reviewer_agent_id, "reviewer_agent_id")
        if reviewer == executor:
            raise ValueError("independent reviewer must differ from the executor")
        refs = self._evidence_refs(evidence_refs)
        if isinstance(evidence_manifest, (str, bytes)):
            raise ValueError("evidence_manifest must be a sequence of criterion tuples")
        try:
            manifest = tuple(sorted(tuple(item) for item in evidence_manifest))
        except (TypeError, ValueError) as exc:
            raise ValueError("evidence_manifest must contain criterion tuples") from exc
        if not 1 <= len(manifest) <= _MAX_EVIDENCE_REFS or any(len(item) != 4 for item in manifest):
            raise ValueError("evidence_manifest must contain 1-20 four-field criterion tuples")
        criterion_ids = set()
        manifest_refs = set()
        for criterion_id, evidence_ref, expected_sha256, acceptance_statement in manifest:
            self._identifier(criterion_id, "criterion_id")
            self._identifier(evidence_ref, "evidence reference")
            if not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256):
                raise ValueError("evidence criterion digest must be lowercase SHA-256")
            if (
                not isinstance(acceptance_statement, str) or not acceptance_statement.strip()
                or len(acceptance_statement) > 1000 or "\x00" in acceptance_statement
                or any(ord(char) < 32 and char not in "\n\t" for char in acceptance_statement)
            ):
                raise ValueError("acceptance statement must be bounded, non-empty plain text")
            if criterion_id in criterion_ids:
                raise ValueError("evidence criterion IDs must be unique")
            criterion_ids.add(criterion_id)
            manifest_refs.add(evidence_ref)
        if manifest_refs != set(refs):
            raise ValueError("evidence manifest references must exactly match evidence_refs")
        canonical = json.dumps({
            "plan_id": plan, "subtask_id": subtask,
            "executor_agent_id": executor, "reviewer_agent_id": reviewer,
            "evidence_refs": refs,
            "evidence_manifest": manifest,
        }, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        owner = owner_id.strip()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("""
                SELECT * FROM independent_review_proposals
                WHERE owner_id=? AND plan_id=? AND subtask_id=?
                  AND evidence_manifest_digest=?
            """, (owner, plan, subtask, digest)).fetchone()
            if existing is not None:
                return self._read(existing)
            review_id = uuid.uuid4().hex
            db.execute("""
                INSERT INTO independent_review_proposals(
                    review_id, owner_id, plan_id, subtask_id, executor_agent_id,
                    reviewer_agent_id, evidence_refs_json, evidence_manifest_json,
                    evidence_manifest_digest, status, version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending_approval', 1, ?, ?)
            """, (review_id, owner, plan, subtask, executor, reviewer,
                  json.dumps(refs), json.dumps(manifest), digest, now, now))
            return self._read(db.execute(
                "SELECT * FROM independent_review_proposals WHERE review_id=?",
                (review_id,),
            ).fetchone())

    def get(self, *, owner_id: str, review_id: str) -> IndependentReviewProposal:
        if not self._allowed(owner_id, "agent:review:read", review_id):
            raise PermissionError("independent review read is not authorized")
        with self._connect() as db:
            row = db.execute("""
                SELECT * FROM independent_review_proposals
                WHERE review_id=? AND owner_id=?
            """, (review_id, owner_id.strip())).fetchone()
            if row is None:
                raise KeyError("independent review proposal not found")
            return self._read(row)

    def approve(
        self, *, owner_id: str, review_id: str,
        expected_digest: str, expected_version: int,
    ) -> IndependentReviewProposal:
        if not self._allowed(owner_id, "agent:review:approve", review_id):
            raise PermissionError("independent review approval is not authorized")
        if not isinstance(expected_digest, str) or not _SHA256.fullmatch(expected_digest):
            raise ValueError("expected_digest must be a lowercase SHA-256 digest")
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("expected_version must be a positive integer")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM independent_review_proposals
                WHERE review_id=? AND owner_id=?
            """, (review_id, owner_id.strip())).fetchone()
            if row is None:
                raise KeyError("independent review proposal not found")
            if row["evidence_manifest_digest"] != expected_digest:
                raise IndependentReviewConflict("review evidence scope changed")
            if row["version"] != expected_version:
                raise IndependentReviewConflict("review proposal version changed")
            if row["status"] != "pending_approval":
                raise IndependentReviewConflict("review proposal is not awaiting approval")
            db.execute("""
                UPDATE independent_review_proposals
                SET status='approved_pending_task', version=version+1,
                    approved_by=?, approved_at=?, updated_at=?
                WHERE review_id=? AND owner_id=? AND version=?
                  AND status='pending_approval'
            """, (owner_id.strip(), now, now, review_id, owner_id.strip(), expected_version))
            updated = db.execute(
                "SELECT * FROM independent_review_proposals WHERE review_id=?",
                (review_id,),
            ).fetchone()
            return self._read(updated)

    def reject(
        self, *, owner_id: str, review_id: str,
        expected_digest: str, expected_version: int,
    ) -> IndependentReviewProposal:
        if not self._allowed(owner_id, "agent:review:approve", review_id):
            raise PermissionError("independent review decision is not authorized")
        if not isinstance(expected_digest, str) or not _SHA256.fullmatch(expected_digest):
            raise ValueError("expected_digest must be a lowercase SHA-256 digest")
        if type(expected_version) is not int or expected_version < 1:
            raise ValueError("expected_version must be a positive integer")
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM independent_review_proposals
                WHERE review_id=? AND owner_id=?
            """, (review_id, owner_id.strip())).fetchone()
            if row is None:
                raise KeyError("independent review proposal not found")
            if row["evidence_manifest_digest"] != expected_digest or row["version"] != expected_version:
                raise IndependentReviewConflict("review proposal changed since it was inspected")
            if row["status"] != "pending_approval":
                raise IndependentReviewConflict("review proposal is not awaiting a decision")
            db.execute("""
                UPDATE independent_review_proposals
                SET status='rejected', version=version+1, updated_at=?
                WHERE review_id=? AND owner_id=? AND version=?
                  AND status='pending_approval'
            """, (now, review_id, owner_id.strip(), expected_version))
            return self._read(db.execute(
                "SELECT * FROM independent_review_proposals WHERE review_id=?",
                (review_id,),
            ).fetchone())


class _Connection:
    def __init__(self, db: sqlite3.Connection):
        self.db = db
    def __enter__(self):
        return self.db
    def __exit__(self, exc_type, exc, tb):
        try:
            self.db.commit() if exc_type is None else self.db.rollback()
        finally:
            self.db.close()
        return False

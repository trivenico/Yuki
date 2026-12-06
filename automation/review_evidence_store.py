"""Owner-scoped immutable evidence storage for independent mission reviews."""
from __future__ import annotations
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
import secrets
import sqlite3
from typing import Callable
from core.sqlite_file_security import prepare_private_sqlite_path

_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_MAX_EVIDENCE_BYTES = 2 * 1024 * 1024
_MEDIA_TYPES = frozenset({"text/plain", "text/markdown", "application/json"})


class ReviewEvidenceError(RuntimeError):
    """Base error for evidence registration and retrieval."""


class ReviewEvidenceDenied(ReviewEvidenceError):
    """Raised when owner, task, or approved review scope is not authorized."""


class ReviewEvidenceInvalid(ReviewEvidenceError):
    """Raised when evidence metadata or bytes violate the storage contract."""


@dataclass(frozen=True, slots=True)
class ReviewEvidence:
    evidence_ref: str
    source_task_id: str
    media_type: str
    size_bytes: int
    sha256: str
    created_at: str


@dataclass(frozen=True, slots=True)
class ResolvedReviewEvidence:
    metadata: ReviewEvidence
    content: bytes


class ReviewEvidenceStore:
    """Immutable evidence vault with owner and approved-review scoped reads.

    Trusted callbacks must enforce authorization, owner-scoped task lookup,
    live approved-manifest membership, and durable metadata-only audit.
    """

    def __init__(
        self, database_path: str, *,
        authorize: Callable[[str, str, str], bool],
        task_state: Callable[[str, str], str],
        review_allows_evidence: Callable[[str, str, str, str], bool],
        audit: Callable[[dict], None],
    ) -> None:
        if not isinstance(database_path, str) or not database_path.strip():
            raise ValueError("database_path must be non-empty text.")
        for name, callback in (
            ("authorize", authorize), ("task_state", task_state),
            ("review_allows_evidence", review_allows_evidence), ("audit", audit),
        ):
            if not callable(callback):
                raise TypeError(f"{name} callback is required.")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._authorize, self._task_state = authorize, task_state
        self._review_allows_evidence, self._audit = review_allows_evidence, audit
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS review_evidence (
                    evidence_ref TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    source_task_id TEXT NOT NULL,
                    media_type TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    content BLOB NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(owner_id, source_task_id, sha256)
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_review_evidence_owner_task "
                "ON review_evidence(owner_id, source_task_id)"
            )

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        try:
            db.execute("PRAGMA busy_timeout=5000")
            db.execute("PRAGMA synchronous=FULL")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _actor(value: str) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
            raise ReviewEvidenceInvalid("actor identity is invalid.")
        return value.strip()

    @staticmethod
    def _identifier(value: str, field: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.:-]{0,99}", value):
            raise ReviewEvidenceInvalid(f"{field} is invalid.")
        return value

    def _allowed(self, actor: str, action: str, resource: str) -> bool:
        try:
            return self._authorize(actor, action, resource) is True
        except Exception:
            return False

    def _audit_event(self, actor: str, action: str, resource: str, outcome: str) -> None:
        try:
            self._audit({
                "actor_id": actor, "action": action, "resource": resource,
                "outcome": outcome, "recorded_at": datetime.now(timezone.utc).isoformat(),
            })
        except Exception as exc:
            raise ReviewEvidenceDenied("evidence audit is unavailable; operation denied.") from exc

    def _task_succeeded(self, actor: str, task_id: str) -> bool:
        try:
            return self._task_state(actor, task_id) == "succeeded"
        except Exception:
            return False

    def register(
        self, *, actor_id: str, source_task_id: str,
        content: bytes, media_type: str,
    ) -> ReviewEvidence:
        """Persist trusted task output once; there is intentionally no update/delete."""
        actor = self._actor(actor_id)
        task_id = self._identifier(source_task_id, "source_task_id")
        if not self._allowed(actor, "agent:evidence:write", task_id):
            self._audit_event(actor, "register", task_id, "denied")
            raise ReviewEvidenceDenied("evidence registration is not authorized.")
        if not self._task_succeeded(actor, task_id):
            self._audit_event(actor, "register", task_id, "rejected_task_state")
            raise ReviewEvidenceDenied("evidence must originate from an owner-readable succeeded task.")
        if not isinstance(content, bytes) or not content or len(content) > _MAX_EVIDENCE_BYTES:
            raise ReviewEvidenceInvalid("evidence must be non-empty bytes within the 2 MiB limit.")
        if not isinstance(media_type, str) or media_type not in _MEDIA_TYPES:
            raise ReviewEvidenceInvalid("unsupported evidence media type.")
        try:
            decoded = content.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ReviewEvidenceInvalid("review evidence must be valid UTF-8 text.") from exc
        if media_type == "application/json":
            try:
                json.loads(decoded)
            except (json.JSONDecodeError, ValueError) as exc:
                raise ReviewEvidenceInvalid("JSON evidence must contain valid JSON.") from exc

        digest = hashlib.sha256(content).hexdigest()
        now = datetime.now(timezone.utc).isoformat()
        self._audit_event(actor, "register", task_id, "started")
        try:
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT evidence_ref, source_task_id, media_type, size_bytes, sha256, created_at "
                    "FROM review_evidence WHERE owner_id=? AND source_task_id=? AND sha256=?",
                    (actor, task_id, digest),
                ).fetchone()
                if row is not None and row[2] != media_type:
                    raise ReviewEvidenceInvalid("the same task artifact digest cannot be registered under a different media type.")
                if row is None:
                    ref = secrets.token_hex(24)
                    db.execute(
                        "INSERT INTO review_evidence VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (ref, actor, task_id, media_type, len(content), digest, sqlite3.Binary(content), now),
                    )
                    row = (ref, task_id, media_type, len(content), digest, now)
        except sqlite3.Error as exc:
            self._audit_event(actor, "register", task_id, "failed")
            raise ReviewEvidenceError("evidence could not be stored safely.") from exc
        self._audit_event(actor, "register", task_id, "succeeded")
        return ReviewEvidence(*row)

    def has_for_review(
        self, *, actor_id: str, review_id: str,
        evidence_ref: str, expected_sha256: str,
    ) -> bool:
        """Check approved evidence availability without loading its content bytes."""
        actor = self._actor(actor_id)
        review = self._identifier(review_id, "review_id")
        if not isinstance(evidence_ref, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,64}", evidence_ref):
            raise ReviewEvidenceInvalid("evidence_ref is invalid.")
        if not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256):
            raise ReviewEvidenceInvalid("expected_sha256 must be lowercase SHA-256.")
        if not self._allowed(actor, "agent:evidence:read", review):
            self._audit_event(actor, "availability", review, "denied")
            raise ReviewEvidenceDenied("review evidence access is not authorized.")
        try:
            allowed = self._review_allows_evidence(actor, review, evidence_ref, expected_sha256) is True
        except Exception:
            allowed = False
        if not allowed:
            self._audit_event(actor, "availability", review, "denied_scope")
            return False
        with self._connect() as db:
            row = db.execute(
                "SELECT source_task_id, size_bytes, sha256 FROM review_evidence "
                "WHERE evidence_ref=? AND owner_id=?",
                (evidence_ref, actor),
            ).fetchone()
        if row is None:
            self._audit_event(actor, "availability", review, "not_found")
            return False
        task_id, size_bytes, digest = row
        if digest != expected_sha256 or size_bytes < 1 or not self._task_succeeded(actor, task_id):
            self._audit_event(actor, "availability", review, "unavailable")
            return False
        self._audit_event(actor, "availability", review, "available")
        return True

    def resolve_for_review(
        self, *, actor_id: str, review_id: str,
        evidence_ref: str, expected_sha256: str,
        max_bytes: int | None = None,
    ) -> ResolvedReviewEvidence:
        """Release bytes only for the exact evidence tuple in an approved review."""
        actor = self._actor(actor_id)
        review = self._identifier(review_id, "review_id")
        if max_bytes is not None and (type(max_bytes) is not int or not 1 <= max_bytes <= _MAX_EVIDENCE_BYTES):
            raise ReviewEvidenceInvalid("max_bytes must be between 1 byte and the 2 MiB evidence limit.")
        if not isinstance(evidence_ref, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,64}", evidence_ref):
            raise ReviewEvidenceInvalid("evidence_ref is invalid.")
        if not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256):
            raise ReviewEvidenceInvalid("expected_sha256 must be lowercase SHA-256.")
        if not self._allowed(actor, "agent:evidence:read", review):
            self._audit_event(actor, "resolve", review, "denied")
            raise ReviewEvidenceDenied("review evidence access is not authorized.")
        try:
            allowed = self._review_allows_evidence(actor, review, evidence_ref, expected_sha256) is True
        except Exception:
            allowed = False
        if not allowed:
            self._audit_event(actor, "resolve", review, "denied_scope")
            raise ReviewEvidenceDenied("evidence is outside the approved review manifest.")

        with self._connect() as db:
            row = db.execute(
                "SELECT source_task_id, media_type, size_bytes, sha256, created_at "
                "FROM review_evidence WHERE evidence_ref=? AND owner_id=?",
                (evidence_ref, actor),
            ).fetchone()
        if row is None:
            self._audit_event(actor, "resolve", review, "not_found")
            raise ReviewEvidenceDenied("evidence is unavailable.")
        task_id, media_type, size_bytes, digest, created_at = row
        if not self._task_succeeded(actor, task_id):
            self._audit_event(actor, "resolve", review, "source_task_unavailable")
            raise ReviewEvidenceDenied("source task is no longer eligible for review.")
        if max_bytes is not None and size_bytes > max_bytes:
            self._audit_event(actor, "resolve", review, "context_limit_exceeded")
            raise ReviewEvidenceInvalid("evidence exceeds the remaining review context byte budget.")
        with self._connect() as db:
            content_row = db.execute(
                "SELECT content FROM review_evidence WHERE evidence_ref=? AND owner_id=?",
                (evidence_ref, actor),
            ).fetchone()
        if content_row is None:
            self._audit_event(actor, "resolve", review, "not_found")
            raise ReviewEvidenceDenied("evidence is unavailable.")
        payload = bytes(content_row[0])
        observed = hashlib.sha256(payload).hexdigest()
        if observed != digest or observed != expected_sha256 or len(payload) != size_bytes:
            self._audit_event(actor, "resolve", review, "integrity_failure")
            raise ReviewEvidenceInvalid("stored evidence integrity check failed.")
        self._audit_event(actor, "resolve", review, "succeeded")
        metadata = ReviewEvidence(evidence_ref, task_id, media_type, size_bytes, digest, created_at)
        return ResolvedReviewEvidence(metadata, payload)

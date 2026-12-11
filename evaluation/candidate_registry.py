"""Owner-scoped immutable registry for research candidate artifact identities.

The registry stores artifact digests and metadata, not executable artifacts. A
registered digest is an identity claim; it is not proof of execution or safety.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Mapping

from core.sqlite_file_security import prepare_private_sqlite_path

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_DIGEST = re.compile(r"^[a-f0-9]{64}$")
_MAX_METADATA_BYTES = 16 * 1024
_MAX_ARTIFACT_BYTES = 5 * 1024 * 1024
_MAX_OWNER_CHARS = 200


class CandidateConflict(RuntimeError):
    """Candidate identity, content, or parent lineage conflicts with registry state."""


@dataclass(frozen=True, slots=True)
class CandidateRecord:
    owner_id: str
    candidate_id: str
    artifact_type: str
    content_digest: str
    parent_candidate_id: str | None
    parent_content_digest: str | None
    metadata: dict[str, Any]
    metadata_digest: str
    created_at: str
    record_digest: str


def _canonical(value: Any, limit: int, field: str) -> str:
    try:
        result = json.dumps(value, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be finite JSON-compatible data") from exc
    if len(result.encode("utf-8")) > limit:
        raise ValueError(f"{field} exceeds the {limit}-byte limit")
    return result


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _required_text(value: str, field: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise ValueError(f"{field} must be non-empty bounded text")
    return value.strip()


class CandidateRegistry:
    """Append-only candidate identity registry with owner-scoped parent lineage."""

    def __init__(self, database_path: str | Path):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path must be a non-empty path")
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS research_candidates (
                    owner_id TEXT NOT NULL,
                    candidate_id TEXT NOT NULL,
                    artifact_type TEXT NOT NULL,
                    content_digest TEXT NOT NULL,
                    parent_candidate_id TEXT,
                    parent_content_digest TEXT,
                    metadata_json TEXT NOT NULL,
                    metadata_digest TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    record_digest TEXT NOT NULL,
                    PRIMARY KEY(owner_id, candidate_id),
                    CHECK((parent_candidate_id IS NULL) = (parent_content_digest IS NULL))
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_research_candidates_parent
                ON research_candidates(owner_id, parent_candidate_id)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS research_candidate_artifacts (
                    owner_id TEXT NOT NULL,
                    candidate_id TEXT NOT NULL,
                    content_digest TEXT NOT NULL,
                    artifact_bytes BLOB NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(owner_id, candidate_id),
                    FOREIGN KEY(owner_id, candidate_id)
                        REFERENCES research_candidates(owner_id, candidate_id)
                        ON DELETE RESTRICT
                )
            """)

    def _connect(self):
        self.database_path = prepare_private_sqlite_path(self.database_path)
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return _Connection(db)

    @staticmethod
    def _record_fields(*, owner_id: str, candidate_id: str, artifact_type: str,
                       content_digest: str, parent_candidate_id: str | None,
                       parent_content_digest: str | None, metadata_digest: str,
                       created_at: str) -> dict[str, Any]:
        return {
            "schema_version": 1, "owner_id": owner_id, "candidate_id": candidate_id,
            "artifact_type": artifact_type, "content_digest": content_digest,
            "parent_candidate_id": parent_candidate_id,
            "parent_content_digest": parent_content_digest,
            "metadata_digest": metadata_digest, "created_at": created_at,
        }

    @staticmethod
    def _from_row(row: sqlite3.Row) -> CandidateRecord:
        return CandidateRecord(
            owner_id=row["owner_id"], candidate_id=row["candidate_id"],
            artifact_type=row["artifact_type"], content_digest=row["content_digest"],
            parent_candidate_id=row["parent_candidate_id"],
            parent_content_digest=row["parent_content_digest"],
            metadata=json.loads(row["metadata_json"]),
            metadata_digest=row["metadata_digest"], created_at=row["created_at"],
            record_digest=row["record_digest"],
        )

    def register(self, *, owner_id: str, candidate_id: str, artifact_type: str,
                 content_digest: str, parent_candidate_id: str | None = None,
                 parent_content_digest: str | None = None,
                 metadata: Mapping[str, Any] | None = None) -> CandidateRecord:
        owner = _required_text(owner_id, "owner_id", _MAX_OWNER_CHARS)
        candidate = _required_text(candidate_id, "candidate_id", 200)
        kind = _required_text(artifact_type, "artifact_type", 80)
        if not _ID.fullmatch(candidate) or not _ID.fullmatch(kind):
            raise ValueError("candidate_id and artifact_type must be bounded identifiers")
        if not isinstance(content_digest, str) or not _DIGEST.fullmatch(content_digest):
            raise ValueError("content_digest must be a lowercase SHA-256 hex digest")
        if (parent_candidate_id is None) != (parent_content_digest is None):
            raise ValueError("parent candidate ID and content digest must be supplied together")
        if parent_candidate_id is not None:
            parent_candidate_id = _required_text(parent_candidate_id, "parent_candidate_id", 200)
            if not _ID.fullmatch(parent_candidate_id) or parent_candidate_id == candidate:
                raise ValueError("parent_candidate_id must be a different valid candidate ID")
            if not isinstance(parent_content_digest, str) or not _DIGEST.fullmatch(parent_content_digest):
                raise ValueError("parent_content_digest must be a lowercase SHA-256 hex digest")
        supplied_metadata = dict(metadata or {})
        metadata_json = _canonical(supplied_metadata, _MAX_METADATA_BYTES, "metadata")
        metadata_digest = _sha(metadata_json)
        now = datetime.now(timezone.utc).isoformat()
        fields = self._record_fields(
            owner_id=owner, candidate_id=candidate, artifact_type=kind,
            content_digest=content_digest, parent_candidate_id=parent_candidate_id,
            parent_content_digest=parent_content_digest,
            metadata_digest=metadata_digest, created_at=now,
        )
        record_digest = _sha(_canonical(fields, _MAX_METADATA_BYTES, "candidate record"))
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM research_candidates WHERE owner_id=? AND candidate_id=?",
                (owner, candidate),
            ).fetchone()
            if existing is not None:
                result = self._from_row(existing)
                if not self.verify(result):
                    raise RuntimeError("stored candidate failed integrity verification")
                if (
                    result.artifact_type != kind
                    or result.content_digest != content_digest
                    or result.parent_candidate_id != parent_candidate_id
                    or result.parent_content_digest != parent_content_digest
                    or result.metadata_digest != metadata_digest
                ):
                    raise CandidateConflict("candidate ID is already bound to different immutable content")
                return result
            if parent_candidate_id is not None:
                parent_row = db.execute(
                    "SELECT * FROM research_candidates WHERE owner_id=? AND candidate_id=?",
                    (owner, parent_candidate_id),
                ).fetchone()
                if parent_row is None:
                    raise CandidateConflict("parent candidate must already exist for this owner")
                parent = self._from_row(parent_row)
                if not self.verify(parent):
                    raise RuntimeError("stored parent candidate failed integrity verification")
                if not hmac.compare_digest(parent.content_digest, parent_content_digest):
                    raise CandidateConflict("parent candidate digest does not match registered parent")
            db.execute("""
                INSERT INTO research_candidates (
                    owner_id, candidate_id, artifact_type, content_digest,
                    parent_candidate_id, parent_content_digest, metadata_json,
                    metadata_digest, created_at, record_digest
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """, (owner, candidate, kind, content_digest, parent_candidate_id,
                  parent_content_digest, metadata_json, metadata_digest, now, record_digest))
            return self._from_row(db.execute(
                "SELECT * FROM research_candidates WHERE owner_id=? AND candidate_id=?",
                (owner, candidate),
            ).fetchone())

    def register_artifact(self, *, owner_id: str, candidate_id: str,
                          artifact_type: str, artifact_bytes: bytes,
                          parent_candidate_id: str | None = None,
                          parent_content_digest: str | None = None,
                          metadata: Mapping[str, Any] | None = None) -> CandidateRecord:
        """Atomically bind candidate identity to the exact persisted artifact bytes."""
        if not isinstance(artifact_bytes, bytes):
            raise TypeError("artifact_bytes must be bytes")
        if not artifact_bytes or len(artifact_bytes) > _MAX_ARTIFACT_BYTES:
            raise ValueError(f"artifact_bytes must contain 1 to {_MAX_ARTIFACT_BYTES} bytes")

        owner = _required_text(owner_id, "owner_id", _MAX_OWNER_CHARS)
        candidate = _required_text(candidate_id, "candidate_id", 200)
        kind = _required_text(artifact_type, "artifact_type", 80)
        if not _ID.fullmatch(candidate) or not _ID.fullmatch(kind):
            raise ValueError("candidate_id and artifact_type must be bounded identifiers")
        if (parent_candidate_id is None) != (parent_content_digest is None):
            raise ValueError("parent candidate ID and content digest must be supplied together")
        if parent_candidate_id is not None:
            parent_candidate_id = _required_text(parent_candidate_id, "parent_candidate_id", 200)
            if not _ID.fullmatch(parent_candidate_id) or parent_candidate_id == candidate:
                raise ValueError("parent_candidate_id must be a different valid candidate ID")
            if not isinstance(parent_content_digest, str) or not _DIGEST.fullmatch(parent_content_digest):
                raise ValueError("parent_content_digest must be a lowercase SHA-256 hex digest")

        digest = hashlib.sha256(artifact_bytes).hexdigest()
        metadata_json = _canonical(dict(metadata or {}), _MAX_METADATA_BYTES, "metadata")
        metadata_digest = _sha(metadata_json)
        now = datetime.now(timezone.utc).isoformat()
        fields = self._record_fields(
            owner_id=owner, candidate_id=candidate, artifact_type=kind,
            content_digest=digest, parent_candidate_id=parent_candidate_id,
            parent_content_digest=parent_content_digest,
            metadata_digest=metadata_digest, created_at=now,
        )
        record_digest = _sha(_canonical(fields, _MAX_METADATA_BYTES, "candidate record"))

        # Candidate metadata and bytes share one transaction. A failed artifact
        # insert cannot leave behind a candidate that appears registered but
        # cannot be retrieved as the artifact it claims to identify.
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM research_candidates WHERE owner_id=? AND candidate_id=?",
                (owner, candidate),
            ).fetchone()
            if existing is not None:
                record = self._from_row(existing)
                if not self.verify(record):
                    raise RuntimeError("stored candidate failed integrity verification")
                if (
                    record.artifact_type != kind
                    or record.content_digest != digest
                    or record.parent_candidate_id != parent_candidate_id
                    or record.parent_content_digest != parent_content_digest
                    or record.metadata_digest != metadata_digest
                ):
                    raise CandidateConflict("candidate ID is already bound to different immutable content")
            else:
                if parent_candidate_id is not None:
                    parent_row = db.execute(
                        "SELECT * FROM research_candidates WHERE owner_id=? AND candidate_id=?",
                        (owner, parent_candidate_id),
                    ).fetchone()
                    if parent_row is None:
                        raise CandidateConflict("parent candidate must already exist for this owner")
                    parent = self._from_row(parent_row)
                    if not self.verify(parent):
                        raise RuntimeError("stored parent candidate failed integrity verification")
                    if not hmac.compare_digest(parent.content_digest, parent_content_digest):
                        raise CandidateConflict("parent candidate digest does not match registered parent")
                db.execute("""
                    INSERT INTO research_candidates (
                        owner_id, candidate_id, artifact_type, content_digest,
                        parent_candidate_id, parent_content_digest, metadata_json,
                        metadata_digest, created_at, record_digest
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (owner, candidate, kind, digest, parent_candidate_id,
                      parent_content_digest, metadata_json, metadata_digest, now, record_digest))
                record = self._from_row(db.execute(
                    "SELECT * FROM research_candidates WHERE owner_id=? AND candidate_id=?",
                    (owner, candidate),
                ).fetchone())

            artifact_row = db.execute(
                "SELECT content_digest, artifact_bytes FROM research_candidate_artifacts "
                "WHERE owner_id=? AND candidate_id=?",
                (owner, candidate),
            ).fetchone()
            if artifact_row is not None:
                stored_bytes = bytes(artifact_row["artifact_bytes"])
                if (
                    artifact_row["content_digest"] != digest
                    or not hmac.compare_digest(stored_bytes, artifact_bytes)
                    or not hmac.compare_digest(hashlib.sha256(stored_bytes).hexdigest(), digest)
                ):
                    raise CandidateConflict("candidate already has different immutable artifact bytes")
            else:
                db.execute(
                    "INSERT INTO research_candidate_artifacts "
                    "(owner_id, candidate_id, content_digest, artifact_bytes, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (owner, candidate, digest, sqlite3.Binary(artifact_bytes), now),
                )
            return record

    def get_artifact(self, *, owner_id: str, candidate_id: str) -> bytes:
        """Return artifact bytes only after verifying registry and byte digests."""
        record = self.get(owner_id=owner_id, candidate_id=candidate_id)
        with self._connect() as db:
            row = db.execute(
                "SELECT content_digest, artifact_bytes FROM research_candidate_artifacts "
                "WHERE owner_id=? AND candidate_id=?",
                (record.owner_id, record.candidate_id),
            ).fetchone()
        if row is None:
            raise KeyError("candidate artifact bytes are not stored")
        artifact = bytes(row["artifact_bytes"])
        actual_digest = hashlib.sha256(artifact).hexdigest()
        if (not hmac.compare_digest(row["content_digest"], record.content_digest)
            or not hmac.compare_digest(actual_digest, record.content_digest)):
            raise RuntimeError("stored candidate artifact failed digest verification")
        return artifact

    def has_artifact(self, *, owner_id: str, candidate_id: str) -> bool:
        record = self.get(owner_id=owner_id, candidate_id=candidate_id)
        with self._connect() as db:
            row = db.execute(
                "SELECT content_digest, artifact_bytes FROM research_candidate_artifacts "
                "WHERE owner_id=? AND candidate_id=?",
                (record.owner_id, record.candidate_id),
            ).fetchone()
        if row is None:
            return False
        artifact = bytes(row["artifact_bytes"])
        if (row["content_digest"] != record.content_digest
            or not hmac.compare_digest(hashlib.sha256(artifact).hexdigest(), record.content_digest)):
            raise RuntimeError("stored candidate artifact failed digest verification")
        return True

    def get(self, *, owner_id: str, candidate_id: str) -> CandidateRecord:
        owner = _required_text(owner_id, "owner_id", _MAX_OWNER_CHARS)
        candidate = _required_text(candidate_id, "candidate_id", 200)
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM research_candidates WHERE owner_id=? AND candidate_id=?",
                (owner, candidate),
            ).fetchone()
        if row is None:
            raise KeyError("candidate not found")
        result = self._from_row(row)
        if not self.verify(result):
            raise RuntimeError("stored candidate failed integrity verification")
        return result

    def lineage(self, *, owner_id: str, candidate_id: str, limit: int = 100) -> tuple[CandidateRecord, ...]:
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer between 1 and 500")
        current = self.get(owner_id=owner_id, candidate_id=candidate_id)
        result = [current]
        seen = {current.candidate_id}
        while current.parent_candidate_id is not None:
            if len(result) >= limit:
                raise ValueError("candidate lineage exceeds the requested limit")
            if current.parent_candidate_id in seen:
                raise RuntimeError("candidate lineage contains a cycle")
            parent = self.get(owner_id=owner_id, candidate_id=current.parent_candidate_id)
            if not hmac.compare_digest(parent.content_digest, current.parent_content_digest or ""):
                raise RuntimeError("candidate parent digest no longer matches registered lineage")
            seen.add(parent.candidate_id)
            result.append(parent)
            current = parent
        return tuple(result)

    @staticmethod
    def verify(candidate: CandidateRecord) -> bool:
        if not isinstance(candidate, CandidateRecord):
            return False
        try:
            metadata_json = _canonical(candidate.metadata, _MAX_METADATA_BYTES, "metadata")
            if not hmac.compare_digest(_sha(metadata_json), candidate.metadata_digest):
                return False
            if not _DIGEST.fullmatch(candidate.content_digest):
                return False
            if candidate.parent_candidate_id is None:
                if candidate.parent_content_digest is not None:
                    return False
            elif (
                not _ID.fullmatch(candidate.parent_candidate_id)
                or not isinstance(candidate.parent_content_digest, str)
                or not _DIGEST.fullmatch(candidate.parent_content_digest)
                or candidate.parent_candidate_id == candidate.candidate_id
            ):
                return False
            fields = CandidateRegistry._record_fields(
                owner_id=candidate.owner_id, candidate_id=candidate.candidate_id,
                artifact_type=candidate.artifact_type, content_digest=candidate.content_digest,
                parent_candidate_id=candidate.parent_candidate_id,
                parent_content_digest=candidate.parent_content_digest,
                metadata_digest=candidate.metadata_digest, created_at=candidate.created_at,
            )
            expected = _sha(_canonical(fields, _MAX_METADATA_BYTES, "candidate record"))
            return hmac.compare_digest(expected, candidate.record_digest)
        except (TypeError, ValueError):
            return False


class _Connection:
    def __init__(self, connection: sqlite3.Connection):
        self.connection = connection

    def __enter__(self):
        return self.connection

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            if exc_type is not None:
                if self.connection.in_transaction:
                    self.connection.rollback()
            elif self.connection.in_transaction:
                self.connection.commit()
        finally:
            self.connection.close()
        return False

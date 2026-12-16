"""Durable owner-scoped registry for immutable evaluation candidates.

Candidate registration is a trusted server/operator action. Public evaluation
requests can select an existing candidate but cannot define its provider,
model, artifact digest, or adapter.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import re
import sqlite3
from threading import RLock

from core.sqlite_file_security import prepare_private_sqlite_path

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
_DIGEST = re.compile(r"^[a-f0-9]{64}$")
_MAX_OWNER = 200


@dataclass(frozen=True, slots=True)
class EvaluationCandidate:
    owner_id: str
    candidate_id: str
    provider_id: str
    model_id: str
    artifact_digest: str
    registered_at: str
    state: str = "active"


class EvaluationCandidateRegistry:
    """Append-only candidate identity records with irreversible revocation."""

    def __init__(self, database_path: str | Path):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path must be a non-empty path")
        self.database_path = prepare_private_sqlite_path(database_path)
        self._lock = RLock()
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS evaluation_candidates (
                    owner_id TEXT NOT NULL,
                    candidate_id TEXT NOT NULL,
                    provider_id TEXT NOT NULL,
                    model_id TEXT NOT NULL,
                    artifact_digest TEXT NOT NULL,
                    registered_at TEXT NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('active', 'revoked')),
                    record_digest TEXT NOT NULL,
                    PRIMARY KEY(owner_id, candidate_id)
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_eval_candidates_owner_state "
                "ON evaluation_candidates(owner_id, state, registered_at DESC)"
            )

    def _connect(self):
        self.database_path = prepare_private_sqlite_path(self.database_path)
        db = sqlite3.connect(self.database_path, timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA synchronous=FULL")
        return _ManagedConnection(db)

    @staticmethod
    def _text(value, field, limit):
        if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
            raise ValueError(f"{field} must be non-empty bounded text")
        return value.strip()

    @classmethod
    def _record(cls, row):
        item = EvaluationCandidate(
            owner_id=row["owner_id"], candidate_id=row["candidate_id"],
            provider_id=row["provider_id"], model_id=row["model_id"],
            artifact_digest=row["artifact_digest"], registered_at=row["registered_at"],
            state=row["state"],
        )
        if not cls.verify(item, row["record_digest"]):
            raise RuntimeError("stored evaluation candidate failed integrity verification")
        return item

    @staticmethod
    def _payload(candidate):
        return json.dumps(asdict(candidate), sort_keys=True, ensure_ascii=False,
                          separators=(",", ":"), allow_nan=False)

    @classmethod
    def verify(cls, candidate, expected_digest):
        if not isinstance(candidate, EvaluationCandidate):
            return False
        actual = hashlib.sha256(cls._payload(candidate).encode("utf-8")).hexdigest()
        return isinstance(expected_digest, str) and hmac.compare_digest(actual, expected_digest)

    def register(self, *, owner_id, candidate_id, provider_id, model_id, artifact_digest):
        owner = self._text(owner_id, "owner_id", _MAX_OWNER)
        candidate = self._text(candidate_id, "candidate_id", 100)
        provider = self._text(provider_id, "provider_id", 100)
        model = self._text(model_id, "model_id", 200)
        if not _ID.fullmatch(candidate):
            raise ValueError("candidate_id must be a bounded identifier")
        if not isinstance(artifact_digest, str) or not _DIGEST.fullmatch(artifact_digest):
            raise ValueError("artifact_digest must be a SHA-256 hex digest")
        registered = datetime.now(timezone.utc).isoformat()
        record = EvaluationCandidate(owner, candidate, provider, model, artifact_digest, registered)
        digest = hashlib.sha256(self._payload(record).encode("utf-8")).hexdigest()
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM evaluation_candidates WHERE owner_id=? AND candidate_id=?",
                (owner, candidate),
            ).fetchone()
            if row is not None:
                existing = self._record(row)
                if (
                    existing.provider_id != provider
                    or existing.model_id != model
                    or existing.artifact_digest != artifact_digest
                ):
                    raise ValueError("candidate identity is immutable; register a new candidate_id")
                if existing.state != "active":
                    raise ValueError("revoked candidate IDs cannot be reactivated")
                return existing
            db.execute("""
                INSERT INTO evaluation_candidates(
                    owner_id, candidate_id, provider_id, model_id,
                    artifact_digest, registered_at, state, record_digest
                ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?)
            """, (owner, candidate, provider, model, artifact_digest, registered, digest))
            return record

    def get(self, *, owner_id, candidate_id, include_revoked=False):
        owner = self._text(owner_id, "owner_id", _MAX_OWNER)
        candidate = self._text(candidate_id, "candidate_id", 100)
        if type(include_revoked) is not bool:
            raise TypeError("include_revoked must be a boolean")
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM evaluation_candidates WHERE owner_id=? AND candidate_id=?",
                (owner, candidate),
            ).fetchone()
        if row is None or (row["state"] != "active" and not include_revoked):
            raise KeyError("evaluation candidate not found")
        return self._record(row)

    def list_candidates(self, *, owner_id, include_revoked=False, limit=100):
        owner = self._text(owner_id, "owner_id", _MAX_OWNER)
        if type(include_revoked) is not bool:
            raise TypeError("include_revoked must be a boolean")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit must be an integer between 1 and 500")
        sql = "SELECT * FROM evaluation_candidates WHERE owner_id=?"
        args = [owner]
        if not include_revoked:
            sql += " AND state='active'"
        sql += " ORDER BY registered_at DESC, candidate_id LIMIT ?"
        args.append(limit)
        with self._connect() as db:
            rows = db.execute(sql, args).fetchall()
        return tuple(self._record(row) for row in rows)

    def revoke(self, *, owner_id, candidate_id):
        owner = self._text(owner_id, "owner_id", _MAX_OWNER)
        candidate = self._text(candidate_id, "candidate_id", 100)
        with self._lock, self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM evaluation_candidates WHERE owner_id=? AND candidate_id=?",
                (owner, candidate),
            ).fetchone()
            if row is None:
                raise KeyError("evaluation candidate not found")
            current = self._record(row)
            if current.state == "revoked":
                return current
            revoked = EvaluationCandidate(
                current.owner_id, current.candidate_id, current.provider_id,
                current.model_id, current.artifact_digest, current.registered_at,
                "revoked",
            )
            digest = hashlib.sha256(self._payload(revoked).encode("utf-8")).hexdigest()
            db.execute(
                "UPDATE evaluation_candidates SET state='revoked', record_digest=? "
                "WHERE owner_id=? AND candidate_id=? AND state='active'",
                (digest, owner, candidate),
            )
            return revoked


class _ManagedConnection:
    def __init__(self, connection):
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

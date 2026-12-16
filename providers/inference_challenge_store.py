"""Durable, single-use challenges for trusted inference-server attestation.

The store persists only SHA-256 hashes of unpredictable nonces. Consumption
uses a SQLite IMMEDIATE transaction, so concurrent processes cannot both
consume one challenge. This is a replay-control primitive, not a supervisor:
callers must bind the challenge to a live process generation and verify the
signed response with providers.inference_attestation.
"""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hashlib
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any

from core.sqlite_file_security import prepare_private_sqlite_path

_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_./:-]{0,127}$")
_DIGEST = re.compile(r"^[a-f0-9]{64}$")
_NONCE = re.compile(r"^[A-Za-z0-9_-]{40,64}$")
_MAX_TTL_SECONDS = 300
_DEFAULT_MAX_PENDING = 10_000


class InferenceChallengeError(RuntimeError):
    """Raised when an attestation challenge cannot be safely issued/consumed."""


@dataclass(frozen=True, slots=True)
class InferenceChallenge:
    nonce: str
    server_id: str
    process_generation: str
    candidate_id: str
    provider_id: str
    model_id: str
    manifest_digest: str
    artifact_digest: str
    issued_at: int
    expires_at: int


class InferenceChallengeStore:
    """Issue and atomically consume short-lived, identity-bound nonces."""

    def __init__(
        self,
        database_path: str | Path,
        *,
        max_pending: int = _DEFAULT_MAX_PENDING,
    ) -> None:
        if type(max_pending) is not int or not 1 <= max_pending <= 1_000_000:
            raise ValueError("max_pending must be an integer between 1 and 1000000")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.max_pending = max_pending
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS inference_challenges (
                    nonce_hash TEXT PRIMARY KEY,
                    server_id TEXT NOT NULL,
                    process_generation TEXT NOT NULL,
                    candidate_id TEXT NOT NULL,
                    provider_id TEXT NOT NULL,
                    model_id TEXT NOT NULL,
                    manifest_digest TEXT NOT NULL,
                    artifact_digest TEXT NOT NULL,
                    issued_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    consumed_at INTEGER,
                    CHECK(expires_at > issued_at),
                    CHECK(consumed_at IS NULL OR consumed_at >= issued_at)
                )
            """)
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_inference_challenges_expiry "
                "ON inference_challenges(expires_at, consumed_at)"
            )

    def _connect(self) -> sqlite3.Connection:
        path = prepare_private_sqlite_path(self.database_path)
        db = sqlite3.connect(path, timeout=5.0, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @staticmethod
    def _token(value: Any, field: str) -> str:
        if (
            not isinstance(value, str)
            or not _TOKEN.fullmatch(value)
            or any(part in {".", ".."} for part in value.split("/"))
        ):
            raise ValueError(f"{field} must be a bounded identifier")
        return value

    @staticmethod
    def _digest(value: Any, field: str) -> str:
        if not isinstance(value, str) or not _DIGEST.fullmatch(value):
            raise ValueError(f"{field} must be a lowercase SHA-256 digest")
        return value

    @staticmethod
    def _now(value: Any) -> int:
        if type(value) is not int or value < 0:
            raise ValueError("now must be a non-negative integer epoch timestamp")
        return value

    @classmethod
    def _identity(cls, *, server_id, process_generation, candidate_id,
                  provider_id, model_id, manifest_digest, artifact_digest):
        return (
            cls._token(server_id, "server_id"),
            cls._token(process_generation, "process_generation"),
            cls._token(candidate_id, "candidate_id"),
            cls._token(provider_id, "provider_id"),
            cls._token(model_id, "model_id"),
            cls._digest(manifest_digest, "manifest_digest"),
            cls._digest(artifact_digest, "artifact_digest"),
        )

    def issue(
        self,
        *,
        server_id: str,
        process_generation: str,
        candidate_id: str,
        provider_id: str,
        model_id: str,
        manifest_digest: str,
        artifact_digest: str,
        ttl_seconds: int = 60,
        now: int | None = None,
    ) -> InferenceChallenge:
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= _MAX_TTL_SECONDS:
            raise ValueError("ttl_seconds must be between 1 and 300")
        issued_at = self._now(time.time_ns() // 1_000_000_000 if now is None else now)
        identity = self._identity(
            server_id=server_id,
            process_generation=process_generation,
            candidate_id=candidate_id,
            provider_id=provider_id,
            model_id=model_id,
            manifest_digest=manifest_digest,
            artifact_digest=artifact_digest,
        )
        nonce = secrets.token_urlsafe(32)
        if not _NONCE.fullmatch(nonce):
            raise InferenceChallengeError("secure nonce generation returned an invalid token")
        nonce_hash = hashlib.sha256(nonce.encode("ascii")).hexdigest()
        expires_at = issued_at + ttl_seconds

        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute(
                "DELETE FROM inference_challenges WHERE expires_at < ? OR consumed_at IS NOT NULL",
                (issued_at,),
            )
            pending = db.execute(
                "SELECT COUNT(*) FROM inference_challenges WHERE consumed_at IS NULL"
            ).fetchone()[0]
            if pending >= self.max_pending:
                raise InferenceChallengeError("pending inference challenge capacity reached")
            db.execute("""
                INSERT INTO inference_challenges(
                    nonce_hash, server_id, process_generation, candidate_id,
                    provider_id, model_id, manifest_digest, artifact_digest,
                    issued_at, expires_at, consumed_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
            """, (nonce_hash, *identity, issued_at, expires_at))
            db.commit()
        except Exception:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

        return InferenceChallenge(
            nonce=nonce,
            server_id=identity[0],
            process_generation=identity[1],
            candidate_id=identity[2],
            provider_id=identity[3],
            model_id=identity[4],
            manifest_digest=identity[5],
            artifact_digest=identity[6],
            issued_at=issued_at,
            expires_at=expires_at,
        )

    def consume(
        self,
        *,
        nonce: str,
        server_id: str,
        process_generation: str,
        candidate_id: str,
        provider_id: str,
        model_id: str,
        manifest_digest: str,
        artifact_digest: str,
        now: int | None = None,
    ) -> InferenceChallenge:
        if not isinstance(nonce, str) or not _NONCE.fullmatch(nonce):
            raise InferenceChallengeError("challenge is invalid, expired, or already consumed")
        current = self._now(__import__("time").time_ns() // 1_000_000_000 if now is None else now)
        identity = self._identity(
            server_id=server_id,
            process_generation=process_generation,
            candidate_id=candidate_id,
            provider_id=provider_id,
            model_id=model_id,
            manifest_digest=manifest_digest,
            artifact_digest=artifact_digest,
        )
        nonce_hash = hashlib.sha256(nonce.encode("ascii")).hexdigest()
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM inference_challenges WHERE nonce_hash=?",
                (nonce_hash,),
            ).fetchone()
            if row is None or row["consumed_at"] is not None or row["expires_at"] < current:
                raise InferenceChallengeError("challenge is invalid, expired, or already consumed")
            stored_identity = (
                row["server_id"], row["process_generation"], row["candidate_id"],
                row["provider_id"], row["model_id"], row["manifest_digest"],
                row["artifact_digest"],
            )
            if stored_identity != identity:
                raise InferenceChallengeError("challenge identity does not match the active inference process")
            updated = db.execute(
                "UPDATE inference_challenges SET consumed_at=? "
                "WHERE nonce_hash=? AND consumed_at IS NULL AND expires_at>=?",
                (current, nonce_hash, current),
            )
            if updated.rowcount != 1:
                raise InferenceChallengeError("challenge is invalid, expired, or already consumed")
            result = InferenceChallenge(
                nonce=nonce,
                server_id=row["server_id"],
                process_generation=row["process_generation"],
                candidate_id=row["candidate_id"],
                provider_id=row["provider_id"],
                model_id=row["model_id"],
                manifest_digest=row["manifest_digest"],
                artifact_digest=row["artifact_digest"],
                issued_at=row["issued_at"],
                expires_at=row["expires_at"],
            )
            db.commit()
            return result
        except Exception:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    def _invalidate_pending(self, predicate: str, values: tuple[str, ...]) -> int:
        """Atomically delete pending challenges matching a fixed internal predicate."""
        if predicate not in {"server_id", "candidate_id", "server_process"}:
            raise ValueError("unsupported challenge invalidation predicate")
        db = self._connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            if predicate == "server_process":
                cursor = db.execute(
                    "DELETE FROM inference_challenges "
                    "WHERE server_id=? AND process_generation=? AND consumed_at IS NULL",
                    values,
                )
            else:
                cursor = db.execute(
                    f"DELETE FROM inference_challenges WHERE {predicate}=? AND consumed_at IS NULL",
                    values,
                )
            removed = int(cursor.rowcount)
            db.commit()
            return removed
        except Exception:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    def invalidate_server(self, server_id: str) -> int:
        """Invalidate all outstanding challenges when a server restarts or shuts down."""
        server = self._token(server_id, "server_id")
        return self._invalidate_pending("server_id", (server,))

    def invalidate_process(self, *, server_id: str, process_generation: str) -> int:
        """Invalidate outstanding challenges for one exact server process generation."""
        server = self._token(server_id, "server_id")
        generation = self._token(process_generation, "process_generation")
        return self._invalidate_pending("server_process", (server, generation))

    def invalidate_candidate(self, candidate_id: str) -> int:
        """Invalidate outstanding challenges after a candidate is revoked or replaced."""
        candidate = self._token(candidate_id, "candidate_id")
        return self._invalidate_pending("candidate_id", (candidate,))

    def pending_count(self, *, now: int | None = None) -> int:
        current = self._now(__import__("time").time_ns() // 1_000_000_000 if now is None else now)
        with self._connect() as db:
            return int(db.execute(
                "SELECT COUNT(*) FROM inference_challenges "
                "WHERE consumed_at IS NULL AND expires_at>=?",
                (current,),
            ).fetchone()[0])


def verify_and_consume_inference_attestation(
    store: InferenceChallengeStore,
    challenge: InferenceChallenge,
    envelope,
    *,
    trusted_public_keys,
    now: int | None = None,
):
    """Verify the signed response first, then atomically consume its challenge.

    Signature or identity failures leave the challenge unconsumed so a
    legitimate response can still be retried before expiry. The challenge's
    persisted identity is checked again by consume() after signature success.
    """
    from providers.inference_attestation import verify_inference_attestation

    if not isinstance(store, InferenceChallengeStore):
        raise TypeError("store must be an InferenceChallengeStore")
    if not isinstance(challenge, InferenceChallenge):
        raise TypeError("challenge must be an issued InferenceChallenge")
    verified = verify_inference_attestation(
        envelope,
        trusted_public_keys=trusted_public_keys,
        expected_nonce=challenge.nonce,
        expected_server_id=challenge.server_id,
        expected_process_generation=challenge.process_generation,
        expected_candidate_id=challenge.candidate_id,
        expected_provider_id=challenge.provider_id,
        expected_model_id=challenge.model_id,
        expected_manifest_digest=challenge.manifest_digest,
        expected_artifact_digest=challenge.artifact_digest,
        now=now,
    )
    store.consume(
        nonce=challenge.nonce,
        server_id=challenge.server_id,
        process_generation=challenge.process_generation,
        candidate_id=challenge.candidate_id,
        provider_id=challenge.provider_id,
        model_id=challenge.model_id,
        manifest_digest=challenge.manifest_digest,
        artifact_digest=challenge.artifact_digest,
        now=now,
    )
    return verified

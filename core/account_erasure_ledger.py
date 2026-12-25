"""Durable, owner-bound account-erasure request and stage ledger.

This module deliberately orchestrates metadata only. It does not delete data,
revoke remote credentials, purge backups, or claim account erasure complete.
Those effects require separately reviewed, least-privilege adapters.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import secrets
import sqlite3
import time
from typing import Callable, Protocol

from core.sqlite_file_security import prepare_private_sqlite_path


ERASURE_STAGES = (
    "session_revocation",
    "active_work_fence",
    "conversations",
    "memory",
    "learning",
    "knowledge",
    # The adapter must bind every OAuth writer to this exact ConversationStore fence and may complete only after every known provider grant has a confirmed revocation receipt.
    "credentials",
    "device_credentials",
    "encryption_keys",
    "exports",
    "logs_and_audit",
    "backups_and_replicas",
    "final_verification",
)
MAX_OWNER_ID = 200
MAX_KEY_LENGTH = 200
MAX_POLICY_VERSION = 80
MAX_ACTOR_ID = 200
MAX_EVIDENCE_REF = 500
MAX_ADAPTER_VERSION = 100
MAX_REASON_CODE = 100


class ErasureError(RuntimeError):
    """Base account-erasure ledger error."""


class ErasureNotFound(ErasureError):
    """Request or stage is absent or not owned by the caller."""


class ErasureConflict(ErasureError):
    """A state transition, lease, or ordering invariant was violated."""


class ErasureValidationError(ValueError):
    """Input is malformed or exceeds a documented bound."""


class StageEvidenceVerifier(Protocol):
    """Trusted host service that authenticates and atomically consumes receipts.

    Implementations must validate the receipt signature, issuer, audience,
    expiry, stage-specific effect, and every supplied claim. Consumption must
    be replay-resistant and durable. The ledger intentionally provides no
    permissive default verifier.
    """

    def verify_and_consume(self, evidence_ref: str, claims: dict) -> bool:
        """Return True only when a valid, previously unused receipt is consumed."""


def _text(value: str, name: str, maximum: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > maximum:
        raise ErasureValidationError(f"{name}_invalid")
    return value.strip()


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class AccountErasureLedger:
    """SQLite ledger for idempotent requests and fenced stage execution.

    Owner identity must be derived by the authenticated application boundary.
    The ledger accepts that identity but never authenticates callers itself.
    """

    def __init__(
        self, database_path: str | Path, *,
        stage_evidence_verifier: StageEvidenceVerifier | None = None,
    ):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ErasureValidationError("database_path_required")
        if (stage_evidence_verifier is not None
                and not callable(getattr(stage_evidence_verifier, "verify_and_consume", None))):
            raise ErasureValidationError("stage_evidence_verifier_invalid")
        self.stage_evidence_verifier = stage_evidence_verifier
        self.database_path = prepare_private_sqlite_path(database_path)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS account_erasure_requests (
                    request_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    recovery_token_hash TEXT,
                    actor_id TEXT NOT NULL,
                    policy_version TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN
                        ('accepted','in_progress','partially_blocked','failed','completed')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    UNIQUE(owner_id, idempotency_key)
                );
                CREATE INDEX IF NOT EXISTS idx_erasure_owner_created
                    ON account_erasure_requests(owner_id, created_at DESC);
                CREATE TABLE IF NOT EXISTS account_erasure_stages (
                    request_id TEXT NOT NULL REFERENCES account_erasure_requests(request_id) ON DELETE CASCADE,
                    stage_name TEXT NOT NULL,
                    ordinal INTEGER NOT NULL,
                    status TEXT NOT NULL CHECK(status IN
                        ('pending','running','completed','blocked','failed')),
                    attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts >= 0),
                    adapter_version TEXT,
                    evidence_ref TEXT,
                    reason_code TEXT,
                    started_at TEXT,
                    finished_at TEXT,
                    lease_owner TEXT,
                    lease_token TEXT,
                    lease_expires_at REAL,
                    lease_fence_evidence_ref TEXT,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(request_id, stage_name),
                    UNIQUE(request_id, ordinal)
                );
                CREATE INDEX IF NOT EXISTS idx_erasure_stage_claim
                    ON account_erasure_stages(request_id, ordinal, status);
            """)
            columns = {row["name"] for row in db.execute(
                "PRAGMA table_info(account_erasure_stages)"
            ).fetchall()}
            if "lease_fence_evidence_ref" not in columns:
                db.execute(
                    "ALTER TABLE account_erasure_stages ADD COLUMN lease_fence_evidence_ref TEXT"
                )
            request_columns = {row["name"] for row in db.execute(
                "PRAGMA table_info(account_erasure_requests)"
            ).fetchall()}
            if "recovery_token_hash" not in request_columns:
                db.execute(
                    "ALTER TABLE account_erasure_requests ADD COLUMN recovery_token_hash TEXT"
                )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_erasure_recovery_token "
                "ON account_erasure_requests(recovery_token_hash)"
            )

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA busy_timeout=10000")
            yield db
        finally:
            db.close()

    @staticmethod
    def _owner(owner_id: str) -> str:
        return _text(owner_id, "owner_id", MAX_OWNER_ID)

    @staticmethod
    def _request(row: sqlite3.Row) -> dict:
        return {
            "request_id": row["request_id"],
            "status": row["status"],
            "policy_version": row["policy_version"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def create_request(
        self, *, owner_id: str, idempotency_key: str, actor_id: str,
        policy_version: str, recovery_token_hash: str | None = None,
    ) -> dict:
        """Create one owner request; repeated keys return the original request."""
        owner = self._owner(owner_id)
        key = _text(idempotency_key, "idempotency_key", MAX_KEY_LENGTH)
        actor = _text(actor_id, "actor_id", MAX_ACTOR_ID)
        policy = _text(policy_version, "policy_version", MAX_POLICY_VERSION)
        recovery_hash = None
        if recovery_token_hash is not None:
            recovery_hash = _text(recovery_token_hash, "recovery_token_hash", 64)
            if len(recovery_hash) != 64 or any(ch not in "0123456789abcdef" for ch in recovery_hash):
                raise ErasureValidationError("recovery_token_hash_invalid")
        now = _utcnow()
        request_id = secrets.token_urlsafe(24)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                existing = db.execute(
                    "SELECT * FROM account_erasure_requests WHERE owner_id=? AND idempotency_key=?",
                    (owner, key),
                ).fetchone()
                if existing is not None:
                    # Replays must not mutate the frozen actor or policy snapshot.
                    if existing["actor_id"] != actor:
                        raise ErasureConflict("idempotency_key_actor_mismatch")
                    if existing["recovery_token_hash"] != recovery_hash:
                        raise ErasureConflict("idempotency_key_recovery_token_mismatch")
                    db.commit()
                    return self._request(existing)
                db.execute(
                    """INSERT INTO account_erasure_requests
                       (request_id, owner_id, idempotency_key, recovery_token_hash,
                        actor_id, policy_version, status, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, 'accepted', ?, ?)""",
                    (request_id, owner, key, recovery_hash, actor, policy, now, now),
                )
                db.executemany(
                    """INSERT INTO account_erasure_stages
                       (request_id, stage_name, ordinal, status, updated_at)
                       VALUES (?, ?, ?, 'pending', ?)""",
                    [(request_id, name, index, now)
                     for index, name in enumerate(ERASURE_STAGES)],
                )
                row = db.execute(
                    "SELECT * FROM account_erasure_requests WHERE request_id=?", (request_id,)
                ).fetchone()
                db.commit()
                return self._request(row)
            except Exception:
                db.rollback()
                raise

    def list_recovery_requests(self, *, recovery_token_hash: str, limit: int = 20) -> list[dict]:
        """Resolve bounded erasure status using only a client-held recovery-token digest."""
        digest = _text(recovery_token_hash, "recovery_token_hash", 64)
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            raise ErasureValidationError("recovery_token_hash_invalid")
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ErasureValidationError("request_limit_invalid")
        with self._connect() as db:
            rows = db.execute(
                """SELECT request_id, status, policy_version, created_at, updated_at
                   FROM account_erasure_requests WHERE recovery_token_hash=?
                   ORDER BY updated_at DESC, created_at DESC, request_id DESC LIMIT ?""",
                (digest, limit),
            ).fetchall()
        return [self._request(row) for row in rows]

    def list_owner_requests(self, *, owner_id: str, limit: int = 20) -> list[dict]:
        """Return bounded, owner-scoped request summaries without exposing stage secrets."""
        owner = self._owner(owner_id)
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ErasureValidationError("request_limit_invalid")
        with self._connect() as db:
            rows = db.execute(
                """SELECT request_id, status, policy_version, created_at, updated_at
                   FROM account_erasure_requests WHERE owner_id=?
                   ORDER BY updated_at DESC, created_at DESC, request_id DESC LIMIT ?""",
                (owner, limit),
            ).fetchall()
        return [self._request(row) for row in rows]

    def get_stage(self, *, owner_id: str, request_id: str, stage_name: str) -> dict:
        """Return a sanitized owner-scoped stage status for retry-safe orchestration."""
        owner = self._owner(owner_id)
        request = _text(request_id, "request_id", 100)
        stage = _text(stage_name, "stage_name", 80)
        with self._connect() as db:
            row = db.execute(
                """SELECT s.stage_name, s.status, s.attempts, s.adapter_version,
                          s.evidence_ref, s.reason_code, s.updated_at
                   FROM account_erasure_stages s
                   JOIN account_erasure_requests r ON r.request_id=s.request_id
                   WHERE r.owner_id=? AND r.request_id=? AND s.stage_name=?""",
                (owner, request, stage),
            ).fetchone()
        if row is None:
            raise ErasureNotFound("erasure_stage_not_found")
        return dict(row)

    def get_request(self, *, owner_id: str, request_id: str) -> dict:
        owner = self._owner(owner_id)
        request_id = _text(request_id, "request_id", 100)
        with self._connect() as db:
            row = db.execute(
                "SELECT * FROM account_erasure_requests WHERE request_id=? AND owner_id=?",
                (request_id, owner),
            ).fetchone()
            if row is None:
                raise ErasureNotFound("erasure_request_not_found")
            stages = db.execute(
                """SELECT stage_name, status, attempts, adapter_version, evidence_ref,
                          reason_code, started_at, finished_at,
                          lease_fence_evidence_ref, updated_at
                   FROM account_erasure_stages WHERE request_id=? ORDER BY ordinal""",
                (request_id,),
            ).fetchall()
        result = self._request(row)
        result["stages"] = [dict(stage) for stage in stages]
        return result

    @contextmanager
    def owner_data_access_guard(self, *, owner_id: str):
        """Serialize account backup/restore with erasure request creation.

        The immediate SQLite write transaction is held for the bounded local
        snapshot/publication operation. create_request uses the same database
        write lock, so an erasure request cannot race past a backup/restore
        that already passed its tombstone check.
        """
        owner = self._owner(owner_id)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT 1 FROM account_erasure_requests WHERE owner_id=? LIMIT 1",
                (owner,),
            ).fetchone()
            if row is not None:
                db.rollback()
                raise ErasureConflict("owner_erasure_tombstone_blocks_data_access")
            try:
                yield
                db.commit()
            except Exception:
                db.rollback()
                raise

    def is_owner_erasure_tombstoned(self, *, owner_id: str) -> bool:
        """Return true permanently once an owner has an erasure request.

        Failed or partially blocked requests remain tombstones: a restore must
        never resurrect data while an operator retries or investigates erasure.
        """
        owner = self._owner(owner_id)
        with self._connect() as db:
            row = db.execute(
                "SELECT 1 FROM account_erasure_requests WHERE owner_id=? LIMIT 1",
                (owner,),
            ).fetchone()
        return row is not None

    def claim_stage(
        self, *, owner_id: str, request_id: str, stage_name: str,
        worker_id: str, lease_seconds: int = 120,
    ) -> dict:
        """Claim only the next stage; running leases are never stolen by expiry."""
        owner = self._owner(owner_id)
        request_id = _text(request_id, "request_id", 100)
        stage_name = _text(stage_name, "stage_name", 80)
        worker = _text(worker_id, "worker_id", MAX_ACTOR_ID)
        if stage_name not in ERASURE_STAGES:
            raise ErasureValidationError("unknown_erasure_stage")
        if type(lease_seconds) is not int or not 10 <= lease_seconds <= 900:
            raise ErasureValidationError("lease_seconds_invalid")
        now = time.time()
        token = secrets.token_urlsafe(32)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                request = db.execute(
                    "SELECT status FROM account_erasure_requests WHERE request_id=? AND owner_id=?",
                    (request_id, owner),
                ).fetchone()
                if request is None:
                    raise ErasureNotFound("erasure_request_not_found")
                if request["status"] == "completed":
                    raise ErasureConflict("erasure_request_already_completed")
                target = db.execute(
                    "SELECT * FROM account_erasure_stages WHERE request_id=? AND stage_name=?",
                    (request_id, stage_name),
                ).fetchone()
                if target is None:
                    raise ErasureNotFound("erasure_stage_not_found")
                earlier = db.execute(
                    """SELECT stage_name FROM account_erasure_stages
                       WHERE request_id=? AND ordinal<? AND status!='completed'
                       ORDER BY ordinal LIMIT 1""",
                    (request_id, target["ordinal"]),
                ).fetchone()
                if earlier is not None:
                    raise ErasureConflict("prior_erasure_stage_incomplete")
                if target["status"] == "running":
                    raise ErasureConflict("stage_lease_requires_explicit_worker_fence")
                if target["status"] in {"completed", "blocked"}:
                    raise ErasureConflict("stage_not_claimable")
                claimed = db.execute(
                    """UPDATE account_erasure_stages
                       SET status='running', attempts=attempts+1, lease_owner=?,
                           lease_token=?, lease_expires_at=?, started_at=?, finished_at=NULL,
                           reason_code=NULL, updated_at=?
                       WHERE request_id=? AND stage_name=? AND status IN ('pending','failed')""",
                    (worker, token, now + lease_seconds, _utcnow(), _utcnow(),
                     request_id, stage_name),
                )
                if claimed.rowcount != 1:
                    raise ErasureConflict("stage_claim_raced_or_state_changed")
                db.execute(
                    """UPDATE account_erasure_requests
                       SET status='in_progress', updated_at=? WHERE request_id=? AND owner_id=?""",
                    (_utcnow(), request_id, owner),
                )
                db.commit()
                return {
                    "request_id": request_id, "stage_name": stage_name,
                    "worker_id": worker, "lease_token": token,
                    "lease_expires_at": now + lease_seconds,
                }
            except Exception:
                db.rollback()
                raise

    def reclaim_expired_stage(
        self, *, owner_id: str, request_id: str, stage_name: str,
        new_worker_id: str, worker_fence: Callable[[str, str], str],
        worker_fence_verifier: Callable[[str, dict], bool],
        lease_seconds: int = 120,
    ) -> dict:
        """Reclaim only after an external supervisor proves the old worker stopped.

        worker_fence returns an evidence reference. A separate trusted verifier must
        authenticate and atomically consume its one-time signed receipt against the
        exact owner, request, stage, worker, lease-token digest and attempt generation.
        Receipt consumption must be replay-resistant in the trusted evidence store.
        The database state is rechecked under BEGIN IMMEDIATE; a consumed receipt is
        never reusable if the subsequent ledger transaction loses a race.
        """
        owner = self._owner(owner_id)
        request_id = _text(request_id, "request_id", 100)
        stage_name = _text(stage_name, "stage_name", 80)
        new_worker = _text(new_worker_id, "worker_id", MAX_ACTOR_ID)
        if not callable(worker_fence):
            raise ErasureValidationError("worker_fence_required")
        if not callable(worker_fence_verifier):
            raise ErasureValidationError("worker_fence_verifier_required")
        if type(lease_seconds) is not int or not 10 <= lease_seconds <= 900:
            raise ErasureValidationError("lease_seconds_invalid")
        with self._connect() as db:
            row = db.execute(
                """SELECT s.lease_owner, s.lease_token, s.lease_expires_at, s.attempts
                   FROM account_erasure_stages s
                   JOIN account_erasure_requests r ON r.request_id=s.request_id
                   WHERE s.request_id=? AND s.stage_name=? AND r.owner_id=?
                     AND s.status='running'""",
                (request_id, stage_name, owner),
            ).fetchone()
        if row is None or row["lease_expires_at"] is None or row["lease_expires_at"] > time.time():
            raise ErasureConflict("stage_not_expired_or_not_running")
        proof_ref = _text(worker_fence(row["lease_owner"], row["lease_token"]),
                          "worker_fence_evidence_ref", MAX_EVIDENCE_REF)
        fence_claims = {
            "owner_id": owner, "request_id": request_id, "stage_name": stage_name,
            "worker_id": row["lease_owner"],
            "lease_token_sha256": hashlib.sha256(
                row["lease_token"].encode("utf-8")
            ).hexdigest(),
            "attempt": row["attempts"],
        }
        if worker_fence_verifier(proof_ref, fence_claims) is not True:
            raise ErasureConflict("worker_fence_receipt_invalid")
        now = time.time()
        token = secrets.token_urlsafe(32)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                current = db.execute(
                    """SELECT s.*, r.status AS request_status
                       FROM account_erasure_stages s
                       JOIN account_erasure_requests r ON r.request_id=s.request_id
                       WHERE s.request_id=? AND s.stage_name=? AND r.owner_id=?""",
                    (request_id, stage_name, owner),
                ).fetchone()
                if (current is None or current["request_status"] == "completed"
                        or current["status"] != "running"
                        or current["lease_token"] != row["lease_token"]
                        or current["lease_owner"] != row["lease_owner"]
                        or current["lease_expires_at"] is None
                        or current["lease_expires_at"] > now):
                    raise ErasureConflict("stage_lease_changed_during_fencing")
                db.execute(
                    """UPDATE account_erasure_stages
                       SET status='running', attempts=attempts+1, lease_owner=?,
                           lease_token=?, lease_expires_at=?, started_at=?, updated_at=?,
                           lease_fence_evidence_ref=?, reason_code=NULL
                       WHERE request_id=? AND stage_name=?""",
                    (new_worker, token, now + lease_seconds, _utcnow(), _utcnow(),
                     proof_ref, request_id, stage_name),
                )
                db.commit()
                return {
                    "request_id": request_id, "stage_name": stage_name,
                    "worker_id": new_worker, "lease_token": token,
                    "lease_expires_at": now + lease_seconds,
                    "prior_worker_fence_evidence_ref": proof_ref,
                }
            except Exception:
                db.rollback()
                raise

    def release_reclaimed_stage_for_retry(
        self, *, owner_id: str, request_id: str, stage_name: str,
        worker_id: str, lease_token: str,
        worker_fence: Callable[[str, str], str],
        worker_fence_verifier: Callable[[str, dict], bool],
    ) -> dict:
        """Release a reclaimed lease only after fencing its replacement worker.

        The initial reclaim fences the original worker. Before making the stage
        claimable, this second proof must establish that the replacement worker
        has also stopped; otherwise it could continue side effects after retry.
        The verifier must atomically consume a distinct, one-time receipt in its
        trusted evidence store. Reusing a receipt fails closed, even if a later
        ledger compare-and-swap does not commit.
        """
        owner = self._owner(owner_id)
        request_id = _text(request_id, "request_id", 100)
        stage_name = _text(stage_name, "stage_name", 80)
        worker = _text(worker_id, "worker_id", MAX_ACTOR_ID)
        token = _text(lease_token, "lease_token", 200)
        if not callable(worker_fence):
            raise ErasureValidationError("worker_fence_required")
        if not callable(worker_fence_verifier):
            raise ErasureValidationError("worker_fence_verifier_required")
        with self._connect() as db:
            row = db.execute(
                """SELECT s.lease_owner, s.lease_token, s.lease_expires_at, s.attempts
                   FROM account_erasure_stages s
                   JOIN account_erasure_requests r ON r.request_id=s.request_id
                   WHERE s.request_id=? AND s.stage_name=? AND r.owner_id=?
                     AND s.status='running'""",
                (request_id, stage_name, owner),
            ).fetchone()
        if (row is None or row["lease_owner"] != worker
                or row["lease_token"] != token or row["lease_expires_at"] is None
                or row["lease_expires_at"] <= time.time()):
            raise ErasureConflict("reclaimed_stage_lease_not_owned_or_active")
        proof_ref = _text(worker_fence(worker, token),
                          "worker_fence_evidence_ref", MAX_EVIDENCE_REF)
        fence_claims = {
            "owner_id": owner, "request_id": request_id, "stage_name": stage_name,
            "worker_id": worker,
            "lease_token_sha256": hashlib.sha256(
                token.encode("utf-8")
            ).hexdigest(),
            "attempt": row["attempts"],
        }
        if worker_fence_verifier(proof_ref, fence_claims) is not True:
            raise ErasureConflict("worker_fence_receipt_invalid")
        now = time.time()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                cursor = db.execute(
                    "UPDATE account_erasure_stages SET status='failed', "
                    "reason_code='worker_reclaimed_retry', finished_at=?, updated_at=?, "
                    "lease_owner=NULL, lease_token=NULL, lease_expires_at=NULL, "
                    "lease_fence_evidence_ref=? "
                    "WHERE request_id=? AND stage_name=? AND status='running' "
                    "AND lease_owner=? AND lease_token=? AND lease_expires_at>? "
                    "AND lease_fence_evidence_ref IS NOT NULL AND EXISTS ("
                    "SELECT 1 FROM account_erasure_requests r "
                    "WHERE r.request_id=account_erasure_stages.request_id "
                    "AND r.owner_id=? AND r.status!='completed')",
                    (_utcnow(), _utcnow(), proof_ref, request_id, stage_name,
                     worker, token, now, owner),
                )
                if cursor.rowcount != 1:
                    raise ErasureConflict("reclaimed_stage_lease_not_owned_or_fenced")
                db.execute(
                    "UPDATE account_erasure_requests SET status='failed', updated_at=? "
                    "WHERE request_id=? AND owner_id=?",
                    (_utcnow(), request_id, owner),
                )
                db.commit()
                return {"stage_name": stage_name, "status": "failed",
                        "reason_code": "worker_reclaimed_retry", "retryable": True,
                        "worker_fence_evidence_ref": proof_ref}
            except Exception:
                db.rollback()
                raise

    def complete_stage(
        self, *, owner_id: str, request_id: str, stage_name: str,
        worker_id: str, lease_token: str, adapter_version: str, evidence_ref: str,
    ) -> dict:
        """Complete a stage only after trusted, stage-bound receipt consumption.

        The verifier is injected once by the trusted host composition root, not
        supplied by the worker on each call. It must authenticate and atomically
        consume a one-time receipt. Receipt consumption precedes the ledger CAS:
        if the CAS subsequently loses a race, the receipt remains consumed and
        cannot be replayed against a later lease.
        """
        owner = self._owner(owner_id)
        request_id = _text(request_id, "request_id", 100)
        stage_name = _text(stage_name, "stage_name", 80)
        worker = _text(worker_id, "worker_id", MAX_ACTOR_ID)
        token = _text(lease_token, "lease_token", 200)
        version = _text(adapter_version, "adapter_version", MAX_ADAPTER_VERSION)
        evidence = _text(evidence_ref, "evidence_ref", MAX_EVIDENCE_REF)
        verifier = self.stage_evidence_verifier
        if verifier is None:
            raise ErasureConflict("trusted_stage_evidence_verifier_unavailable")

        # Snapshot the lease generation before asking the trusted receipt store
        # to consume a receipt bound to this exact attempt.
        with self._connect() as db:
            stage = db.execute(
                """SELECT s.attempts, s.lease_expires_at
                   FROM account_erasure_stages s
                   JOIN account_erasure_requests r ON r.request_id=s.request_id
                   WHERE s.request_id=? AND s.stage_name=? AND r.owner_id=?
                     AND s.status='running' AND s.lease_owner=? AND s.lease_token=?""",
                (request_id, stage_name, owner, worker, token),
            ).fetchone()
        now = time.time()
        if stage is None or stage["lease_expires_at"] is None or stage["lease_expires_at"] <= now:
            raise ErasureConflict("stage_lease_not_owned_or_expired")
        attempt = stage["attempts"]
        claims = {
            "owner_id": owner,
            "request_id": request_id,
            "stage_name": stage_name,
            "worker_id": worker,
            "lease_token_sha256": hashlib.sha256(token.encode("utf-8")).hexdigest(),
            "attempt": attempt,
            "adapter_version": version,
        }
        try:
            verified = verifier.verify_and_consume(evidence, claims)
        except Exception as exc:
            raise ErasureConflict("stage_evidence_receipt_verification_failed") from exc
        if verified is not True:
            raise ErasureConflict("stage_evidence_receipt_invalid_or_replayed")

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                cursor = db.execute(
                    """UPDATE account_erasure_stages SET status='completed',
                       adapter_version=?, evidence_ref=?, finished_at=?, updated_at=?,
                       lease_owner=NULL, lease_token=NULL, lease_expires_at=NULL
                       WHERE request_id=? AND stage_name=? AND status='running'
                         AND attempts=? AND lease_owner=? AND lease_token=? AND lease_expires_at>?
                         AND EXISTS (
                             SELECT 1 FROM account_erasure_requests r
                             WHERE r.request_id=account_erasure_stages.request_id
                               AND r.owner_id=? AND r.status!='completed'
                         )""",
                    (version, evidence, _utcnow(), _utcnow(), request_id, stage_name,
                     attempt, worker, token, time.time(), owner),
                )
                if cursor.rowcount != 1:
                    raise ErasureConflict("stage_lease_not_owned_or_expired")
                pending = db.execute(
                    """SELECT 1 FROM account_erasure_stages
                       WHERE request_id=? AND status!='completed' LIMIT 1""",
                    (request_id,),
                ).fetchone()
                status = "completed" if pending is None else "in_progress"
                db.execute(
                    """UPDATE account_erasure_requests SET status=?, updated_at=?
                       WHERE request_id=? AND owner_id=?""",
                    (status, _utcnow(), request_id, owner),
                )
                db.commit()
                return {"stage_name": stage_name, "status": "completed", "request_status": status}
            except Exception:
                db.rollback()
                raise

    def fail_stage(
        self, *, owner_id: str, request_id: str, stage_name: str,
        worker_id: str, lease_token: str, reason_code: str, blocked: bool = False,
    ) -> dict:
        """Record a bounded non-secret failure; never compensate prior deletions."""
        owner = self._owner(owner_id)
        request_id = _text(request_id, "request_id", 100)
        stage_name = _text(stage_name, "stage_name", 80)
        worker = _text(worker_id, "worker_id", MAX_ACTOR_ID)
        token = _text(lease_token, "lease_token", 200)
        reason = _text(reason_code, "reason_code", MAX_REASON_CODE)
        status = "blocked" if blocked else "failed"
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                cursor = db.execute(
                    """UPDATE account_erasure_stages SET status=?, reason_code=?,
                       finished_at=?, updated_at=?, lease_owner=NULL, lease_token=NULL,
                       lease_expires_at=NULL
                       WHERE request_id=? AND stage_name=? AND status='running'
                         AND lease_owner=? AND lease_token=? AND lease_expires_at>?
                         AND EXISTS (
                             SELECT 1 FROM account_erasure_requests r
                             WHERE r.request_id=account_erasure_stages.request_id AND r.owner_id=?
                         )""",
                    (status, reason, _utcnow(), _utcnow(), request_id, stage_name,
                     worker, token, time.time(), owner),
                )
                if cursor.rowcount != 1:
                    raise ErasureConflict("stage_lease_not_owned")
                request_status = "partially_blocked" if blocked else "failed"
                db.execute(
                    """UPDATE account_erasure_requests SET status=?, updated_at=?
                       WHERE request_id=? AND owner_id=?""",
                    (request_status, _utcnow(), request_id, owner),
                )
                db.commit()
                return {"stage_name": stage_name, "status": status, "request_status": request_status}
            except Exception:
                db.rollback()
                raise

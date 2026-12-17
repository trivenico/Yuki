"""PostgreSQL owner-operation admission and fencing primitives.

This module provides durable lease bookkeeping, not a magical transaction
across PostgreSQL and external filesystems. Callers must validate the lease
at the resource-owning boundary and must not perform irreversible side effects
outside a boundary that can enforce the current generation atomically.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import math
import time
from typing import Any
from uuid import uuid4


class OwnerOperationError(RuntimeError):
    """Base error for owner-operation coordination failures."""


class OwnerAdmissionClosed(OwnerOperationError):
    """Raised when an owner is fencing or has been erased."""


class StaleOwnerLease(OwnerOperationError):
    """Raised when a lease no longer matches the current owner generation."""


class OwnerDrainTimeout(OwnerOperationError):
    """Raised when active leases do not drain within the caller's deadline."""


@dataclass(frozen=True)
class OwnerOperationLease:
    owner_id: str
    lease_id: str
    generation: int
    purpose: str
    expires_at_epoch: float


@dataclass(frozen=True)
class OwnerFence:
    owner_id: str
    generation: int
    status: str


class PostgresOwnerOperationCoordinator:
    """Durable owner admission, generation fencing and lease-drain coordinator.

    The pool deliberately uses autocommit=False. Every state transition runs
    inside an explicit PostgreSQL transaction and serializes on the owner row.
    """

    SCHEMA_VERSION = 3

    def __init__(
        self,
        database_url: str,
        *,
        min_pool_size: int = 1,
        max_pool_size: int = 10,
        pool_timeout: float = 10.0,
    ) -> None:
        if not isinstance(database_url, str) or not database_url.strip() or len(database_url) > 4096:
            raise ValueError("database_url must be non-empty PostgreSQL connection text")
        if type(min_pool_size) is not int or type(max_pool_size) is not int:
            raise ValueError("pool sizes must be integers")
        if not 1 <= min_pool_size <= max_pool_size <= 50:
            raise ValueError("pool sizes must satisfy 1 <= min <= max <= 50")
        if (
            isinstance(pool_timeout, bool)
            or not isinstance(pool_timeout, (int, float))
            or not math.isfinite(pool_timeout)
            or not 1 <= pool_timeout <= 120
        ):
            raise ValueError("pool_timeout must be finite and between 1 and 120 seconds")

        try:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
        except ImportError as exc:
            raise RuntimeError("PostgreSQL coordination requires the production-storage extra") from exc

        self._pool: Any = ConnectionPool(
            conninfo=database_url,
            min_size=min_pool_size,
            max_size=max_pool_size,
            timeout=float(pool_timeout),
            kwargs={"row_factory": dict_row, "autocommit": False},
            open=True,
        )
        try:
            self._pool.wait(timeout=float(pool_timeout))
            self._migrate()
        except Exception:
            self._pool.close()
            raise

    def _migrate(self) -> None:
        """Install or verify the coordinator schema in one transaction."""
        with self._pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_coordinator_schema (
                        singleton BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (singleton),
                        version INTEGER NOT NULL CHECK (version > 0)
                    )"""
                )
                conn.execute(
                    """INSERT INTO yuki_owner_coordinator_schema(singleton, version)
                    VALUES (TRUE, %s) ON CONFLICT(singleton) DO NOTHING""",
                    (self.SCHEMA_VERSION,),
                )
                row = conn.execute(
                    "SELECT version FROM yuki_owner_coordinator_schema WHERE singleton = TRUE FOR UPDATE"
                ).fetchone()
                if row is None:
                    raise OwnerOperationError("owner_coordinator_schema_version_missing")
                if row["version"] in (1, 2) and self.SCHEMA_VERSION == 3:
                    # Additive v1/v2 upgrade. Existing owner state, leases,
                    # gates and consent rows are retained.
                    conn.execute(
                        """CREATE TABLE IF NOT EXISTS yuki_owner_memory_consent (
                            owner_id TEXT PRIMARY KEY REFERENCES yuki_owner_operation_state(owner_id),
                            context_enabled BOOLEAN NOT NULL,
                            revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
                            updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                        )"""
                    )
                    conn.execute(
                        """CREATE TABLE IF NOT EXISTS yuki_owner_operation_audit (
                            owner_id TEXT NOT NULL REFERENCES yuki_owner_operation_state(owner_id),
                            sequence BIGINT NOT NULL CHECK (sequence > 0),
                            event_id UUID NOT NULL UNIQUE,
                            event_type TEXT NOT NULL,
                            actor_id TEXT,
                            correlation_id TEXT,
                            payload_digest CHAR(64),
                            previous_event_hash CHAR(64) NOT NULL,
                            event_hash CHAR(64) NOT NULL,
                            created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                            PRIMARY KEY(owner_id, sequence),
                            CHECK (payload_digest IS NULL OR payload_digest ~ '^[0-9a-f]{64}
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_operation_state (
                        owner_id TEXT PRIMARY KEY,
                        generation BIGINT NOT NULL CHECK (generation >= 0),
                        status TEXT NOT NULL CHECK (status IN ('open', 'fencing', 'erased')),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                    )"""
                )
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_operation_leases (
                        lease_id UUID PRIMARY KEY,
                        owner_id TEXT NOT NULL REFERENCES yuki_owner_operation_state(owner_id),
                        generation BIGINT NOT NULL CHECK (generation >= 0),
                        purpose TEXT NOT NULL,
                        expires_at TIMESTAMPTZ NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                    )"""
                )
                conn.execute(
                    """CREATE INDEX IF NOT EXISTS yuki_owner_operation_leases_active
                    ON yuki_owner_operation_leases(owner_id, generation, expires_at)"""
                )

                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_context_gate (
                        owner_id TEXT PRIMARY KEY REFERENCES yuki_owner_operation_state(owner_id),
                        generation BIGINT NOT NULL DEFAULT 0 CHECK (generation >= 0),
                        status TEXT NOT NULL CHECK (status IN ('open', 'draining')),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                    )"""
                )
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_context_leases (
                        lease_id UUID PRIMARY KEY,
                        owner_id TEXT NOT NULL REFERENCES yuki_owner_context_gate(owner_id),
                        generation BIGINT NOT NULL CHECK (generation >= 0),
                        expires_at TIMESTAMPTZ NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                    )"""
                )
                conn.execute(
                    """CREATE INDEX IF NOT EXISTS yuki_owner_context_leases_active
                    ON yuki_owner_context_leases(owner_id, generation, expires_at)"""
                )

                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_memory_consent (
                        owner_id TEXT PRIMARY KEY REFERENCES yuki_owner_operation_state(owner_id),
                        context_enabled BOOLEAN NOT NULL,
                        revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                    )"""
                )

                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_operation_audit (
                        owner_id TEXT NOT NULL REFERENCES yuki_owner_operation_state(owner_id),
                        sequence BIGINT NOT NULL CHECK (sequence > 0),
                        event_id UUID NOT NULL UNIQUE,
                        event_type TEXT NOT NULL,
                        actor_id TEXT,
                        correlation_id TEXT,
                        payload_digest CHAR(64),
                        previous_event_hash CHAR(64) NOT NULL,
                        event_hash CHAR(64) NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
                        PRIMARY KEY(owner_id, sequence),
                        CHECK (payload_digest IS NULL OR payload_digest ~ '^[0-9a-f]{64}    @staticmethod
    def _validate_owner(owner_id: str) -> str:
        if (
            not isinstance(owner_id, str) or not owner_id or owner_id != owner_id.strip()
            or len(owner_id) > 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in owner_id)
        ):
            raise ValueError("owner_id must be bounded, trimmed text without control characters")
        return owner_id

    @staticmethod
    def _validate_purpose(purpose: str) -> str:
        if (
            not isinstance(purpose, str) or not purpose or purpose != purpose.strip()
            or len(purpose) > 128 or any(ord(ch) < 32 or ord(ch) == 127 for ch in purpose)
        ):
            raise ValueError("purpose must be bounded, trimmed text without control characters")
        return purpose

    @staticmethod
    def _duration(value: float, label: str) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(label + " must be numeric")
        result = float(value)
        if not math.isfinite(result) or not 1 <= result <= 3600:
            raise ValueError(label + " must be between 1 and 3600 seconds")
        return result

    def _ensure_owner_row(self, conn: Any, owner_id: str) -> Any:
        conn.execute(
            """INSERT INTO yuki_owner_operation_state(owner_id, generation, status)
            VALUES (%s, 0, 'open') ON CONFLICT(owner_id) DO NOTHING""",
            (owner_id,),
        )
        return conn.execute(
            "SELECT owner_id, generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR UPDATE",
            (owner_id,),
        ).fetchone()

    def acquire(self, owner_id: str, purpose: str, *, ttl_seconds: float = 60.0) -> OwnerOperationLease:
        owner_id = self._validate_owner(owner_id)
        purpose = self._validate_purpose(purpose)
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        lease_id = str(uuid4())
        with self._pool.connection() as conn:
            with conn.transaction():
                state = self._ensure_owner_row(conn, owner_id)
                if state["status"] != "open":
                    raise OwnerAdmissionClosed("owner_admission_closed")
                row = conn.execute(
                    """INSERT INTO yuki_owner_operation_leases
                    (lease_id, owner_id, generation, purpose, expires_at)
                    VALUES (%s::uuid, %s, %s, %s, clock_timestamp() + (%s * interval '1 second'))
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (lease_id, owner_id, state["generation"], purpose, ttl),
                ).fetchone()
                return OwnerOperationLease(
                    owner_id, lease_id, state["generation"], purpose, float(row["expires_epoch"])
                )

    @contextmanager
    def protect(self, lease: OwnerOperationLease):
        """Hold a PostgreSQL owner-row shared lock across a protected side effect.

        A concurrent begin_fence() must update that same owner row and therefore
        cannot close admission until this context exits. Callers must perform
        their resource mutation inside this context, not validate and mutate
        later. Keep the context short; do not make model/network calls inside it.
        """
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        owner_id = self._validate_owner(lease.owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    """SELECT s.generation, s.status, l.lease_id
                    FROM yuki_owner_operation_state AS s
                    JOIN yuki_owner_operation_leases AS l ON l.owner_id = s.owner_id
                    WHERE s.owner_id = %s AND l.lease_id = %s::uuid
                      AND l.generation = %s AND l.expires_at > clock_timestamp()
                    FOR SHARE OF s, l""",
                    (owner_id, lease.lease_id, lease.generation),
                ).fetchone()
                if (
                    row is None or row["status"] != "open"
                    or row["generation"] != lease.generation
                ):
                    raise StaleOwnerLease("owner_lease_stale")
                # The row lock is retained until the caller's side effect ends
                # and this transaction commits or rolls back.
                yield

    def validate(self, lease: OwnerOperationLease) -> None:
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        owner_id = self._validate_owner(lease.owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR SHARE",
                    (owner_id,),
                ).fetchone()
                row = conn.execute(
                    """SELECT lease_id FROM yuki_owner_operation_leases
                    WHERE lease_id = %s::uuid AND owner_id = %s AND generation = %s
                    AND expires_at > clock_timestamp()""",
                    (lease.lease_id, owner_id, lease.generation),
                ).fetchone()
                if (
                    state is None or state["status"] != "open"
                    or state["generation"] != lease.generation or row is None
                ):
                    raise StaleOwnerLease("owner_lease_stale")

    def renew(self, lease: OwnerOperationLease, *, ttl_seconds: float = 60.0) -> OwnerOperationLease:
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR UPDATE",
                    (lease.owner_id,),
                ).fetchone()
                if state is None or state["status"] != "open" or state["generation"] != lease.generation:
                    raise StaleOwnerLease("owner_lease_stale")
                row = conn.execute(
                    """UPDATE yuki_owner_operation_leases
                    SET expires_at = clock_timestamp() + (%s * interval '1 second')
                    WHERE lease_id = %s::uuid AND owner_id = %s AND generation = %s
                    AND expires_at > clock_timestamp()
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (ttl, lease.lease_id, lease.owner_id, lease.generation),
                ).fetchone()
                if row is None:
                    raise StaleOwnerLease("owner_lease_stale")
                return OwnerOperationLease(
                    lease.owner_id, lease.lease_id, lease.generation, lease.purpose,
                    float(row["expires_epoch"]),
                )

    def release(self, lease: OwnerOperationLease) -> bool:
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        with self._pool.connection() as conn:
            with conn.transaction():
                result = conn.execute(
                    "DELETE FROM yuki_owner_operation_leases WHERE lease_id = %s::uuid AND owner_id = %s",
                    (lease.lease_id, lease.owner_id),
                )
                return result.rowcount == 1

    def begin_fence(self, owner_id: str) -> OwnerFence:
        """Close admission and advance generation atomically; safe to retry."""
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                state = self._ensure_owner_row(conn, owner_id)
                if state["status"] == "erased":
                    return OwnerFence(owner_id, state["generation"], "erased")
                if state["status"] == "fencing":
                    return OwnerFence(owner_id, state["generation"], "fencing")
                row = conn.execute(
                    """UPDATE yuki_owner_operation_state
                    SET status = 'fencing', generation = generation + 1,
                        updated_at = clock_timestamp()
                    WHERE owner_id = %s
                    RETURNING generation, status""",
                    (owner_id,),
                ).fetchone()
                return OwnerFence(owner_id, row["generation"], row["status"])

    def active_lease_count(self, fence: OwnerFence) -> int:
        if not isinstance(fence, OwnerFence) or fence.status not in {"fencing", "erased"}:
            raise ValueError("a fencing state is required")
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR SHARE",
                    (fence.owner_id,),
                ).fetchone()
                if state is None or state["generation"] != fence.generation or state["status"] != fence.status:
                    raise StaleOwnerLease("owner_fence_stale")
                row = conn.execute(
                    """SELECT
                        (SELECT COUNT(*) FROM yuki_owner_operation_leases
                         WHERE owner_id = %s AND generation < %s
                           AND expires_at > clock_timestamp()) +
                        (SELECT COUNT(*) FROM yuki_owner_context_leases
                         WHERE owner_id = %s AND expires_at > clock_timestamp())
                        AS active_count""",
                    (fence.owner_id, fence.generation, fence.owner_id),
                ).fetchone()
                return int(row["active_count"])

    def wait_for_drain(self, fence: OwnerFence, *, timeout_seconds: float = 30.0,
                       poll_interval_seconds: float = 0.1) -> None:
        timeout = self._duration(timeout_seconds, "timeout_seconds")
        if (
            isinstance(poll_interval_seconds, bool)
            or not isinstance(poll_interval_seconds, (int, float))
            or not math.isfinite(poll_interval_seconds)
            or not 0.01 <= poll_interval_seconds <= 30
        ):
            raise ValueError("poll_interval_seconds must be between 0.01 and 30 seconds")
        interval = float(poll_interval_seconds)
        if interval > timeout:
            raise ValueError("poll interval cannot exceed timeout")
        deadline = time.monotonic() + timeout
        while True:
            if self.active_lease_count(fence) == 0:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OwnerDrainTimeout("owner_operation_drain_timeout")
            time.sleep(min(interval, remaining))

    def mark_erased(self, fence: OwnerFence) -> OwnerFence:
        """Persist an erased tombstone only after all old-generation leases drain."""
        if not isinstance(fence, OwnerFence) or fence.status != "fencing":
            raise ValueError("an active fence is required")
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR UPDATE",
                    (fence.owner_id,),
                ).fetchone()
                if state is None or state["generation"] != fence.generation or state["status"] != "fencing":
                    raise StaleOwnerLease("owner_fence_stale")
                active = conn.execute(
                    """SELECT
                        (SELECT COUNT(*) FROM yuki_owner_operation_leases
                         WHERE owner_id = %s AND generation < %s
                           AND expires_at > clock_timestamp()) +
                        (SELECT COUNT(*) FROM yuki_owner_context_leases
                         WHERE owner_id = %s AND expires_at > clock_timestamp())
                        AS active_count""",
                    (fence.owner_id, fence.generation, fence.owner_id),
                ).fetchone()["active_count"]
                if active:
                    raise OwnerOperationError("owner_operations_still_active")
                conn.execute(
                    """UPDATE yuki_owner_operation_state SET status = 'erased',
                    updated_at = clock_timestamp() WHERE owner_id = %s""",
                    (fence.owner_id,),
                )
                return OwnerFence(fence.owner_id, fence.generation, "erased")

    @contextmanager
    def context_transition_lock(self, owner_id: str):
        """Serialize consent transitions across API workers for one owner.

        A session-level advisory lock is intentionally independent of the
        context-gate row lock, so admitted requests can renew while a drain
        waits. The lock is held on one pooled connection for the full workflow.
        """
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            acquired = False
            try:
                conn.execute(
                    "SELECT pg_advisory_lock(hashtextextended(%s, %s))",
                    (owner_id, 7319421),
                )
                conn.commit()
                acquired = True
                yield
            finally:
                if acquired:
                    try:
                        unlocked = conn.execute(
                            "SELECT pg_advisory_unlock(hashtextextended(%s, %s)) AS unlocked",
                            (owner_id, 7319421),
                        ).fetchone()
                        conn.commit()
                        if not unlocked or unlocked.get("unlocked") is not True:
                            raise OwnerOperationError("owner_context_transition_lock_not_released")
                    except Exception:
                        # Never return a possibly lock-owning session to the pool.
                        try:
                            conn.close()
                        finally:
                            raise
                else:
                    # Acquisition/commit may have failed after PostgreSQL granted
                    # the session lock; discard the session to release any lock.
                    try:
                        conn.close()
                    except Exception:
                        pass

    def _ensure_context_gate_row(self, conn: Any, owner_id: str) -> Any:
        self._ensure_owner_row(conn, owner_id)
        conn.execute(
            """INSERT INTO yuki_owner_context_gate(owner_id, generation, status)
            VALUES (%s, 0, 'open') ON CONFLICT(owner_id) DO NOTHING""",
            (owner_id,),
        )
        return conn.execute(
            """SELECT owner_id, generation, status FROM yuki_owner_context_gate
            WHERE owner_id = %s FOR UPDATE""",
            (owner_id,),
        ).fetchone()

    def acquire_context_use(self, owner_id: str, *, ttl_seconds: float = 60.0):
        """Admit one model-context use while the reversible gate is open.

        Consent must still be checked by the caller inside the returned scope.
        Withdrawal first drains this gate, persists consent=false, then reopens.
        """
        owner_id = self._validate_owner(owner_id)
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        lease_id = str(uuid4())
        with self._pool.connection() as conn:
            with conn.transaction():
                owner = self._ensure_owner_row(conn, owner_id)
                if owner["status"] != "open":
                    raise OwnerAdmissionClosed("owner_admission_closed")
                gate = self._ensure_context_gate_row(conn, owner_id)
                if gate["status"] != "open":
                    raise OwnerAdmissionClosed("owner_context_admission_closed")
                row = conn.execute(
                    """INSERT INTO yuki_owner_context_leases
                    (lease_id, owner_id, generation, expires_at)
                    VALUES (%s::uuid, %s, %s,
                        clock_timestamp() + (%s * interval '1 second'))
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (lease_id, owner_id, gate["generation"], ttl),
                ).fetchone()
                return {
                    "owner_id": owner_id, "lease_id": lease_id,
                    "generation": gate["generation"],
                    "expires_at_epoch": float(row["expires_epoch"]),
                }

    def renew_context_use(self, lease: dict, *, ttl_seconds: float = 60.0) -> dict:
        """Renew an active context lease only while its gate generation is open."""
        if not isinstance(lease, dict):
            raise TypeError("lease must be a context lease mapping")
        owner_id = self._validate_owner(lease.get("owner_id"))
        lease_id = lease.get("lease_id")
        generation = lease.get("generation")
        if not isinstance(lease_id, str) or not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context lease")
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        with self._pool.connection() as conn:
            with conn.transaction():
                owner = conn.execute(
                    """SELECT status FROM yuki_owner_operation_state
                    WHERE owner_id = %s FOR SHARE""", (owner_id,)
                ).fetchone()
                if owner is None or owner["status"] != "open":
                    raise StaleOwnerLease("owner_context_lease_stale")
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR UPDATE""", (owner_id,)
                ).fetchone()
                if gate is None or not (
                    (gate["status"] == "open" and gate["generation"] == generation)
                    or (gate["status"] == "draining" and gate["generation"] == generation + 1)
                ):
                    raise StaleOwnerLease("owner_context_lease_stale")
                row = conn.execute(
                    """UPDATE yuki_owner_context_leases
                    SET expires_at = clock_timestamp() + (%s * interval '1 second')
                    WHERE lease_id = %s::uuid AND owner_id = %s AND generation = %s
                      AND expires_at > clock_timestamp()
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (ttl, lease_id, owner_id, generation),
                ).fetchone()
                if row is None:
                    raise StaleOwnerLease("owner_context_lease_stale")
                return {**lease, "expires_at_epoch": float(row["expires_epoch"])}

    def release_context_use(self, lease: dict) -> bool:
        if not isinstance(lease, dict):
            raise TypeError("lease must be a context lease mapping")
        owner_id = self._validate_owner(lease.get("owner_id"))
        lease_id = lease.get("lease_id")
        if not isinstance(lease_id, str):
            raise ValueError("invalid context lease")
        with self._pool.connection() as conn:
            with conn.transaction():
                result = conn.execute(
                    """DELETE FROM yuki_owner_context_leases
                    WHERE lease_id = %s::uuid AND owner_id = %s""",
                    (lease_id, owner_id),
                )
                return result.rowcount == 1

    def begin_context_drain(self, owner_id: str) -> dict:
        """Stop new context use without closing ordinary owner operations."""
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                self._ensure_owner_row(conn, owner_id)
                gate = self._ensure_context_gate_row(conn, owner_id)
                if gate["status"] == "draining":
                    return {"owner_id": owner_id, "generation": gate["generation"], "status": "draining"}
                row = conn.execute(
                    """UPDATE yuki_owner_context_gate
                    SET status = 'draining', generation = generation + 1,
                        updated_at = clock_timestamp()
                    WHERE owner_id = %s
                    RETURNING generation, status""", (owner_id,)
                ).fetchone()
                return {"owner_id": owner_id, "generation": row["generation"], "status": row["status"]}

    def context_drain_count(self, drain: dict) -> int:
        if not isinstance(drain, dict) or drain.get("status") != "draining":
            raise ValueError("a context drain token is required")
        owner_id = self._validate_owner(drain.get("owner_id"))
        generation = drain.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context drain generation")
        with self._pool.connection() as conn:
            with conn.transaction():
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR SHARE""", (owner_id,)
                ).fetchone()
                if gate is None or gate["generation"] != generation or gate["status"] != "draining":
                    raise StaleOwnerLease("owner_context_drain_stale")
                row = conn.execute(
                    """SELECT COUNT(*) AS active_count FROM yuki_owner_context_leases
                    WHERE owner_id = %s AND generation < %s
                      AND expires_at > clock_timestamp()""",
                    (owner_id, generation),
                ).fetchone()
                return int(row["active_count"])

    def wait_for_context_drain(self, drain: dict, *, timeout_seconds: float = 30.0,
                               poll_interval_seconds: float = 0.1) -> None:
        timeout = self._duration(timeout_seconds, "timeout_seconds")
        if (isinstance(poll_interval_seconds, bool)
            or not isinstance(poll_interval_seconds, (int, float))
            or not math.isfinite(poll_interval_seconds)
            or not 0.01 <= poll_interval_seconds <= 30):
            raise ValueError("poll_interval_seconds must be between 0.01 and 30 seconds")
        interval = float(poll_interval_seconds)
        if interval > timeout:
            raise ValueError("poll interval cannot exceed timeout")
        deadline = time.monotonic() + timeout
        while True:
            if self.context_drain_count(drain) == 0:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OwnerDrainTimeout("owner_context_drain_timeout")
            time.sleep(min(interval, remaining))

    def reopen_context_gate(self, drain: dict) -> None:
        """Reopen only the matching drained generation.

        The caller must persist the desired consent state before invoking this.
        A crash or persistence failure therefore leaves context admission closed.
        """
        if not isinstance(drain, dict) or drain.get("status") != "draining":
            raise ValueError("a context drain token is required")
        owner_id = self._validate_owner(drain.get("owner_id"))
        generation = drain.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context drain generation")
        with self._pool.connection() as conn:
            with conn.transaction():
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR UPDATE""", (owner_id,)
                ).fetchone()
                if gate is None or gate["generation"] != generation or gate["status"] != "draining":
                    raise StaleOwnerLease("owner_context_drain_stale")
                active = conn.execute(
                    """SELECT COUNT(*) AS active_count FROM yuki_owner_context_leases
                    WHERE owner_id = %s AND generation < %s
                      AND expires_at > clock_timestamp()""", (owner_id, generation)
                ).fetchone()["active_count"]
                if active:
                    raise OwnerOperationError("owner_context_operations_still_active")
                conn.execute(
                    """UPDATE yuki_owner_context_gate SET status = 'open',
                    updated_at = clock_timestamp() WHERE owner_id = %s""", (owner_id,)
                )


    def memory_context_enabled(self, owner_id: str) -> bool:
        """Read durable owner consent; absent rows are disabled by default."""
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    "SELECT context_enabled FROM yuki_owner_memory_consent WHERE owner_id = %s",
                    (owner_id,),
                ).fetchone()
                return False if row is None else row["context_enabled"]

    def set_memory_context_enabled(self, owner_id: str, enabled: bool) -> None:
        """Administrative/store write; service transitions should use atomic commit."""
        owner_id = self._validate_owner(owner_id)
        if type(enabled) is not bool:
            raise ValueError("memory_context_consent_must_be_boolean")
        with self._pool.connection() as conn:
            with conn.transaction():
                self._ensure_owner_row(conn, owner_id)
                conn.execute(
                    """INSERT INTO yuki_owner_memory_consent
                    (owner_id, context_enabled, revision)
                    VALUES (%s, %s, 1)
                    ON CONFLICT(owner_id) DO UPDATE SET
                      context_enabled = EXCLUDED.context_enabled,
                      revision = yuki_owner_memory_consent.revision + 1,
                      updated_at = clock_timestamp()""",
                    (owner_id, enabled),
                )

    def commit_memory_context_transition(self, drain: dict, enabled: bool) -> None:
        """Persist consent and reopen the matching drained gate atomically."""
        if type(enabled) is not bool:
            raise ValueError("memory_context_consent_must_be_boolean")
        if not isinstance(drain, dict) or drain.get("status") != "draining":
            raise ValueError("a context drain token is required")
        owner_id = self._validate_owner(drain.get("owner_id"))
        generation = drain.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context drain generation")
        with self._pool.connection() as conn:
            with conn.transaction():
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR UPDATE""", (owner_id,)
                ).fetchone()
                if gate is None or gate["generation"] != generation or gate["status"] != "draining":
                    raise StaleOwnerLease("owner_context_drain_stale")
                active = conn.execute(
                    """SELECT COUNT(*) AS active_count FROM yuki_owner_context_leases
                    WHERE owner_id = %s AND generation < %s
                      AND expires_at > clock_timestamp()""", (owner_id, generation)
                ).fetchone()["active_count"]
                if active:
                    raise OwnerOperationError("owner_context_operations_still_active")
                conn.execute(
                    """INSERT INTO yuki_owner_memory_consent
                    (owner_id, context_enabled, revision)
                    VALUES (%s, %s, 1)
                    ON CONFLICT(owner_id) DO UPDATE SET
                      context_enabled = EXCLUDED.context_enabled,
                      revision = yuki_owner_memory_consent.revision + 1,
                      updated_at = clock_timestamp()""",
                    (owner_id, enabled),
                )
                conn.execute(
                    """UPDATE yuki_owner_context_gate SET status = 'open',
                    updated_at = clock_timestamp() WHERE owner_id = %s""", (owner_id,)
                )

    @staticmethod
    def _audit_hash(
        owner_id: str, sequence: int, event_id: str, event_type: str,
        actor_id: str | None, correlation_id: str | None,
        payload_digest: str | None, previous_event_hash: str, created_at: str,
    ) -> str:
        canonical = json.dumps(
            [owner_id, sequence, event_id, event_type, actor_id,
             correlation_id, payload_digest, previous_event_hash, created_at],
            ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    @staticmethod
    def _audit_text(value: str | None, label: str, limit: int) -> str | None:
        if value is None:
            return None
        if (not isinstance(value, str) or not value or value != value.strip()
                or len(value) > limit
                or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):
            raise ValueError(label + "_invalid")
        return value

    def _append_audit_event(
        self, conn: Any, owner_id: str, event_type: str, *,
        actor_id: str | None = None, correlation_id: str | None = None,
        payload_digest: str | None = None,
    ) -> dict:
        owner_id = self._validate_owner(owner_id)
        event_type = self._audit_text(event_type, "audit_event_type", 128)
        actor_id = self._audit_text(actor_id, "audit_actor_id", 256)
        correlation_id = self._audit_text(correlation_id, "audit_correlation_id", 128)
        if payload_digest is not None and (
            not isinstance(payload_digest, str)
            or len(payload_digest) != 64
            or any(ch not in "0123456789abcdef" for ch in payload_digest)
        ):
            raise ValueError("audit_payload_digest_invalid")
        self._ensure_owner_row(conn, owner_id)
        previous = conn.execute(
            """SELECT sequence, event_hash FROM yuki_owner_operation_audit
            WHERE owner_id = %s ORDER BY sequence DESC LIMIT 1""", (owner_id,)
        ).fetchone()
        sequence = 1 if previous is None else previous["sequence"] + 1
        previous_hash = "0" * 64 if previous is None else previous["event_hash"]
        event_id = str(uuid4())
        row = conn.execute(
            """INSERT INTO yuki_owner_operation_audit
            (owner_id, sequence, event_id, event_type, actor_id, correlation_id,
             payload_digest, previous_event_hash, event_hash)
            VALUES (%s, %s, %s::uuid, %s, %s, %s, %s, %s, %s)
            RETURNING created_at""",
            (owner_id, sequence, event_id, event_type, actor_id, correlation_id,
             payload_digest, previous_hash, "0" * 64),
        ).fetchone()
        created_at = row["created_at"].isoformat()
        event_hash = self._audit_hash(
            owner_id, sequence, event_id, event_type, actor_id, correlation_id,
            payload_digest, previous_hash, created_at,
        )
        conn.execute(
            """UPDATE yuki_owner_operation_audit SET event_hash = %s
            WHERE owner_id = %s AND sequence = %s""",
            (event_hash, owner_id, sequence),
        )
        return {
            "owner_id": owner_id, "sequence": sequence, "event_id": event_id,
            "event_type": event_type, "actor_id": actor_id,
            "correlation_id": correlation_id, "payload_digest": payload_digest,
            "previous_event_hash": previous_hash, "event_hash": event_hash,
            "created_at": created_at,
        }

    def append_audit_event(
        self, owner_id: str, event_type: str, *,
        actor_id: str | None = None, correlation_id: str | None = None,
        payload_digest: str | None = None,
    ) -> dict:
        """Append minimal metadata to an owner-scoped, hash-chained audit log."""
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                return self._append_audit_event(
                    conn, owner_id, event_type, actor_id=actor_id,
                    correlation_id=correlation_id, payload_digest=payload_digest,
                )

    def verify_audit_chain(self, owner_id: str) -> dict:
        """Recompute one owner's chain; detects edits, gaps and reordering."""
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                rows = conn.execute(
                    """SELECT sequence, event_id::text AS event_id, event_type,
                    actor_id, correlation_id, payload_digest, previous_event_hash,
                    event_hash, created_at
                    FROM yuki_owner_operation_audit
                    WHERE owner_id = %s ORDER BY sequence""", (owner_id,)
                ).fetchall()
        previous_hash = "0" * 64
        expected_sequence = 1
        for row in rows:
            created_at = row["created_at"].isoformat()
            calculated = self._audit_hash(
                owner_id, row["sequence"], row["event_id"], row["event_type"],
                row["actor_id"], row["correlation_id"],
                row["payload_digest"].strip() if row["payload_digest"] is not None else None,
                previous_hash, created_at,
            )
            if (row["sequence"] != expected_sequence
                    or row["previous_event_hash"].strip() != previous_hash
                    or row["event_hash"].strip() != calculated):
                return {"valid": False, "events_checked": expected_sequence - 1}
            previous_hash = calculated
            expected_sequence += 1
        return {"valid": True, "events_checked": len(rows)}

    def close(self) -> None:
        self._pool.close()
)
                        )"""
                    )
                    conn.execute(
                        "UPDATE yuki_owner_coordinator_schema SET version = %s WHERE singleton = TRUE",
                        (self.SCHEMA_VERSION,),
                    )
                elif row["version"] != self.SCHEMA_VERSION:
                    raise OwnerOperationError("owner_coordinator_schema_version_mismatch")

                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_operation_state (
                        owner_id TEXT PRIMARY KEY,
                        generation BIGINT NOT NULL CHECK (generation >= 0),
                        status TEXT NOT NULL CHECK (status IN ('open', 'fencing', 'erased')),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                    )"""
                )
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_operation_leases (
                        lease_id UUID PRIMARY KEY,
                        owner_id TEXT NOT NULL REFERENCES yuki_owner_operation_state(owner_id),
                        generation BIGINT NOT NULL CHECK (generation >= 0),
                        purpose TEXT NOT NULL,
                        expires_at TIMESTAMPTZ NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                    )"""
                )
                conn.execute(
                    """CREATE INDEX IF NOT EXISTS yuki_owner_operation_leases_active
                    ON yuki_owner_operation_leases(owner_id, generation, expires_at)"""
                )

                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_context_gate (
                        owner_id TEXT PRIMARY KEY REFERENCES yuki_owner_operation_state(owner_id),
                        generation BIGINT NOT NULL DEFAULT 0 CHECK (generation >= 0),
                        status TEXT NOT NULL CHECK (status IN ('open', 'draining')),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                    )"""
                )
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_context_leases (
                        lease_id UUID PRIMARY KEY,
                        owner_id TEXT NOT NULL REFERENCES yuki_owner_context_gate(owner_id),
                        generation BIGINT NOT NULL CHECK (generation >= 0),
                        expires_at TIMESTAMPTZ NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                    )"""
                )
                conn.execute(
                    """CREATE INDEX IF NOT EXISTS yuki_owner_context_leases_active
                    ON yuki_owner_context_leases(owner_id, generation, expires_at)"""
                )

                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_memory_consent (
                        owner_id TEXT PRIMARY KEY REFERENCES yuki_owner_operation_state(owner_id),
                        context_enabled BOOLEAN NOT NULL,
                        revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                    )"""
                )

    @staticmethod
    def _validate_owner(owner_id: str) -> str:
        if (
            not isinstance(owner_id, str) or not owner_id or owner_id != owner_id.strip()
            or len(owner_id) > 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in owner_id)
        ):
            raise ValueError("owner_id must be bounded, trimmed text without control characters")
        return owner_id

    @staticmethod
    def _validate_purpose(purpose: str) -> str:
        if (
            not isinstance(purpose, str) or not purpose or purpose != purpose.strip()
            or len(purpose) > 128 or any(ord(ch) < 32 or ord(ch) == 127 for ch in purpose)
        ):
            raise ValueError("purpose must be bounded, trimmed text without control characters")
        return purpose

    @staticmethod
    def _duration(value: float, label: str) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(label + " must be numeric")
        result = float(value)
        if not math.isfinite(result) or not 1 <= result <= 3600:
            raise ValueError(label + " must be between 1 and 3600 seconds")
        return result

    def _ensure_owner_row(self, conn: Any, owner_id: str) -> Any:
        conn.execute(
            """INSERT INTO yuki_owner_operation_state(owner_id, generation, status)
            VALUES (%s, 0, 'open') ON CONFLICT(owner_id) DO NOTHING""",
            (owner_id,),
        )
        return conn.execute(
            "SELECT owner_id, generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR UPDATE",
            (owner_id,),
        ).fetchone()

    def acquire(self, owner_id: str, purpose: str, *, ttl_seconds: float = 60.0) -> OwnerOperationLease:
        owner_id = self._validate_owner(owner_id)
        purpose = self._validate_purpose(purpose)
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        lease_id = str(uuid4())
        with self._pool.connection() as conn:
            with conn.transaction():
                state = self._ensure_owner_row(conn, owner_id)
                if state["status"] != "open":
                    raise OwnerAdmissionClosed("owner_admission_closed")
                row = conn.execute(
                    """INSERT INTO yuki_owner_operation_leases
                    (lease_id, owner_id, generation, purpose, expires_at)
                    VALUES (%s::uuid, %s, %s, %s, clock_timestamp() + (%s * interval '1 second'))
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (lease_id, owner_id, state["generation"], purpose, ttl),
                ).fetchone()
                return OwnerOperationLease(
                    owner_id, lease_id, state["generation"], purpose, float(row["expires_epoch"])
                )

    @contextmanager
    def protect(self, lease: OwnerOperationLease):
        """Hold a PostgreSQL owner-row shared lock across a protected side effect.

        A concurrent begin_fence() must update that same owner row and therefore
        cannot close admission until this context exits. Callers must perform
        their resource mutation inside this context, not validate and mutate
        later. Keep the context short; do not make model/network calls inside it.
        """
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        owner_id = self._validate_owner(lease.owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    """SELECT s.generation, s.status, l.lease_id
                    FROM yuki_owner_operation_state AS s
                    JOIN yuki_owner_operation_leases AS l ON l.owner_id = s.owner_id
                    WHERE s.owner_id = %s AND l.lease_id = %s::uuid
                      AND l.generation = %s AND l.expires_at > clock_timestamp()
                    FOR SHARE OF s, l""",
                    (owner_id, lease.lease_id, lease.generation),
                ).fetchone()
                if (
                    row is None or row["status"] != "open"
                    or row["generation"] != lease.generation
                ):
                    raise StaleOwnerLease("owner_lease_stale")
                # The row lock is retained until the caller's side effect ends
                # and this transaction commits or rolls back.
                yield

    def validate(self, lease: OwnerOperationLease) -> None:
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        owner_id = self._validate_owner(lease.owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR SHARE",
                    (owner_id,),
                ).fetchone()
                row = conn.execute(
                    """SELECT lease_id FROM yuki_owner_operation_leases
                    WHERE lease_id = %s::uuid AND owner_id = %s AND generation = %s
                    AND expires_at > clock_timestamp()""",
                    (lease.lease_id, owner_id, lease.generation),
                ).fetchone()
                if (
                    state is None or state["status"] != "open"
                    or state["generation"] != lease.generation or row is None
                ):
                    raise StaleOwnerLease("owner_lease_stale")

    def renew(self, lease: OwnerOperationLease, *, ttl_seconds: float = 60.0) -> OwnerOperationLease:
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR UPDATE",
                    (lease.owner_id,),
                ).fetchone()
                if state is None or state["status"] != "open" or state["generation"] != lease.generation:
                    raise StaleOwnerLease("owner_lease_stale")
                row = conn.execute(
                    """UPDATE yuki_owner_operation_leases
                    SET expires_at = clock_timestamp() + (%s * interval '1 second')
                    WHERE lease_id = %s::uuid AND owner_id = %s AND generation = %s
                    AND expires_at > clock_timestamp()
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (ttl, lease.lease_id, lease.owner_id, lease.generation),
                ).fetchone()
                if row is None:
                    raise StaleOwnerLease("owner_lease_stale")
                return OwnerOperationLease(
                    lease.owner_id, lease.lease_id, lease.generation, lease.purpose,
                    float(row["expires_epoch"]),
                )

    def release(self, lease: OwnerOperationLease) -> bool:
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        with self._pool.connection() as conn:
            with conn.transaction():
                result = conn.execute(
                    "DELETE FROM yuki_owner_operation_leases WHERE lease_id = %s::uuid AND owner_id = %s",
                    (lease.lease_id, lease.owner_id),
                )
                return result.rowcount == 1

    def begin_fence(self, owner_id: str) -> OwnerFence:
        """Close admission and advance generation atomically; safe to retry."""
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                state = self._ensure_owner_row(conn, owner_id)
                if state["status"] == "erased":
                    return OwnerFence(owner_id, state["generation"], "erased")
                if state["status"] == "fencing":
                    return OwnerFence(owner_id, state["generation"], "fencing")
                row = conn.execute(
                    """UPDATE yuki_owner_operation_state
                    SET status = 'fencing', generation = generation + 1,
                        updated_at = clock_timestamp()
                    WHERE owner_id = %s
                    RETURNING generation, status""",
                    (owner_id,),
                ).fetchone()
                return OwnerFence(owner_id, row["generation"], row["status"])

    def active_lease_count(self, fence: OwnerFence) -> int:
        if not isinstance(fence, OwnerFence) or fence.status not in {"fencing", "erased"}:
            raise ValueError("a fencing state is required")
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR SHARE",
                    (fence.owner_id,),
                ).fetchone()
                if state is None or state["generation"] != fence.generation or state["status"] != fence.status:
                    raise StaleOwnerLease("owner_fence_stale")
                row = conn.execute(
                    """SELECT
                        (SELECT COUNT(*) FROM yuki_owner_operation_leases
                         WHERE owner_id = %s AND generation < %s
                           AND expires_at > clock_timestamp()) +
                        (SELECT COUNT(*) FROM yuki_owner_context_leases
                         WHERE owner_id = %s AND expires_at > clock_timestamp())
                        AS active_count""",
                    (fence.owner_id, fence.generation, fence.owner_id),
                ).fetchone()
                return int(row["active_count"])

    def wait_for_drain(self, fence: OwnerFence, *, timeout_seconds: float = 30.0,
                       poll_interval_seconds: float = 0.1) -> None:
        timeout = self._duration(timeout_seconds, "timeout_seconds")
        if (
            isinstance(poll_interval_seconds, bool)
            or not isinstance(poll_interval_seconds, (int, float))
            or not math.isfinite(poll_interval_seconds)
            or not 0.01 <= poll_interval_seconds <= 30
        ):
            raise ValueError("poll_interval_seconds must be between 0.01 and 30 seconds")
        interval = float(poll_interval_seconds)
        if interval > timeout:
            raise ValueError("poll interval cannot exceed timeout")
        deadline = time.monotonic() + timeout
        while True:
            if self.active_lease_count(fence) == 0:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OwnerDrainTimeout("owner_operation_drain_timeout")
            time.sleep(min(interval, remaining))

    def mark_erased(self, fence: OwnerFence) -> OwnerFence:
        """Persist an erased tombstone only after all old-generation leases drain."""
        if not isinstance(fence, OwnerFence) or fence.status != "fencing":
            raise ValueError("an active fence is required")
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR UPDATE",
                    (fence.owner_id,),
                ).fetchone()
                if state is None or state["generation"] != fence.generation or state["status"] != "fencing":
                    raise StaleOwnerLease("owner_fence_stale")
                active = conn.execute(
                    """SELECT
                        (SELECT COUNT(*) FROM yuki_owner_operation_leases
                         WHERE owner_id = %s AND generation < %s
                           AND expires_at > clock_timestamp()) +
                        (SELECT COUNT(*) FROM yuki_owner_context_leases
                         WHERE owner_id = %s AND expires_at > clock_timestamp())
                        AS active_count""",
                    (fence.owner_id, fence.generation, fence.owner_id),
                ).fetchone()["active_count"]
                if active:
                    raise OwnerOperationError("owner_operations_still_active")
                conn.execute(
                    """UPDATE yuki_owner_operation_state SET status = 'erased',
                    updated_at = clock_timestamp() WHERE owner_id = %s""",
                    (fence.owner_id,),
                )
                return OwnerFence(fence.owner_id, fence.generation, "erased")

    @contextmanager
    def context_transition_lock(self, owner_id: str):
        """Serialize consent transitions across API workers for one owner.

        A session-level advisory lock is intentionally independent of the
        context-gate row lock, so admitted requests can renew while a drain
        waits. The lock is held on one pooled connection for the full workflow.
        """
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            acquired = False
            try:
                conn.execute(
                    "SELECT pg_advisory_lock(hashtextextended(%s, %s))",
                    (owner_id, 7319421),
                )
                conn.commit()
                acquired = True
                yield
            finally:
                if acquired:
                    try:
                        unlocked = conn.execute(
                            "SELECT pg_advisory_unlock(hashtextextended(%s, %s)) AS unlocked",
                            (owner_id, 7319421),
                        ).fetchone()
                        conn.commit()
                        if not unlocked or unlocked.get("unlocked") is not True:
                            raise OwnerOperationError("owner_context_transition_lock_not_released")
                    except Exception:
                        # Never return a possibly lock-owning session to the pool.
                        try:
                            conn.close()
                        finally:
                            raise
                else:
                    # Acquisition/commit may have failed after PostgreSQL granted
                    # the session lock; discard the session to release any lock.
                    try:
                        conn.close()
                    except Exception:
                        pass

    def _ensure_context_gate_row(self, conn: Any, owner_id: str) -> Any:
        self._ensure_owner_row(conn, owner_id)
        conn.execute(
            """INSERT INTO yuki_owner_context_gate(owner_id, generation, status)
            VALUES (%s, 0, 'open') ON CONFLICT(owner_id) DO NOTHING""",
            (owner_id,),
        )
        return conn.execute(
            """SELECT owner_id, generation, status FROM yuki_owner_context_gate
            WHERE owner_id = %s FOR UPDATE""",
            (owner_id,),
        ).fetchone()

    def acquire_context_use(self, owner_id: str, *, ttl_seconds: float = 60.0):
        """Admit one model-context use while the reversible gate is open.

        Consent must still be checked by the caller inside the returned scope.
        Withdrawal first drains this gate, persists consent=false, then reopens.
        """
        owner_id = self._validate_owner(owner_id)
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        lease_id = str(uuid4())
        with self._pool.connection() as conn:
            with conn.transaction():
                owner = self._ensure_owner_row(conn, owner_id)
                if owner["status"] != "open":
                    raise OwnerAdmissionClosed("owner_admission_closed")
                gate = self._ensure_context_gate_row(conn, owner_id)
                if gate["status"] != "open":
                    raise OwnerAdmissionClosed("owner_context_admission_closed")
                row = conn.execute(
                    """INSERT INTO yuki_owner_context_leases
                    (lease_id, owner_id, generation, expires_at)
                    VALUES (%s::uuid, %s, %s,
                        clock_timestamp() + (%s * interval '1 second'))
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (lease_id, owner_id, gate["generation"], ttl),
                ).fetchone()
                return {
                    "owner_id": owner_id, "lease_id": lease_id,
                    "generation": gate["generation"],
                    "expires_at_epoch": float(row["expires_epoch"]),
                }

    def renew_context_use(self, lease: dict, *, ttl_seconds: float = 60.0) -> dict:
        """Renew an active context lease only while its gate generation is open."""
        if not isinstance(lease, dict):
            raise TypeError("lease must be a context lease mapping")
        owner_id = self._validate_owner(lease.get("owner_id"))
        lease_id = lease.get("lease_id")
        generation = lease.get("generation")
        if not isinstance(lease_id, str) or not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context lease")
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        with self._pool.connection() as conn:
            with conn.transaction():
                owner = conn.execute(
                    """SELECT status FROM yuki_owner_operation_state
                    WHERE owner_id = %s FOR SHARE""", (owner_id,)
                ).fetchone()
                if owner is None or owner["status"] != "open":
                    raise StaleOwnerLease("owner_context_lease_stale")
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR UPDATE""", (owner_id,)
                ).fetchone()
                if gate is None or not (
                    (gate["status"] == "open" and gate["generation"] == generation)
                    or (gate["status"] == "draining" and gate["generation"] == generation + 1)
                ):
                    raise StaleOwnerLease("owner_context_lease_stale")
                row = conn.execute(
                    """UPDATE yuki_owner_context_leases
                    SET expires_at = clock_timestamp() + (%s * interval '1 second')
                    WHERE lease_id = %s::uuid AND owner_id = %s AND generation = %s
                      AND expires_at > clock_timestamp()
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (ttl, lease_id, owner_id, generation),
                ).fetchone()
                if row is None:
                    raise StaleOwnerLease("owner_context_lease_stale")
                return {**lease, "expires_at_epoch": float(row["expires_epoch"])}

    def release_context_use(self, lease: dict) -> bool:
        if not isinstance(lease, dict):
            raise TypeError("lease must be a context lease mapping")
        owner_id = self._validate_owner(lease.get("owner_id"))
        lease_id = lease.get("lease_id")
        if not isinstance(lease_id, str):
            raise ValueError("invalid context lease")
        with self._pool.connection() as conn:
            with conn.transaction():
                result = conn.execute(
                    """DELETE FROM yuki_owner_context_leases
                    WHERE lease_id = %s::uuid AND owner_id = %s""",
                    (lease_id, owner_id),
                )
                return result.rowcount == 1

    def begin_context_drain(self, owner_id: str) -> dict:
        """Stop new context use without closing ordinary owner operations."""
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                self._ensure_owner_row(conn, owner_id)
                gate = self._ensure_context_gate_row(conn, owner_id)
                if gate["status"] == "draining":
                    return {"owner_id": owner_id, "generation": gate["generation"], "status": "draining"}
                row = conn.execute(
                    """UPDATE yuki_owner_context_gate
                    SET status = 'draining', generation = generation + 1,
                        updated_at = clock_timestamp()
                    WHERE owner_id = %s
                    RETURNING generation, status""", (owner_id,)
                ).fetchone()
                return {"owner_id": owner_id, "generation": row["generation"], "status": row["status"]}

    def context_drain_count(self, drain: dict) -> int:
        if not isinstance(drain, dict) or drain.get("status") != "draining":
            raise ValueError("a context drain token is required")
        owner_id = self._validate_owner(drain.get("owner_id"))
        generation = drain.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context drain generation")
        with self._pool.connection() as conn:
            with conn.transaction():
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR SHARE""", (owner_id,)
                ).fetchone()
                if gate is None or gate["generation"] != generation or gate["status"] != "draining":
                    raise StaleOwnerLease("owner_context_drain_stale")
                row = conn.execute(
                    """SELECT COUNT(*) AS active_count FROM yuki_owner_context_leases
                    WHERE owner_id = %s AND generation < %s
                      AND expires_at > clock_timestamp()""",
                    (owner_id, generation),
                ).fetchone()
                return int(row["active_count"])

    def wait_for_context_drain(self, drain: dict, *, timeout_seconds: float = 30.0,
                               poll_interval_seconds: float = 0.1) -> None:
        timeout = self._duration(timeout_seconds, "timeout_seconds")
        if (isinstance(poll_interval_seconds, bool)
            or not isinstance(poll_interval_seconds, (int, float))
            or not math.isfinite(poll_interval_seconds)
            or not 0.01 <= poll_interval_seconds <= 30):
            raise ValueError("poll_interval_seconds must be between 0.01 and 30 seconds")
        interval = float(poll_interval_seconds)
        if interval > timeout:
            raise ValueError("poll interval cannot exceed timeout")
        deadline = time.monotonic() + timeout
        while True:
            if self.context_drain_count(drain) == 0:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OwnerDrainTimeout("owner_context_drain_timeout")
            time.sleep(min(interval, remaining))

    def reopen_context_gate(self, drain: dict) -> None:
        """Reopen only the matching drained generation.

        The caller must persist the desired consent state before invoking this.
        A crash or persistence failure therefore leaves context admission closed.
        """
        if not isinstance(drain, dict) or drain.get("status") != "draining":
            raise ValueError("a context drain token is required")
        owner_id = self._validate_owner(drain.get("owner_id"))
        generation = drain.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context drain generation")
        with self._pool.connection() as conn:
            with conn.transaction():
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR UPDATE""", (owner_id,)
                ).fetchone()
                if gate is None or gate["generation"] != generation or gate["status"] != "draining":
                    raise StaleOwnerLease("owner_context_drain_stale")
                active = conn.execute(
                    """SELECT COUNT(*) AS active_count FROM yuki_owner_context_leases
                    WHERE owner_id = %s AND generation < %s
                      AND expires_at > clock_timestamp()""", (owner_id, generation)
                ).fetchone()["active_count"]
                if active:
                    raise OwnerOperationError("owner_context_operations_still_active")
                conn.execute(
                    """UPDATE yuki_owner_context_gate SET status = 'open',
                    updated_at = clock_timestamp() WHERE owner_id = %s""", (owner_id,)
                )


    def memory_context_enabled(self, owner_id: str) -> bool:
        """Read durable owner consent; absent rows are disabled by default."""
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    "SELECT context_enabled FROM yuki_owner_memory_consent WHERE owner_id = %s",
                    (owner_id,),
                ).fetchone()
                return False if row is None else row["context_enabled"]

    def set_memory_context_enabled(self, owner_id: str, enabled: bool) -> None:
        """Administrative/store write; service transitions should use atomic commit."""
        owner_id = self._validate_owner(owner_id)
        if type(enabled) is not bool:
            raise ValueError("memory_context_consent_must_be_boolean")
        with self._pool.connection() as conn:
            with conn.transaction():
                self._ensure_owner_row(conn, owner_id)
                conn.execute(
                    """INSERT INTO yuki_owner_memory_consent
                    (owner_id, context_enabled, revision)
                    VALUES (%s, %s, 1)
                    ON CONFLICT(owner_id) DO UPDATE SET
                      context_enabled = EXCLUDED.context_enabled,
                      revision = yuki_owner_memory_consent.revision + 1,
                      updated_at = clock_timestamp()""",
                    (owner_id, enabled),
                )

    def commit_memory_context_transition(self, drain: dict, enabled: bool) -> None:
        """Persist consent and reopen the matching drained gate atomically."""
        if type(enabled) is not bool:
            raise ValueError("memory_context_consent_must_be_boolean")
        if not isinstance(drain, dict) or drain.get("status") != "draining":
            raise ValueError("a context drain token is required")
        owner_id = self._validate_owner(drain.get("owner_id"))
        generation = drain.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context drain generation")
        with self._pool.connection() as conn:
            with conn.transaction():
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR UPDATE""", (owner_id,)
                ).fetchone()
                if gate is None or gate["generation"] != generation or gate["status"] != "draining":
                    raise StaleOwnerLease("owner_context_drain_stale")
                active = conn.execute(
                    """SELECT COUNT(*) AS active_count FROM yuki_owner_context_leases
                    WHERE owner_id = %s AND generation < %s
                      AND expires_at > clock_timestamp()""", (owner_id, generation)
                ).fetchone()["active_count"]
                if active:
                    raise OwnerOperationError("owner_context_operations_still_active")
                conn.execute(
                    """INSERT INTO yuki_owner_memory_consent
                    (owner_id, context_enabled, revision)
                    VALUES (%s, %s, 1)
                    ON CONFLICT(owner_id) DO UPDATE SET
                      context_enabled = EXCLUDED.context_enabled,
                      revision = yuki_owner_memory_consent.revision + 1,
                      updated_at = clock_timestamp()""",
                    (owner_id, enabled),
                )
                conn.execute(
                    """UPDATE yuki_owner_context_gate SET status = 'open',
                    updated_at = clock_timestamp() WHERE owner_id = %s""", (owner_id,)
                )

    def close(self) -> None:
        self._pool.close()
)
                    )"""
                )

    @staticmethod
    def _validate_owner(owner_id: str) -> str:
        if (
            not isinstance(owner_id, str) or not owner_id or owner_id != owner_id.strip()
            or len(owner_id) > 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in owner_id)
        ):
            raise ValueError("owner_id must be bounded, trimmed text without control characters")
        return owner_id

    @staticmethod
    def _validate_purpose(purpose: str) -> str:
        if (
            not isinstance(purpose, str) or not purpose or purpose != purpose.strip()
            or len(purpose) > 128 or any(ord(ch) < 32 or ord(ch) == 127 for ch in purpose)
        ):
            raise ValueError("purpose must be bounded, trimmed text without control characters")
        return purpose

    @staticmethod
    def _duration(value: float, label: str) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(label + " must be numeric")
        result = float(value)
        if not math.isfinite(result) or not 1 <= result <= 3600:
            raise ValueError(label + " must be between 1 and 3600 seconds")
        return result

    def _ensure_owner_row(self, conn: Any, owner_id: str) -> Any:
        conn.execute(
            """INSERT INTO yuki_owner_operation_state(owner_id, generation, status)
            VALUES (%s, 0, 'open') ON CONFLICT(owner_id) DO NOTHING""",
            (owner_id,),
        )
        return conn.execute(
            "SELECT owner_id, generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR UPDATE",
            (owner_id,),
        ).fetchone()

    def acquire(self, owner_id: str, purpose: str, *, ttl_seconds: float = 60.0) -> OwnerOperationLease:
        owner_id = self._validate_owner(owner_id)
        purpose = self._validate_purpose(purpose)
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        lease_id = str(uuid4())
        with self._pool.connection() as conn:
            with conn.transaction():
                state = self._ensure_owner_row(conn, owner_id)
                if state["status"] != "open":
                    raise OwnerAdmissionClosed("owner_admission_closed")
                row = conn.execute(
                    """INSERT INTO yuki_owner_operation_leases
                    (lease_id, owner_id, generation, purpose, expires_at)
                    VALUES (%s::uuid, %s, %s, %s, clock_timestamp() + (%s * interval '1 second'))
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (lease_id, owner_id, state["generation"], purpose, ttl),
                ).fetchone()
                return OwnerOperationLease(
                    owner_id, lease_id, state["generation"], purpose, float(row["expires_epoch"])
                )

    @contextmanager
    def protect(self, lease: OwnerOperationLease):
        """Hold a PostgreSQL owner-row shared lock across a protected side effect.

        A concurrent begin_fence() must update that same owner row and therefore
        cannot close admission until this context exits. Callers must perform
        their resource mutation inside this context, not validate and mutate
        later. Keep the context short; do not make model/network calls inside it.
        """
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        owner_id = self._validate_owner(lease.owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    """SELECT s.generation, s.status, l.lease_id
                    FROM yuki_owner_operation_state AS s
                    JOIN yuki_owner_operation_leases AS l ON l.owner_id = s.owner_id
                    WHERE s.owner_id = %s AND l.lease_id = %s::uuid
                      AND l.generation = %s AND l.expires_at > clock_timestamp()
                    FOR SHARE OF s, l""",
                    (owner_id, lease.lease_id, lease.generation),
                ).fetchone()
                if (
                    row is None or row["status"] != "open"
                    or row["generation"] != lease.generation
                ):
                    raise StaleOwnerLease("owner_lease_stale")
                # The row lock is retained until the caller's side effect ends
                # and this transaction commits or rolls back.
                yield

    def validate(self, lease: OwnerOperationLease) -> None:
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        owner_id = self._validate_owner(lease.owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR SHARE",
                    (owner_id,),
                ).fetchone()
                row = conn.execute(
                    """SELECT lease_id FROM yuki_owner_operation_leases
                    WHERE lease_id = %s::uuid AND owner_id = %s AND generation = %s
                    AND expires_at > clock_timestamp()""",
                    (lease.lease_id, owner_id, lease.generation),
                ).fetchone()
                if (
                    state is None or state["status"] != "open"
                    or state["generation"] != lease.generation or row is None
                ):
                    raise StaleOwnerLease("owner_lease_stale")

    def renew(self, lease: OwnerOperationLease, *, ttl_seconds: float = 60.0) -> OwnerOperationLease:
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR UPDATE",
                    (lease.owner_id,),
                ).fetchone()
                if state is None or state["status"] != "open" or state["generation"] != lease.generation:
                    raise StaleOwnerLease("owner_lease_stale")
                row = conn.execute(
                    """UPDATE yuki_owner_operation_leases
                    SET expires_at = clock_timestamp() + (%s * interval '1 second')
                    WHERE lease_id = %s::uuid AND owner_id = %s AND generation = %s
                    AND expires_at > clock_timestamp()
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (ttl, lease.lease_id, lease.owner_id, lease.generation),
                ).fetchone()
                if row is None:
                    raise StaleOwnerLease("owner_lease_stale")
                return OwnerOperationLease(
                    lease.owner_id, lease.lease_id, lease.generation, lease.purpose,
                    float(row["expires_epoch"]),
                )

    def release(self, lease: OwnerOperationLease) -> bool:
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        with self._pool.connection() as conn:
            with conn.transaction():
                result = conn.execute(
                    "DELETE FROM yuki_owner_operation_leases WHERE lease_id = %s::uuid AND owner_id = %s",
                    (lease.lease_id, lease.owner_id),
                )
                return result.rowcount == 1

    def begin_fence(self, owner_id: str) -> OwnerFence:
        """Close admission and advance generation atomically; safe to retry."""
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                state = self._ensure_owner_row(conn, owner_id)
                if state["status"] == "erased":
                    return OwnerFence(owner_id, state["generation"], "erased")
                if state["status"] == "fencing":
                    return OwnerFence(owner_id, state["generation"], "fencing")
                row = conn.execute(
                    """UPDATE yuki_owner_operation_state
                    SET status = 'fencing', generation = generation + 1,
                        updated_at = clock_timestamp()
                    WHERE owner_id = %s
                    RETURNING generation, status""",
                    (owner_id,),
                ).fetchone()
                return OwnerFence(owner_id, row["generation"], row["status"])

    def active_lease_count(self, fence: OwnerFence) -> int:
        if not isinstance(fence, OwnerFence) or fence.status not in {"fencing", "erased"}:
            raise ValueError("a fencing state is required")
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR SHARE",
                    (fence.owner_id,),
                ).fetchone()
                if state is None or state["generation"] != fence.generation or state["status"] != fence.status:
                    raise StaleOwnerLease("owner_fence_stale")
                row = conn.execute(
                    """SELECT
                        (SELECT COUNT(*) FROM yuki_owner_operation_leases
                         WHERE owner_id = %s AND generation < %s
                           AND expires_at > clock_timestamp()) +
                        (SELECT COUNT(*) FROM yuki_owner_context_leases
                         WHERE owner_id = %s AND expires_at > clock_timestamp())
                        AS active_count""",
                    (fence.owner_id, fence.generation, fence.owner_id),
                ).fetchone()
                return int(row["active_count"])

    def wait_for_drain(self, fence: OwnerFence, *, timeout_seconds: float = 30.0,
                       poll_interval_seconds: float = 0.1) -> None:
        timeout = self._duration(timeout_seconds, "timeout_seconds")
        if (
            isinstance(poll_interval_seconds, bool)
            or not isinstance(poll_interval_seconds, (int, float))
            or not math.isfinite(poll_interval_seconds)
            or not 0.01 <= poll_interval_seconds <= 30
        ):
            raise ValueError("poll_interval_seconds must be between 0.01 and 30 seconds")
        interval = float(poll_interval_seconds)
        if interval > timeout:
            raise ValueError("poll interval cannot exceed timeout")
        deadline = time.monotonic() + timeout
        while True:
            if self.active_lease_count(fence) == 0:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OwnerDrainTimeout("owner_operation_drain_timeout")
            time.sleep(min(interval, remaining))

    def mark_erased(self, fence: OwnerFence) -> OwnerFence:
        """Persist an erased tombstone only after all old-generation leases drain."""
        if not isinstance(fence, OwnerFence) or fence.status != "fencing":
            raise ValueError("an active fence is required")
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR UPDATE",
                    (fence.owner_id,),
                ).fetchone()
                if state is None or state["generation"] != fence.generation or state["status"] != "fencing":
                    raise StaleOwnerLease("owner_fence_stale")
                active = conn.execute(
                    """SELECT
                        (SELECT COUNT(*) FROM yuki_owner_operation_leases
                         WHERE owner_id = %s AND generation < %s
                           AND expires_at > clock_timestamp()) +
                        (SELECT COUNT(*) FROM yuki_owner_context_leases
                         WHERE owner_id = %s AND expires_at > clock_timestamp())
                        AS active_count""",
                    (fence.owner_id, fence.generation, fence.owner_id),
                ).fetchone()["active_count"]
                if active:
                    raise OwnerOperationError("owner_operations_still_active")
                conn.execute(
                    """UPDATE yuki_owner_operation_state SET status = 'erased',
                    updated_at = clock_timestamp() WHERE owner_id = %s""",
                    (fence.owner_id,),
                )
                return OwnerFence(fence.owner_id, fence.generation, "erased")

    @contextmanager
    def context_transition_lock(self, owner_id: str):
        """Serialize consent transitions across API workers for one owner.

        A session-level advisory lock is intentionally independent of the
        context-gate row lock, so admitted requests can renew while a drain
        waits. The lock is held on one pooled connection for the full workflow.
        """
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            acquired = False
            try:
                conn.execute(
                    "SELECT pg_advisory_lock(hashtextextended(%s, %s))",
                    (owner_id, 7319421),
                )
                conn.commit()
                acquired = True
                yield
            finally:
                if acquired:
                    try:
                        unlocked = conn.execute(
                            "SELECT pg_advisory_unlock(hashtextextended(%s, %s)) AS unlocked",
                            (owner_id, 7319421),
                        ).fetchone()
                        conn.commit()
                        if not unlocked or unlocked.get("unlocked") is not True:
                            raise OwnerOperationError("owner_context_transition_lock_not_released")
                    except Exception:
                        # Never return a possibly lock-owning session to the pool.
                        try:
                            conn.close()
                        finally:
                            raise
                else:
                    # Acquisition/commit may have failed after PostgreSQL granted
                    # the session lock; discard the session to release any lock.
                    try:
                        conn.close()
                    except Exception:
                        pass

    def _ensure_context_gate_row(self, conn: Any, owner_id: str) -> Any:
        self._ensure_owner_row(conn, owner_id)
        conn.execute(
            """INSERT INTO yuki_owner_context_gate(owner_id, generation, status)
            VALUES (%s, 0, 'open') ON CONFLICT(owner_id) DO NOTHING""",
            (owner_id,),
        )
        return conn.execute(
            """SELECT owner_id, generation, status FROM yuki_owner_context_gate
            WHERE owner_id = %s FOR UPDATE""",
            (owner_id,),
        ).fetchone()

    def acquire_context_use(self, owner_id: str, *, ttl_seconds: float = 60.0):
        """Admit one model-context use while the reversible gate is open.

        Consent must still be checked by the caller inside the returned scope.
        Withdrawal first drains this gate, persists consent=false, then reopens.
        """
        owner_id = self._validate_owner(owner_id)
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        lease_id = str(uuid4())
        with self._pool.connection() as conn:
            with conn.transaction():
                owner = self._ensure_owner_row(conn, owner_id)
                if owner["status"] != "open":
                    raise OwnerAdmissionClosed("owner_admission_closed")
                gate = self._ensure_context_gate_row(conn, owner_id)
                if gate["status"] != "open":
                    raise OwnerAdmissionClosed("owner_context_admission_closed")
                row = conn.execute(
                    """INSERT INTO yuki_owner_context_leases
                    (lease_id, owner_id, generation, expires_at)
                    VALUES (%s::uuid, %s, %s,
                        clock_timestamp() + (%s * interval '1 second'))
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (lease_id, owner_id, gate["generation"], ttl),
                ).fetchone()
                return {
                    "owner_id": owner_id, "lease_id": lease_id,
                    "generation": gate["generation"],
                    "expires_at_epoch": float(row["expires_epoch"]),
                }

    def renew_context_use(self, lease: dict, *, ttl_seconds: float = 60.0) -> dict:
        """Renew an active context lease only while its gate generation is open."""
        if not isinstance(lease, dict):
            raise TypeError("lease must be a context lease mapping")
        owner_id = self._validate_owner(lease.get("owner_id"))
        lease_id = lease.get("lease_id")
        generation = lease.get("generation")
        if not isinstance(lease_id, str) or not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context lease")
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        with self._pool.connection() as conn:
            with conn.transaction():
                owner = conn.execute(
                    """SELECT status FROM yuki_owner_operation_state
                    WHERE owner_id = %s FOR SHARE""", (owner_id,)
                ).fetchone()
                if owner is None or owner["status"] != "open":
                    raise StaleOwnerLease("owner_context_lease_stale")
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR UPDATE""", (owner_id,)
                ).fetchone()
                if gate is None or not (
                    (gate["status"] == "open" and gate["generation"] == generation)
                    or (gate["status"] == "draining" and gate["generation"] == generation + 1)
                ):
                    raise StaleOwnerLease("owner_context_lease_stale")
                row = conn.execute(
                    """UPDATE yuki_owner_context_leases
                    SET expires_at = clock_timestamp() + (%s * interval '1 second')
                    WHERE lease_id = %s::uuid AND owner_id = %s AND generation = %s
                      AND expires_at > clock_timestamp()
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (ttl, lease_id, owner_id, generation),
                ).fetchone()
                if row is None:
                    raise StaleOwnerLease("owner_context_lease_stale")
                return {**lease, "expires_at_epoch": float(row["expires_epoch"])}

    def release_context_use(self, lease: dict) -> bool:
        if not isinstance(lease, dict):
            raise TypeError("lease must be a context lease mapping")
        owner_id = self._validate_owner(lease.get("owner_id"))
        lease_id = lease.get("lease_id")
        if not isinstance(lease_id, str):
            raise ValueError("invalid context lease")
        with self._pool.connection() as conn:
            with conn.transaction():
                result = conn.execute(
                    """DELETE FROM yuki_owner_context_leases
                    WHERE lease_id = %s::uuid AND owner_id = %s""",
                    (lease_id, owner_id),
                )
                return result.rowcount == 1

    def begin_context_drain(self, owner_id: str) -> dict:
        """Stop new context use without closing ordinary owner operations."""
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                self._ensure_owner_row(conn, owner_id)
                gate = self._ensure_context_gate_row(conn, owner_id)
                if gate["status"] == "draining":
                    return {"owner_id": owner_id, "generation": gate["generation"], "status": "draining"}
                row = conn.execute(
                    """UPDATE yuki_owner_context_gate
                    SET status = 'draining', generation = generation + 1,
                        updated_at = clock_timestamp()
                    WHERE owner_id = %s
                    RETURNING generation, status""", (owner_id,)
                ).fetchone()
                return {"owner_id": owner_id, "generation": row["generation"], "status": row["status"]}

    def context_drain_count(self, drain: dict) -> int:
        if not isinstance(drain, dict) or drain.get("status") != "draining":
            raise ValueError("a context drain token is required")
        owner_id = self._validate_owner(drain.get("owner_id"))
        generation = drain.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context drain generation")
        with self._pool.connection() as conn:
            with conn.transaction():
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR SHARE""", (owner_id,)
                ).fetchone()
                if gate is None or gate["generation"] != generation or gate["status"] != "draining":
                    raise StaleOwnerLease("owner_context_drain_stale")
                row = conn.execute(
                    """SELECT COUNT(*) AS active_count FROM yuki_owner_context_leases
                    WHERE owner_id = %s AND generation < %s
                      AND expires_at > clock_timestamp()""",
                    (owner_id, generation),
                ).fetchone()
                return int(row["active_count"])

    def wait_for_context_drain(self, drain: dict, *, timeout_seconds: float = 30.0,
                               poll_interval_seconds: float = 0.1) -> None:
        timeout = self._duration(timeout_seconds, "timeout_seconds")
        if (isinstance(poll_interval_seconds, bool)
            or not isinstance(poll_interval_seconds, (int, float))
            or not math.isfinite(poll_interval_seconds)
            or not 0.01 <= poll_interval_seconds <= 30):
            raise ValueError("poll_interval_seconds must be between 0.01 and 30 seconds")
        interval = float(poll_interval_seconds)
        if interval > timeout:
            raise ValueError("poll interval cannot exceed timeout")
        deadline = time.monotonic() + timeout
        while True:
            if self.context_drain_count(drain) == 0:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OwnerDrainTimeout("owner_context_drain_timeout")
            time.sleep(min(interval, remaining))

    def reopen_context_gate(self, drain: dict) -> None:
        """Reopen only the matching drained generation.

        The caller must persist the desired consent state before invoking this.
        A crash or persistence failure therefore leaves context admission closed.
        """
        if not isinstance(drain, dict) or drain.get("status") != "draining":
            raise ValueError("a context drain token is required")
        owner_id = self._validate_owner(drain.get("owner_id"))
        generation = drain.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context drain generation")
        with self._pool.connection() as conn:
            with conn.transaction():
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR UPDATE""", (owner_id,)
                ).fetchone()
                if gate is None or gate["generation"] != generation or gate["status"] != "draining":
                    raise StaleOwnerLease("owner_context_drain_stale")
                active = conn.execute(
                    """SELECT COUNT(*) AS active_count FROM yuki_owner_context_leases
                    WHERE owner_id = %s AND generation < %s
                      AND expires_at > clock_timestamp()""", (owner_id, generation)
                ).fetchone()["active_count"]
                if active:
                    raise OwnerOperationError("owner_context_operations_still_active")
                conn.execute(
                    """UPDATE yuki_owner_context_gate SET status = 'open',
                    updated_at = clock_timestamp() WHERE owner_id = %s""", (owner_id,)
                )


    def memory_context_enabled(self, owner_id: str) -> bool:
        """Read durable owner consent; absent rows are disabled by default."""
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    "SELECT context_enabled FROM yuki_owner_memory_consent WHERE owner_id = %s",
                    (owner_id,),
                ).fetchone()
                return False if row is None else row["context_enabled"]

    def set_memory_context_enabled(self, owner_id: str, enabled: bool) -> None:
        """Administrative/store write; service transitions should use atomic commit."""
        owner_id = self._validate_owner(owner_id)
        if type(enabled) is not bool:
            raise ValueError("memory_context_consent_must_be_boolean")
        with self._pool.connection() as conn:
            with conn.transaction():
                self._ensure_owner_row(conn, owner_id)
                conn.execute(
                    """INSERT INTO yuki_owner_memory_consent
                    (owner_id, context_enabled, revision)
                    VALUES (%s, %s, 1)
                    ON CONFLICT(owner_id) DO UPDATE SET
                      context_enabled = EXCLUDED.context_enabled,
                      revision = yuki_owner_memory_consent.revision + 1,
                      updated_at = clock_timestamp()""",
                    (owner_id, enabled),
                )

    def commit_memory_context_transition(self, drain: dict, enabled: bool) -> None:
        """Persist consent and reopen the matching drained gate atomically."""
        if type(enabled) is not bool:
            raise ValueError("memory_context_consent_must_be_boolean")
        if not isinstance(drain, dict) or drain.get("status") != "draining":
            raise ValueError("a context drain token is required")
        owner_id = self._validate_owner(drain.get("owner_id"))
        generation = drain.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context drain generation")
        with self._pool.connection() as conn:
            with conn.transaction():
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR UPDATE""", (owner_id,)
                ).fetchone()
                if gate is None or gate["generation"] != generation or gate["status"] != "draining":
                    raise StaleOwnerLease("owner_context_drain_stale")
                active = conn.execute(
                    """SELECT COUNT(*) AS active_count FROM yuki_owner_context_leases
                    WHERE owner_id = %s AND generation < %s
                      AND expires_at > clock_timestamp()""", (owner_id, generation)
                ).fetchone()["active_count"]
                if active:
                    raise OwnerOperationError("owner_context_operations_still_active")
                conn.execute(
                    """INSERT INTO yuki_owner_memory_consent
                    (owner_id, context_enabled, revision)
                    VALUES (%s, %s, 1)
                    ON CONFLICT(owner_id) DO UPDATE SET
                      context_enabled = EXCLUDED.context_enabled,
                      revision = yuki_owner_memory_consent.revision + 1,
                      updated_at = clock_timestamp()""",
                    (owner_id, enabled),
                )
                conn.execute(
                    """UPDATE yuki_owner_context_gate SET status = 'open',
                    updated_at = clock_timestamp() WHERE owner_id = %s""", (owner_id,)
                )

    def close(self) -> None:
        self._pool.close()
)
                        )"""
                    )
                    conn.execute(
                        "UPDATE yuki_owner_coordinator_schema SET version = %s WHERE singleton = TRUE",
                        (self.SCHEMA_VERSION,),
                    )
                elif row["version"] != self.SCHEMA_VERSION:
                    raise OwnerOperationError("owner_coordinator_schema_version_mismatch")

                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_operation_state (
                        owner_id TEXT PRIMARY KEY,
                        generation BIGINT NOT NULL CHECK (generation >= 0),
                        status TEXT NOT NULL CHECK (status IN ('open', 'fencing', 'erased')),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                    )"""
                )
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_operation_leases (
                        lease_id UUID PRIMARY KEY,
                        owner_id TEXT NOT NULL REFERENCES yuki_owner_operation_state(owner_id),
                        generation BIGINT NOT NULL CHECK (generation >= 0),
                        purpose TEXT NOT NULL,
                        expires_at TIMESTAMPTZ NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                    )"""
                )
                conn.execute(
                    """CREATE INDEX IF NOT EXISTS yuki_owner_operation_leases_active
                    ON yuki_owner_operation_leases(owner_id, generation, expires_at)"""
                )

                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_context_gate (
                        owner_id TEXT PRIMARY KEY REFERENCES yuki_owner_operation_state(owner_id),
                        generation BIGINT NOT NULL DEFAULT 0 CHECK (generation >= 0),
                        status TEXT NOT NULL CHECK (status IN ('open', 'draining')),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                    )"""
                )
                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_context_leases (
                        lease_id UUID PRIMARY KEY,
                        owner_id TEXT NOT NULL REFERENCES yuki_owner_context_gate(owner_id),
                        generation BIGINT NOT NULL CHECK (generation >= 0),
                        expires_at TIMESTAMPTZ NOT NULL,
                        created_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                    )"""
                )
                conn.execute(
                    """CREATE INDEX IF NOT EXISTS yuki_owner_context_leases_active
                    ON yuki_owner_context_leases(owner_id, generation, expires_at)"""
                )

                conn.execute(
                    """CREATE TABLE IF NOT EXISTS yuki_owner_memory_consent (
                        owner_id TEXT PRIMARY KEY REFERENCES yuki_owner_operation_state(owner_id),
                        context_enabled BOOLEAN NOT NULL,
                        revision BIGINT NOT NULL DEFAULT 1 CHECK (revision > 0),
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp()
                    )"""
                )

    @staticmethod
    def _validate_owner(owner_id: str) -> str:
        if (
            not isinstance(owner_id, str) or not owner_id or owner_id != owner_id.strip()
            or len(owner_id) > 256 or any(ord(ch) < 32 or ord(ch) == 127 for ch in owner_id)
        ):
            raise ValueError("owner_id must be bounded, trimmed text without control characters")
        return owner_id

    @staticmethod
    def _validate_purpose(purpose: str) -> str:
        if (
            not isinstance(purpose, str) or not purpose or purpose != purpose.strip()
            or len(purpose) > 128 or any(ord(ch) < 32 or ord(ch) == 127 for ch in purpose)
        ):
            raise ValueError("purpose must be bounded, trimmed text without control characters")
        return purpose

    @staticmethod
    def _duration(value: float, label: str) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(label + " must be numeric")
        result = float(value)
        if not math.isfinite(result) or not 1 <= result <= 3600:
            raise ValueError(label + " must be between 1 and 3600 seconds")
        return result

    def _ensure_owner_row(self, conn: Any, owner_id: str) -> Any:
        conn.execute(
            """INSERT INTO yuki_owner_operation_state(owner_id, generation, status)
            VALUES (%s, 0, 'open') ON CONFLICT(owner_id) DO NOTHING""",
            (owner_id,),
        )
        return conn.execute(
            "SELECT owner_id, generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR UPDATE",
            (owner_id,),
        ).fetchone()

    def acquire(self, owner_id: str, purpose: str, *, ttl_seconds: float = 60.0) -> OwnerOperationLease:
        owner_id = self._validate_owner(owner_id)
        purpose = self._validate_purpose(purpose)
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        lease_id = str(uuid4())
        with self._pool.connection() as conn:
            with conn.transaction():
                state = self._ensure_owner_row(conn, owner_id)
                if state["status"] != "open":
                    raise OwnerAdmissionClosed("owner_admission_closed")
                row = conn.execute(
                    """INSERT INTO yuki_owner_operation_leases
                    (lease_id, owner_id, generation, purpose, expires_at)
                    VALUES (%s::uuid, %s, %s, %s, clock_timestamp() + (%s * interval '1 second'))
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (lease_id, owner_id, state["generation"], purpose, ttl),
                ).fetchone()
                return OwnerOperationLease(
                    owner_id, lease_id, state["generation"], purpose, float(row["expires_epoch"])
                )

    @contextmanager
    def protect(self, lease: OwnerOperationLease):
        """Hold a PostgreSQL owner-row shared lock across a protected side effect.

        A concurrent begin_fence() must update that same owner row and therefore
        cannot close admission until this context exits. Callers must perform
        their resource mutation inside this context, not validate and mutate
        later. Keep the context short; do not make model/network calls inside it.
        """
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        owner_id = self._validate_owner(lease.owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    """SELECT s.generation, s.status, l.lease_id
                    FROM yuki_owner_operation_state AS s
                    JOIN yuki_owner_operation_leases AS l ON l.owner_id = s.owner_id
                    WHERE s.owner_id = %s AND l.lease_id = %s::uuid
                      AND l.generation = %s AND l.expires_at > clock_timestamp()
                    FOR SHARE OF s, l""",
                    (owner_id, lease.lease_id, lease.generation),
                ).fetchone()
                if (
                    row is None or row["status"] != "open"
                    or row["generation"] != lease.generation
                ):
                    raise StaleOwnerLease("owner_lease_stale")
                # The row lock is retained until the caller's side effect ends
                # and this transaction commits or rolls back.
                yield

    def validate(self, lease: OwnerOperationLease) -> None:
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        owner_id = self._validate_owner(lease.owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR SHARE",
                    (owner_id,),
                ).fetchone()
                row = conn.execute(
                    """SELECT lease_id FROM yuki_owner_operation_leases
                    WHERE lease_id = %s::uuid AND owner_id = %s AND generation = %s
                    AND expires_at > clock_timestamp()""",
                    (lease.lease_id, owner_id, lease.generation),
                ).fetchone()
                if (
                    state is None or state["status"] != "open"
                    or state["generation"] != lease.generation or row is None
                ):
                    raise StaleOwnerLease("owner_lease_stale")

    def renew(self, lease: OwnerOperationLease, *, ttl_seconds: float = 60.0) -> OwnerOperationLease:
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR UPDATE",
                    (lease.owner_id,),
                ).fetchone()
                if state is None or state["status"] != "open" or state["generation"] != lease.generation:
                    raise StaleOwnerLease("owner_lease_stale")
                row = conn.execute(
                    """UPDATE yuki_owner_operation_leases
                    SET expires_at = clock_timestamp() + (%s * interval '1 second')
                    WHERE lease_id = %s::uuid AND owner_id = %s AND generation = %s
                    AND expires_at > clock_timestamp()
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (ttl, lease.lease_id, lease.owner_id, lease.generation),
                ).fetchone()
                if row is None:
                    raise StaleOwnerLease("owner_lease_stale")
                return OwnerOperationLease(
                    lease.owner_id, lease.lease_id, lease.generation, lease.purpose,
                    float(row["expires_epoch"]),
                )

    def release(self, lease: OwnerOperationLease) -> bool:
        if not isinstance(lease, OwnerOperationLease):
            raise TypeError("lease must be an OwnerOperationLease")
        with self._pool.connection() as conn:
            with conn.transaction():
                result = conn.execute(
                    "DELETE FROM yuki_owner_operation_leases WHERE lease_id = %s::uuid AND owner_id = %s",
                    (lease.lease_id, lease.owner_id),
                )
                return result.rowcount == 1

    def begin_fence(self, owner_id: str) -> OwnerFence:
        """Close admission and advance generation atomically; safe to retry."""
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                state = self._ensure_owner_row(conn, owner_id)
                if state["status"] == "erased":
                    return OwnerFence(owner_id, state["generation"], "erased")
                if state["status"] == "fencing":
                    return OwnerFence(owner_id, state["generation"], "fencing")
                row = conn.execute(
                    """UPDATE yuki_owner_operation_state
                    SET status = 'fencing', generation = generation + 1,
                        updated_at = clock_timestamp()
                    WHERE owner_id = %s
                    RETURNING generation, status""",
                    (owner_id,),
                ).fetchone()
                return OwnerFence(owner_id, row["generation"], row["status"])

    def active_lease_count(self, fence: OwnerFence) -> int:
        if not isinstance(fence, OwnerFence) or fence.status not in {"fencing", "erased"}:
            raise ValueError("a fencing state is required")
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR SHARE",
                    (fence.owner_id,),
                ).fetchone()
                if state is None or state["generation"] != fence.generation or state["status"] != fence.status:
                    raise StaleOwnerLease("owner_fence_stale")
                row = conn.execute(
                    """SELECT
                        (SELECT COUNT(*) FROM yuki_owner_operation_leases
                         WHERE owner_id = %s AND generation < %s
                           AND expires_at > clock_timestamp()) +
                        (SELECT COUNT(*) FROM yuki_owner_context_leases
                         WHERE owner_id = %s AND expires_at > clock_timestamp())
                        AS active_count""",
                    (fence.owner_id, fence.generation, fence.owner_id),
                ).fetchone()
                return int(row["active_count"])

    def wait_for_drain(self, fence: OwnerFence, *, timeout_seconds: float = 30.0,
                       poll_interval_seconds: float = 0.1) -> None:
        timeout = self._duration(timeout_seconds, "timeout_seconds")
        if (
            isinstance(poll_interval_seconds, bool)
            or not isinstance(poll_interval_seconds, (int, float))
            or not math.isfinite(poll_interval_seconds)
            or not 0.01 <= poll_interval_seconds <= 30
        ):
            raise ValueError("poll_interval_seconds must be between 0.01 and 30 seconds")
        interval = float(poll_interval_seconds)
        if interval > timeout:
            raise ValueError("poll interval cannot exceed timeout")
        deadline = time.monotonic() + timeout
        while True:
            if self.active_lease_count(fence) == 0:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OwnerDrainTimeout("owner_operation_drain_timeout")
            time.sleep(min(interval, remaining))

    def mark_erased(self, fence: OwnerFence) -> OwnerFence:
        """Persist an erased tombstone only after all old-generation leases drain."""
        if not isinstance(fence, OwnerFence) or fence.status != "fencing":
            raise ValueError("an active fence is required")
        with self._pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    "SELECT generation, status FROM yuki_owner_operation_state WHERE owner_id = %s FOR UPDATE",
                    (fence.owner_id,),
                ).fetchone()
                if state is None or state["generation"] != fence.generation or state["status"] != "fencing":
                    raise StaleOwnerLease("owner_fence_stale")
                active = conn.execute(
                    """SELECT
                        (SELECT COUNT(*) FROM yuki_owner_operation_leases
                         WHERE owner_id = %s AND generation < %s
                           AND expires_at > clock_timestamp()) +
                        (SELECT COUNT(*) FROM yuki_owner_context_leases
                         WHERE owner_id = %s AND expires_at > clock_timestamp())
                        AS active_count""",
                    (fence.owner_id, fence.generation, fence.owner_id),
                ).fetchone()["active_count"]
                if active:
                    raise OwnerOperationError("owner_operations_still_active")
                conn.execute(
                    """UPDATE yuki_owner_operation_state SET status = 'erased',
                    updated_at = clock_timestamp() WHERE owner_id = %s""",
                    (fence.owner_id,),
                )
                return OwnerFence(fence.owner_id, fence.generation, "erased")

    @contextmanager
    def context_transition_lock(self, owner_id: str):
        """Serialize consent transitions across API workers for one owner.

        A session-level advisory lock is intentionally independent of the
        context-gate row lock, so admitted requests can renew while a drain
        waits. The lock is held on one pooled connection for the full workflow.
        """
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            acquired = False
            try:
                conn.execute(
                    "SELECT pg_advisory_lock(hashtextextended(%s, %s))",
                    (owner_id, 7319421),
                )
                conn.commit()
                acquired = True
                yield
            finally:
                if acquired:
                    try:
                        unlocked = conn.execute(
                            "SELECT pg_advisory_unlock(hashtextextended(%s, %s)) AS unlocked",
                            (owner_id, 7319421),
                        ).fetchone()
                        conn.commit()
                        if not unlocked or unlocked.get("unlocked") is not True:
                            raise OwnerOperationError("owner_context_transition_lock_not_released")
                    except Exception:
                        # Never return a possibly lock-owning session to the pool.
                        try:
                            conn.close()
                        finally:
                            raise
                else:
                    # Acquisition/commit may have failed after PostgreSQL granted
                    # the session lock; discard the session to release any lock.
                    try:
                        conn.close()
                    except Exception:
                        pass

    def _ensure_context_gate_row(self, conn: Any, owner_id: str) -> Any:
        self._ensure_owner_row(conn, owner_id)
        conn.execute(
            """INSERT INTO yuki_owner_context_gate(owner_id, generation, status)
            VALUES (%s, 0, 'open') ON CONFLICT(owner_id) DO NOTHING""",
            (owner_id,),
        )
        return conn.execute(
            """SELECT owner_id, generation, status FROM yuki_owner_context_gate
            WHERE owner_id = %s FOR UPDATE""",
            (owner_id,),
        ).fetchone()

    def acquire_context_use(self, owner_id: str, *, ttl_seconds: float = 60.0):
        """Admit one model-context use while the reversible gate is open.

        Consent must still be checked by the caller inside the returned scope.
        Withdrawal first drains this gate, persists consent=false, then reopens.
        """
        owner_id = self._validate_owner(owner_id)
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        lease_id = str(uuid4())
        with self._pool.connection() as conn:
            with conn.transaction():
                owner = self._ensure_owner_row(conn, owner_id)
                if owner["status"] != "open":
                    raise OwnerAdmissionClosed("owner_admission_closed")
                gate = self._ensure_context_gate_row(conn, owner_id)
                if gate["status"] != "open":
                    raise OwnerAdmissionClosed("owner_context_admission_closed")
                row = conn.execute(
                    """INSERT INTO yuki_owner_context_leases
                    (lease_id, owner_id, generation, expires_at)
                    VALUES (%s::uuid, %s, %s,
                        clock_timestamp() + (%s * interval '1 second'))
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (lease_id, owner_id, gate["generation"], ttl),
                ).fetchone()
                return {
                    "owner_id": owner_id, "lease_id": lease_id,
                    "generation": gate["generation"],
                    "expires_at_epoch": float(row["expires_epoch"]),
                }

    def renew_context_use(self, lease: dict, *, ttl_seconds: float = 60.0) -> dict:
        """Renew an active context lease only while its gate generation is open."""
        if not isinstance(lease, dict):
            raise TypeError("lease must be a context lease mapping")
        owner_id = self._validate_owner(lease.get("owner_id"))
        lease_id = lease.get("lease_id")
        generation = lease.get("generation")
        if not isinstance(lease_id, str) or not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context lease")
        ttl = self._duration(ttl_seconds, "ttl_seconds")
        with self._pool.connection() as conn:
            with conn.transaction():
                owner = conn.execute(
                    """SELECT status FROM yuki_owner_operation_state
                    WHERE owner_id = %s FOR SHARE""", (owner_id,)
                ).fetchone()
                if owner is None or owner["status"] != "open":
                    raise StaleOwnerLease("owner_context_lease_stale")
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR UPDATE""", (owner_id,)
                ).fetchone()
                if gate is None or not (
                    (gate["status"] == "open" and gate["generation"] == generation)
                    or (gate["status"] == "draining" and gate["generation"] == generation + 1)
                ):
                    raise StaleOwnerLease("owner_context_lease_stale")
                row = conn.execute(
                    """UPDATE yuki_owner_context_leases
                    SET expires_at = clock_timestamp() + (%s * interval '1 second')
                    WHERE lease_id = %s::uuid AND owner_id = %s AND generation = %s
                      AND expires_at > clock_timestamp()
                    RETURNING EXTRACT(EPOCH FROM expires_at) AS expires_epoch""",
                    (ttl, lease_id, owner_id, generation),
                ).fetchone()
                if row is None:
                    raise StaleOwnerLease("owner_context_lease_stale")
                return {**lease, "expires_at_epoch": float(row["expires_epoch"])}

    def release_context_use(self, lease: dict) -> bool:
        if not isinstance(lease, dict):
            raise TypeError("lease must be a context lease mapping")
        owner_id = self._validate_owner(lease.get("owner_id"))
        lease_id = lease.get("lease_id")
        if not isinstance(lease_id, str):
            raise ValueError("invalid context lease")
        with self._pool.connection() as conn:
            with conn.transaction():
                result = conn.execute(
                    """DELETE FROM yuki_owner_context_leases
                    WHERE lease_id = %s::uuid AND owner_id = %s""",
                    (lease_id, owner_id),
                )
                return result.rowcount == 1

    def begin_context_drain(self, owner_id: str) -> dict:
        """Stop new context use without closing ordinary owner operations."""
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                self._ensure_owner_row(conn, owner_id)
                gate = self._ensure_context_gate_row(conn, owner_id)
                if gate["status"] == "draining":
                    return {"owner_id": owner_id, "generation": gate["generation"], "status": "draining"}
                row = conn.execute(
                    """UPDATE yuki_owner_context_gate
                    SET status = 'draining', generation = generation + 1,
                        updated_at = clock_timestamp()
                    WHERE owner_id = %s
                    RETURNING generation, status""", (owner_id,)
                ).fetchone()
                return {"owner_id": owner_id, "generation": row["generation"], "status": row["status"]}

    def context_drain_count(self, drain: dict) -> int:
        if not isinstance(drain, dict) or drain.get("status") != "draining":
            raise ValueError("a context drain token is required")
        owner_id = self._validate_owner(drain.get("owner_id"))
        generation = drain.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context drain generation")
        with self._pool.connection() as conn:
            with conn.transaction():
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR SHARE""", (owner_id,)
                ).fetchone()
                if gate is None or gate["generation"] != generation or gate["status"] != "draining":
                    raise StaleOwnerLease("owner_context_drain_stale")
                row = conn.execute(
                    """SELECT COUNT(*) AS active_count FROM yuki_owner_context_leases
                    WHERE owner_id = %s AND generation < %s
                      AND expires_at > clock_timestamp()""",
                    (owner_id, generation),
                ).fetchone()
                return int(row["active_count"])

    def wait_for_context_drain(self, drain: dict, *, timeout_seconds: float = 30.0,
                               poll_interval_seconds: float = 0.1) -> None:
        timeout = self._duration(timeout_seconds, "timeout_seconds")
        if (isinstance(poll_interval_seconds, bool)
            or not isinstance(poll_interval_seconds, (int, float))
            or not math.isfinite(poll_interval_seconds)
            or not 0.01 <= poll_interval_seconds <= 30):
            raise ValueError("poll_interval_seconds must be between 0.01 and 30 seconds")
        interval = float(poll_interval_seconds)
        if interval > timeout:
            raise ValueError("poll interval cannot exceed timeout")
        deadline = time.monotonic() + timeout
        while True:
            if self.context_drain_count(drain) == 0:
                return
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OwnerDrainTimeout("owner_context_drain_timeout")
            time.sleep(min(interval, remaining))

    def reopen_context_gate(self, drain: dict) -> None:
        """Reopen only the matching drained generation.

        The caller must persist the desired consent state before invoking this.
        A crash or persistence failure therefore leaves context admission closed.
        """
        if not isinstance(drain, dict) or drain.get("status") != "draining":
            raise ValueError("a context drain token is required")
        owner_id = self._validate_owner(drain.get("owner_id"))
        generation = drain.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context drain generation")
        with self._pool.connection() as conn:
            with conn.transaction():
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR UPDATE""", (owner_id,)
                ).fetchone()
                if gate is None or gate["generation"] != generation or gate["status"] != "draining":
                    raise StaleOwnerLease("owner_context_drain_stale")
                active = conn.execute(
                    """SELECT COUNT(*) AS active_count FROM yuki_owner_context_leases
                    WHERE owner_id = %s AND generation < %s
                      AND expires_at > clock_timestamp()""", (owner_id, generation)
                ).fetchone()["active_count"]
                if active:
                    raise OwnerOperationError("owner_context_operations_still_active")
                conn.execute(
                    """UPDATE yuki_owner_context_gate SET status = 'open',
                    updated_at = clock_timestamp() WHERE owner_id = %s""", (owner_id,)
                )


    def memory_context_enabled(self, owner_id: str) -> bool:
        """Read durable owner consent; absent rows are disabled by default."""
        owner_id = self._validate_owner(owner_id)
        with self._pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    "SELECT context_enabled FROM yuki_owner_memory_consent WHERE owner_id = %s",
                    (owner_id,),
                ).fetchone()
                return False if row is None else row["context_enabled"]

    def set_memory_context_enabled(self, owner_id: str, enabled: bool) -> None:
        """Administrative/store write; service transitions should use atomic commit."""
        owner_id = self._validate_owner(owner_id)
        if type(enabled) is not bool:
            raise ValueError("memory_context_consent_must_be_boolean")
        with self._pool.connection() as conn:
            with conn.transaction():
                self._ensure_owner_row(conn, owner_id)
                conn.execute(
                    """INSERT INTO yuki_owner_memory_consent
                    (owner_id, context_enabled, revision)
                    VALUES (%s, %s, 1)
                    ON CONFLICT(owner_id) DO UPDATE SET
                      context_enabled = EXCLUDED.context_enabled,
                      revision = yuki_owner_memory_consent.revision + 1,
                      updated_at = clock_timestamp()""",
                    (owner_id, enabled),
                )

    def commit_memory_context_transition(self, drain: dict, enabled: bool) -> None:
        """Persist consent and reopen the matching drained gate atomically."""
        if type(enabled) is not bool:
            raise ValueError("memory_context_consent_must_be_boolean")
        if not isinstance(drain, dict) or drain.get("status") != "draining":
            raise ValueError("a context drain token is required")
        owner_id = self._validate_owner(drain.get("owner_id"))
        generation = drain.get("generation")
        if not isinstance(generation, int) or isinstance(generation, bool):
            raise ValueError("invalid context drain generation")
        with self._pool.connection() as conn:
            with conn.transaction():
                gate = conn.execute(
                    """SELECT generation, status FROM yuki_owner_context_gate
                    WHERE owner_id = %s FOR UPDATE""", (owner_id,)
                ).fetchone()
                if gate is None or gate["generation"] != generation or gate["status"] != "draining":
                    raise StaleOwnerLease("owner_context_drain_stale")
                active = conn.execute(
                    """SELECT COUNT(*) AS active_count FROM yuki_owner_context_leases
                    WHERE owner_id = %s AND generation < %s
                      AND expires_at > clock_timestamp()""", (owner_id, generation)
                ).fetchone()["active_count"]
                if active:
                    raise OwnerOperationError("owner_context_operations_still_active")
                conn.execute(
                    """INSERT INTO yuki_owner_memory_consent
                    (owner_id, context_enabled, revision)
                    VALUES (%s, %s, 1)
                    ON CONFLICT(owner_id) DO UPDATE SET
                      context_enabled = EXCLUDED.context_enabled,
                      revision = yuki_owner_memory_consent.revision + 1,
                      updated_at = clock_timestamp()""",
                    (owner_id, enabled),
                )
                conn.execute(
                    """UPDATE yuki_owner_context_gate SET status = 'open',
                    updated_at = clock_timestamp() WHERE owner_id = %s""", (owner_id,)
                )

    def close(self) -> None:
        self._pool.close()

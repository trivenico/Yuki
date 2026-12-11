"""Durable owner-scoped journal for sandbox lifecycle transitions.

The journal is a control-plane record, not a runtime observer or attestation.
Only trusted host-side code should advance states after independently verifying
the corresponding process/container facts.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from contextlib import closing
from typing import Any

from core.sandbox_lifecycle import (
    SandboxLifecycleIdentity,
    SandboxLifecycleRecord,
    SandboxSupervisorIdentity,
    transition_sandbox_lifecycle,
)
from core.sqlite_file_security import prepare_private_sqlite_path

_MAX_OWNER = 200
_MAX_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_ZERO_DIGEST = "0" * 64


class SandboxLifecycleConflict(RuntimeError):
    """Owner, idempotency, or optimistic-version conflict."""


class SandboxLifecycleNotFound(RuntimeError):
    """Attempt does not exist or is not owned by this caller."""


@dataclass(frozen=True, slots=True)
class StoredSandboxLifecycle:
    record: SandboxLifecycleRecord
    version: int
    event_count: int
    event_head_digest: str


@dataclass(frozen=True, slots=True)
class SandboxRecoveryCandidate:
    """Verified journal snapshot requiring independent host reconciliation."""

    stored: StoredSandboxLifecycle
    prior_host_boot: bool


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _identity_dict(identity: SandboxLifecycleIdentity) -> dict[str, Any]:
    return {
        "attempt_id": identity.attempt_id,
        "owner_id": identity.owner_id,
        "spec_id": identity.spec_id,
        "manifest_digest": identity.manifest_digest,
        "image_digest": identity.image_digest,
        "workspace_digest": identity.workspace_digest,
        "supervisor": {
            "supervisor_id": identity.supervisor.supervisor_id,
            "supervisor_version": identity.supervisor.supervisor_version,
            "host_boot_id": identity.supervisor.host_boot_id,
            "signing_key_id": identity.supervisor.signing_key_id,
        },
    }


def _identity_from(raw: str) -> SandboxLifecycleIdentity:
    value = json.loads(raw)
    if type(value) is not dict or set(value) != {
        "attempt_id", "owner_id", "spec_id", "manifest_digest",
        "image_digest", "workspace_digest", "supervisor",
    }:
        raise ValueError("stored_sandbox_identity_schema_invalid")
    supervisor = value["supervisor"]
    if type(supervisor) is not dict or set(supervisor) != {
        "supervisor_id", "supervisor_version", "host_boot_id", "signing_key_id",
    }:
        raise ValueError("stored_sandbox_supervisor_schema_invalid")
    return SandboxLifecycleIdentity(
        attempt_id=value["attempt_id"], owner_id=value["owner_id"],
        spec_id=value["spec_id"], manifest_digest=value["manifest_digest"],
        image_digest=value["image_digest"], workspace_digest=value["workspace_digest"],
        supervisor=SandboxSupervisorIdentity(**supervisor),
    )


def _record_dict(record: SandboxLifecycleRecord) -> dict[str, Any]:
    return {
        "identity": _identity_dict(record.identity),
        "state": record.state,
        "container_id": record.container_id,
        "process_pid": record.process_pid,
        "process_start_time_ticks": record.process_start_time_ticks,
        "failure_code": record.failure_code,
    }


def _record_from(raw: str) -> SandboxLifecycleRecord:
    value = json.loads(raw)
    if type(value) is not dict or set(value) != {
        "identity", "state", "container_id", "process_pid",
        "process_start_time_ticks", "failure_code",
    }:
        raise ValueError("stored_sandbox_lifecycle_schema_invalid")
    identity = _identity_from(_canonical(value["identity"]))
    return SandboxLifecycleRecord(
        identity=identity, state=value["state"],
        container_id=value["container_id"], process_pid=value["process_pid"],
        process_start_time_ticks=value["process_start_time_ticks"],
        failure_code=value["failure_code"],
    )


class SandboxLifecycleStore:
    """SQLite journal with owner-scoped lookup, CAS transitions and hash chaining."""

    def __init__(self, database_path: str | Path):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("sandbox_lifecycle_database_path_required")
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS sandbox_lifecycle_attempts (
                    attempt_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    identity_json TEXT NOT NULL,
                    record_json TEXT NOT NULL,
                    record_digest TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version >= 0),
                    event_count INTEGER NOT NULL CHECK(event_count >= 1),
                    event_head_digest TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_sandbox_lifecycle_owner_state
                ON sandbox_lifecycle_attempts(owner_id, updated_at)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS sandbox_lifecycle_events (
                    attempt_id TEXT NOT NULL REFERENCES sandbox_lifecycle_attempts(attempt_id) ON DELETE CASCADE,
                    sequence INTEGER NOT NULL CHECK(sequence >= 1),
                    owner_id TEXT NOT NULL,
                    previous_digest TEXT NOT NULL,
                    event_json TEXT NOT NULL,
                    event_digest TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY(attempt_id, sequence)
                )
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA foreign_keys=ON")
        # synchronous is connection-local in SQLite; configure every handle,
        # not only the one used during schema initialization.
        db.execute("PRAGMA synchronous=FULL")
        return db

    @staticmethod
    def _validate_owner(owner_id: str) -> None:
        if type(owner_id) is not str or not owner_id.strip() or len(owner_id) > _MAX_OWNER or "\x00" in owner_id:
            raise ValueError("sandbox_lifecycle_owner_invalid")

    def create(self, record: SandboxLifecycleRecord) -> StoredSandboxLifecycle:
        if not isinstance(record, SandboxLifecycleRecord) or record.state != "requested":
            raise ValueError("sandbox_lifecycle_initial_record_invalid")
        owner_id = record.identity.owner_id
        self._validate_owner(owner_id)
        identity_json = _canonical(_identity_dict(record.identity))
        record_json = _canonical(_record_dict(record))
        record_digest = _sha(record_json)
        now = datetime.now(timezone.utc).isoformat()
        event = {"version": 1, "type": "created", "attempt_id": record.identity.attempt_id,
                 "owner_id": owner_id, "record_digest": record_digest}
        event_json = _canonical(event)
        event_digest = _sha(_ZERO_DIGEST + event_json)
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                existing = db.execute(
                    "SELECT * FROM sandbox_lifecycle_attempts WHERE attempt_id=?",
                    (record.identity.attempt_id,),
                ).fetchone()
                if existing is not None:
                    if existing["owner_id"] != owner_id or existing["identity_json"] != identity_json:
                        raise SandboxLifecycleConflict("sandbox_lifecycle_attempt_id_conflict")
                    result = self._stored(existing)
                    db.execute("COMMIT")
                    return result
                db.execute("""
                    INSERT INTO sandbox_lifecycle_attempts
                    (attempt_id, owner_id, identity_json, record_json, record_digest,
                     version, event_count, event_head_digest, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 0, 1, ?, ?, ?)
                """, (record.identity.attempt_id, owner_id, identity_json, record_json,
                      record_digest, event_digest, now, now))
                db.execute("""
                    INSERT INTO sandbox_lifecycle_events
                    (attempt_id, sequence, owner_id, previous_digest, event_json, event_digest, created_at)
                    VALUES (?, 1, ?, ?, ?, ?, ?)
                """, (record.identity.attempt_id, owner_id, _ZERO_DIGEST, event_json, event_digest, now))
                row = db.execute("SELECT * FROM sandbox_lifecycle_attempts WHERE attempt_id=?",
                                 (record.identity.attempt_id,)).fetchone()
                db.execute("COMMIT")
                return self._stored(row)
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def get(self, *, attempt_id: str, owner_id: str) -> StoredSandboxLifecycle:
        self._validate_owner(owner_id)
        if type(attempt_id) is not str or not _MAX_ID.fullmatch(attempt_id):
            raise ValueError("sandbox_lifecycle_attempt_id_invalid")
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM sandbox_lifecycle_attempts WHERE attempt_id=? AND owner_id=?",
                (attempt_id, owner_id),
            ).fetchone()
        if row is None:
            raise SandboxLifecycleNotFound("sandbox_lifecycle_attempt_not_found")
        return self._stored(row)

    def get_verified(self, *, attempt_id: str, owner_id: str) -> StoredSandboxLifecycle:
        """Return one transactionally consistent snapshot with a verified journal."""
        self._validate_owner(owner_id)
        if type(attempt_id) is not str or not _MAX_ID.fullmatch(attempt_id):
            raise ValueError("sandbox_lifecycle_attempt_id_invalid")
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            try:
                row = db.execute(
                    "SELECT * FROM sandbox_lifecycle_attempts WHERE attempt_id=? AND owner_id=?",
                    (attempt_id, owner_id),
                ).fetchone()
                if row is None:
                    raise SandboxLifecycleNotFound("sandbox_lifecycle_attempt_not_found")
                stored = self._stored(row)
                events = db.execute("""
                    SELECT sequence, owner_id, previous_digest, event_json, event_digest
                    FROM sandbox_lifecycle_events
                    WHERE attempt_id=? AND owner_id=? ORDER BY sequence
                """, (attempt_id, owner_id)).fetchall()
                if len(events) != stored.event_count:
                    raise ValueError("sandbox_lifecycle_event_chain_invalid")
                previous = _ZERO_DIGEST
                final_event = None
                for sequence, event_row in enumerate(events, start=1):
                    if (
                        event_row["sequence"] != sequence
                        or event_row["owner_id"] != owner_id
                        or event_row["previous_digest"] != previous
                    ):
                        raise ValueError("sandbox_lifecycle_event_chain_invalid")
                    try:
                        event = json.loads(event_row["event_json"])
                    except (TypeError, ValueError, json.JSONDecodeError):
                        raise ValueError("sandbox_lifecycle_event_chain_invalid") from None
                    if (
                        type(event) is not dict
                        or event.get("attempt_id") != attempt_id
                        or event.get("owner_id") != owner_id
                    ):
                        raise ValueError("sandbox_lifecycle_event_chain_invalid")
                    digest = _sha(previous + event_row["event_json"])
                    if digest != event_row["event_digest"]:
                        raise ValueError("sandbox_lifecycle_event_chain_invalid")
                    previous = digest
                    final_event = event
                if (
                    previous != stored.event_head_digest
                    or len(events) != stored.version + 1
                    or type(final_event) is not dict
                    or final_event.get("record_digest") != row["record_digest"]
                ):
                    raise ValueError("sandbox_lifecycle_event_chain_invalid")
                db.execute("COMMIT")
                return stored
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def list_recovery_candidates(
        self, *, owner_id: str, supervisor_id: str,
        current_host_boot_id: str, limit: int = 100,
    ) -> tuple[SandboxRecoveryCandidate, ...]:
        """List verified, non-final attempts; never signals or mutates runtimes.

        A boot-ID mismatch means prior PID/start-time values are stale evidence.
        Callers must rediscover exact runtime identity before taking action and
        must never signal a PID from a prior host boot.
        """
        self._validate_owner(owner_id)
        if type(supervisor_id) is not str or not _MAX_ID.fullmatch(supervisor_id):
            raise ValueError("sandbox_lifecycle_supervisor_id_invalid")
        if type(current_host_boot_id) is not str or not re.fullmatch(
            r"[A-Fa-f0-9-]{16,64}", current_host_boot_id
        ):
            raise ValueError("sandbox_lifecycle_host_boot_id_invalid")
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("sandbox_lifecycle_recovery_limit_invalid")
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT attempt_id FROM sandbox_lifecycle_attempts
                WHERE owner_id=?
                  AND json_extract(identity_json, '$.supervisor.supervisor_id')=?
                  AND json_extract(record_json, '$.state') NOT IN ('cleanup_verified', 'cleanup_unknown')
                ORDER BY updated_at ASC, attempt_id ASC
                LIMIT ?
            """, (owner_id, supervisor_id, limit)).fetchall()
        candidates = []
        for row in rows:
            stored = self.get_verified(attempt_id=row["attempt_id"], owner_id=owner_id)
            # A record may have reached a terminal state between enumeration
            # and verified read; do not return it as a recovery candidate.
            if stored.record.state in {"cleanup_verified", "cleanup_unknown"}:
                continue
            candidates.append(SandboxRecoveryCandidate(
                stored=stored,
                prior_host_boot=stored.record.identity.supervisor.host_boot_id != current_host_boot_id,
            ))
        return tuple(candidates)

    def transition(
        self, *, attempt_id: str, owner_id: str, expected_version: int,
        next_state: str, container_id: str | None = None,
        process_pid: int | None = None, process_start_time_ticks: int | None = None,
        failure_code: str | None = None,
    ) -> StoredSandboxLifecycle:
        self._validate_owner(owner_id)
        if type(attempt_id) is not str or not _MAX_ID.fullmatch(attempt_id):
            raise ValueError("sandbox_lifecycle_attempt_id_invalid")
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("sandbox_lifecycle_expected_version_invalid")
        now = datetime.now(timezone.utc).isoformat()
        with closing(self._connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute(
                    "SELECT * FROM sandbox_lifecycle_attempts WHERE attempt_id=? AND owner_id=?",
                    (attempt_id, owner_id),
                ).fetchone()
                if row is None:
                    raise SandboxLifecycleNotFound("sandbox_lifecycle_attempt_not_found")
                if row["version"] != expected_version:
                    raise SandboxLifecycleConflict("sandbox_lifecycle_version_conflict")
                current = self._stored(row)
                updated = transition_sandbox_lifecycle(
                    current.record, next_state, container_id=container_id,
                    process_pid=process_pid, process_start_time_ticks=process_start_time_ticks,
                    failure_code=failure_code,
                )
                record_json = _canonical(_record_dict(updated))
                record_digest = _sha(record_json)
                event = {
                    "version": 1, "type": "transition", "attempt_id": attempt_id,
                    "owner_id": owner_id, "from_state": current.record.state,
                    "to_state": updated.state, "from_version": expected_version,
                    "to_version": expected_version + 1, "record_digest": record_digest,
                }
                event_json = _canonical(event)
                event_digest = _sha(current.event_head_digest + event_json)
                cursor = db.execute("""
                    UPDATE sandbox_lifecycle_attempts
                    SET record_json=?, record_digest=?, version=?, event_count=?,
                        event_head_digest=?, updated_at=?
                    WHERE attempt_id=? AND owner_id=? AND version=?
                """, (record_json, record_digest, expected_version + 1,
                      current.event_count + 1, event_digest, now,
                      attempt_id, owner_id, expected_version))
                if cursor.rowcount != 1:
                    raise SandboxLifecycleConflict("sandbox_lifecycle_version_conflict")
                db.execute("""
                    INSERT INTO sandbox_lifecycle_events
                    (attempt_id, sequence, owner_id, previous_digest, event_json, event_digest, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (attempt_id, current.event_count + 1, owner_id,
                      current.event_head_digest, event_json, event_digest, now))
                fresh = db.execute(
                    "SELECT * FROM sandbox_lifecycle_attempts WHERE attempt_id=?",
                    (attempt_id,),
                ).fetchone()
                result = self._stored(fresh)
                db.execute("COMMIT")
                return result
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    @staticmethod
    def _stored(row: sqlite3.Row) -> StoredSandboxLifecycle:
        record = _record_from(row["record_json"])
        if (
            record.identity.attempt_id != row["attempt_id"]
            or record.identity.owner_id != row["owner_id"]
            or _canonical(_identity_dict(record.identity)) != row["identity_json"]
        ):
            raise ValueError("sandbox_lifecycle_identity_binding_mismatch")
        if _sha(row["record_json"]) != row["record_digest"]:
            raise ValueError("sandbox_lifecycle_record_digest_mismatch")
        return StoredSandboxLifecycle(
            record=record, version=row["version"], event_count=row["event_count"],
            event_head_digest=row["event_head_digest"],
        )

    def verify_event_chain(self, *, attempt_id: str, owner_id: str) -> bool:
        try:
            self.get_verified(attempt_id=attempt_id, owner_id=owner_id)
            return True
        except ValueError:
            return False

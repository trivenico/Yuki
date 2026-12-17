"""Owner-scoped durable task queue for explicitly paired desktop devices.

This queue is deliberately separate from cloud workers and local-only tasks.
Only tasks explicitly targeted to a paired device may enter this store.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import uuid
from pathlib import Path
from typing import Callable, Any

from core.device_pairing import DevicePairingService
from core.sqlite_file_security import prepare_private_sqlite_path

_TASK_KIND = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_CAPABILITY = re.compile(r"^[a-z][a-z0-9_.-]{0,95}$")
_IDEMPOTENCY = re.compile(r"^[A-Za-z0-9._:-]{8,128}$")
_TASK_ID = re.compile(r"^[0-9a-f]{32}$")
_TARGETS = {"this_device_only", "any_approved"}
_TERMINAL = {"succeeded", "failed", "cancelled"}


def _now():
    return datetime.now(timezone.utc)


def _stamp(value):
    return value.astimezone(timezone.utc).isoformat()


@dataclass(frozen=True)
class DeviceTask:
    task_id: str
    owner_id: str
    task_kind: str
    required_capability: str
    target_mode: str
    device_id: str | None
    status: str
    payload_json: str
    result_json: str | None
    error_code: str | None
    idempotency_key: str
    created_at: str
    updated_at: str
    lease_expires_at: str | None
    lease_token: str | None = None

    @property
    def payload(self) -> dict[str, Any]:
        return json.loads(self.payload_json)

    def public_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id, "task_kind": self.task_kind,
            "required_capability": self.required_capability,
            "target_mode": self.target_mode, "device_id": self.device_id,
            "status": self.status, "result": json.loads(self.result_json) if self.result_json else None,
            "error_code": self.error_code, "created_at": self.created_at,
            "updated_at": self.updated_at, "lease_expires_at": self.lease_expires_at,
        }


class DeviceTaskQueue:
    """Lease-fenced queue; capability authorization is injected and deny-by-default."""

    def __init__(
        self, database_path: str | Path, pairing: DevicePairingService, *,
        capability_authorizer: Callable[[str, str, str], bool] | Any | None = None,
        lease_seconds: int = 120, max_payload_bytes: int = 64_000,
        max_tasks_per_owner: int = 500,
    ):
        if not isinstance(pairing, DevicePairingService):
            raise TypeError("pairing must be a DevicePairingService")
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int) or not 15 <= lease_seconds <= 3600:
            raise ValueError("invalid_lease_seconds")
        if isinstance(max_payload_bytes, bool) or not isinstance(max_payload_bytes, int) or not 1 <= max_payload_bytes <= 1_000_000:
            raise ValueError("invalid_max_payload_bytes")
        if isinstance(max_tasks_per_owner, bool) or not isinstance(max_tasks_per_owner, int) or not 1 <= max_tasks_per_owner <= 100_000:
            raise ValueError("invalid_max_tasks_per_owner")
        if capability_authorizer is not None and not (callable(capability_authorizer) or callable(getattr(capability_authorizer, "is_authorized_in_transaction", None))):
            raise TypeError("capability_authorizer must be callable or provide is_authorized_in_transaction")
        self.database_path = prepare_private_sqlite_path(database_path)
        if Path(self.database_path).resolve() != Path(pairing.database_path).expanduser().resolve():
            raise ValueError("device_tasks_and_pairing_must_share_database")
        self.pairing = pairing
        self.capability_authorizer = capability_authorizer or (lambda owner, device, capability: False)
        self.lease_seconds = lease_seconds
        self.max_payload_bytes = max_payload_bytes
        self.max_tasks_per_owner = max_tasks_per_owner
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS device_tasks (
                    task_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    task_kind TEXT NOT NULL,
                    required_capability TEXT NOT NULL,
                    target_mode TEXT NOT NULL CHECK(target_mode IN ('this_device_only','any_approved')),
                    device_id TEXT,
                    leased_device_id TEXT,
                    status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','failed','cancelled')),
                    payload_json TEXT NOT NULL,
                    result_json TEXT,
                    error_code TEXT,
                    idempotency_key TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    lease_expires_at TEXT,
                    lease_token_hash TEXT,
                    UNIQUE(owner_id, idempotency_key),
                    CHECK((target_mode='this_device_only' AND device_id IS NOT NULL) OR
                          (target_mode='any_approved' AND device_id IS NULL))
                )
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(device_tasks)")}
            if "leased_device_id" not in columns:
                db.execute("ALTER TABLE device_tasks ADD COLUMN leased_device_id TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS idx_device_tasks_claim ON device_tasks(status,target_mode,device_id,leased_device_id,created_at)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_device_tasks_owner ON device_tasks(owner_id,created_at)")

    def _capability_allowed(self, db, owner_id: str, device_id: str, capability: str) -> bool:
        # Reuse the queue transaction: a second SQLite writer can self-block.
        transactional = getattr(self.capability_authorizer, "is_authorized_in_transaction", None)
        if callable(transactional):
            return transactional(db, owner_id, device_id, capability) is True
        return self.capability_authorizer(owner_id, device_id, capability) is True

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5.0)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        db.execute("PRAGMA foreign_keys=ON")
        return _Connection(db)

    @staticmethod
    def _task(row, lease_token=None):
        values = dict(row)
        values.pop("lease_token_hash", None)
        values.pop("leased_device_id", None)
        values["lease_token"] = lease_token
        return DeviceTask(**values)

    def create_task(
        self, owner_id: str, *, task_kind: str, required_capability: str,
        target_mode: str, payload: dict[str, Any], idempotency_key: str,
        device_id: str | None = None,
    ) -> DeviceTask:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128:
            raise ValueError("invalid_owner")
        if not isinstance(task_kind, str) or not _TASK_KIND.fullmatch(task_kind):
            raise ValueError("invalid_task_kind")
        if not isinstance(required_capability, str) or not _CAPABILITY.fullmatch(required_capability):
            raise ValueError("invalid_required_capability")
        # cloud_only belongs to the cloud scheduler; local_only must never be
        # serialized into this cloud database. Reject both explicitly.
        if target_mode not in _TARGETS:
            raise ValueError("unsupported_device_task_target")
        if target_mode == "this_device_only":
            if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
                raise ValueError("device_id_required")
        elif device_id is not None:
            raise ValueError("device_id_not_allowed_for_any_approved")
        if not isinstance(idempotency_key, str) or not _IDEMPOTENCY.fullmatch(idempotency_key):
            raise ValueError("invalid_idempotency_key")
        if not isinstance(payload, dict):
            raise ValueError("payload_must_be_object")
        try:
            payload_json = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("payload_must_be_json_serializable") from exc
        if len(payload_json.encode("utf-8")) > self.max_payload_bytes:
            raise ValueError("payload_too_large")
        now = _stamp(_now())
        task_id = uuid.uuid4().hex
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute(
                "SELECT * FROM device_tasks WHERE owner_id=? AND idempotency_key=?",
                (owner_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                expected = (task_kind, required_capability, target_mode, device_id, payload_json)
                actual = tuple(existing[k] for k in ("task_kind", "required_capability", "target_mode", "device_id", "payload_json"))
                if actual != expected:
                    raise ValueError("idempotency_key_conflict")
                return self._task(existing)
            if target_mode == "this_device_only" and not self.pairing.owns_active_device_in_transaction(db, owner_id, device_id):
                raise PermissionError("device_not_owned_or_paired")
            count = db.execute(
                "SELECT COUNT(*) FROM device_tasks WHERE owner_id=? AND status IN ('queued','running')",
                (owner_id,),
            ).fetchone()[0]
            if count >= self.max_tasks_per_owner:
                raise ValueError("owner_task_limit_reached")
            db.execute("""
                INSERT INTO device_tasks(
                    task_id,owner_id,task_kind,required_capability,target_mode,device_id,
                    status,payload_json,result_json,error_code,idempotency_key,
                    created_at,updated_at,lease_expires_at,lease_token_hash
                ) VALUES(?,?,?,?,?,?, 'queued', ?,NULL,NULL,?,?,?,NULL,NULL)
            """, (task_id, owner_id, task_kind, required_capability, target_mode, device_id,
                  payload_json, idempotency_key, now, now))
            row = db.execute("SELECT * FROM device_tasks WHERE task_id=?", (task_id,)).fetchone()
        return self._task(row)

    def claim_next(self, device_token: str) -> DeviceTask | None:
        now = _now()
        stamp = _stamp(now)
        expiry = _stamp(now + timedelta(seconds=self.lease_seconds))
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            device = self.pairing.authenticate_device_in_transaction(db, device_token)
            if device is None:
                raise PermissionError("invalid_device_credential")
            db.execute("""
                UPDATE device_tasks SET status='failed',error_code='lease_outcome_unknown',
                    leased_device_id=NULL,lease_expires_at=NULL,lease_token_hash=NULL,updated_at=?
                WHERE status='running' AND lease_expires_at<=?
            """, (stamp, stamp))
            rows = db.execute("""
                SELECT * FROM device_tasks
                WHERE owner_id=? AND status='queued' AND
                    (device_id=? OR (target_mode='any_approved' AND device_id IS NULL))
                ORDER BY created_at,task_id LIMIT 100
            """, (device.owner_id, device.device_id)).fetchall()
            selected = next((
                row for row in rows
                if self._capability_allowed(db, device.owner_id, device.device_id, row["required_capability"])
            ), None)
            if selected is None:
                return None
            lease_token = secrets.token_urlsafe(32)
            token_hash = hashlib.sha256(lease_token.encode("ascii")).hexdigest()
            changed = db.execute("""
                UPDATE device_tasks SET status='running',leased_device_id=?,lease_expires_at=?,
                    lease_token_hash=?,updated_at=?
                WHERE task_id=? AND status='queued'
            """, (device.device_id, expiry, token_hash, stamp, selected["task_id"])).rowcount
            if changed != 1:
                return None
            claimed = db.execute("SELECT * FROM device_tasks WHERE task_id=?", (selected["task_id"],)).fetchone()
        return self._task(claimed, lease_token)

    def complete_task(
        self, device_token: str, task_id: str, *, lease_token: str,
        result: dict[str, Any] | None = None, error_code: str | None = None,
    ) -> DeviceTask:
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            raise ValueError("invalid_task_id")
        if not isinstance(lease_token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}", lease_token):
            raise ValueError("invalid_lease_token")
        if (result is None) == (error_code is None):
            raise ValueError("provide_exactly_one_result_or_error")
        result_json = None
        if result is not None:
            if not isinstance(result, dict):
                raise ValueError("result_must_be_object")
            try:
                result_json = json.dumps(result, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError) as exc:
                raise ValueError("result_must_be_json_serializable") from exc
            if len(result_json.encode("utf-8")) > self.max_payload_bytes:
                raise ValueError("result_too_large")
        elif not isinstance(error_code, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", error_code):
            raise ValueError("invalid_error_code")
        stamp = _stamp(_now())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            device = self.pairing.authenticate_device_in_transaction(db, device_token)
            if device is None:
                raise PermissionError("invalid_device_credential")
            row = db.execute(
                "SELECT * FROM device_tasks WHERE owner_id=? AND task_id=? AND leased_device_id=?",
                (device.owner_id, task_id, device.device_id),
            ).fetchone()
            if row is None:
                raise LookupError("task_not_found")
            supplied = hashlib.sha256(lease_token.encode("ascii")).hexdigest()
            stored = row["lease_token_hash"] or ""
            if row["status"] != "running" or not row["lease_expires_at"] or row["lease_expires_at"] <= stamp or not hmac.compare_digest(stored, supplied):
                raise ValueError("task_lease_expired_or_not_owned")
            # Recheck the grant at completion: revocation prevents accepting a
            # late result. Commit an unknown outcome and fence the lease before
            # returning the authorization error; raising inside this transaction
            # would roll back the safety transition.
            if not self._capability_allowed(db, device.owner_id, device.device_id, row["required_capability"]):
                db.execute("""
                    UPDATE device_tasks SET status='failed',result_json=NULL,
                        error_code='capability_revoked_outcome_unknown',
                        leased_device_id=NULL,lease_expires_at=NULL,
                        lease_token_hash=NULL,updated_at=?
                    WHERE task_id=? AND status='running' AND lease_token_hash=?
                """, (stamp, task_id, supplied))
                authorization_revoked = True
            else:
                authorization_revoked = False
                status = "succeeded" if result_json is not None else "failed"
                db.execute("""
                    UPDATE device_tasks SET status=?,result_json=?,error_code=?,
                        leased_device_id=NULL,lease_expires_at=NULL,lease_token_hash=NULL,updated_at=?
                    WHERE task_id=? AND status='running' AND lease_token_hash=?
                """, (status, result_json, error_code, stamp, task_id, supplied))
            updated = db.execute("SELECT * FROM device_tasks WHERE task_id=?", (task_id,)).fetchone()
        if authorization_revoked:
            raise PermissionError("device_capability_not_authorized")
        return self._task(updated)

    def cancel_task(self, owner_id: str, task_id: str) -> bool:
        if not isinstance(task_id, str) or not _TASK_ID.fullmatch(task_id):
            return False
        stamp = _stamp(_now())
        with self._connect() as db:
            return db.execute("""
                UPDATE device_tasks SET status='cancelled',leased_device_id=NULL,lease_expires_at=NULL,
                    lease_token_hash=NULL,updated_at=?
                WHERE owner_id=? AND task_id=? AND status IN ('queued','running')
            """, (stamp, owner_id, task_id)).rowcount == 1

    def get_task(self, owner_id: str, task_id: str) -> DeviceTask | None:
        with self._connect() as db:
            row = db.execute("SELECT * FROM device_tasks WHERE owner_id=? AND task_id=?", (owner_id, task_id)).fetchone()
        return self._task(row) if row else None

    def list_tasks(self, owner_id: str, *, limit: int = 100) -> list[DeviceTask]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("invalid_limit")
        with self._connect() as db:
            rows = db.execute("SELECT * FROM device_tasks WHERE owner_id=? ORDER BY created_at DESC LIMIT ?", (owner_id, limit)).fetchall()
        return [self._task(row) for row in rows]


class _Connection:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        return self.connection

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.connection.commit()
            else:
                self.connection.rollback()
        finally:
            self.connection.close()
        return False

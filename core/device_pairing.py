"""One-time, owner-bound pairing for trusted Yuki compute devices.

This service stores only hashes of pairing codes and device bearer tokens.
It does not expose a network listener; the embedding API must authenticate the
user, display the code securely, and deliver device tokens over TLS.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import re
import secrets
import sqlite3
import uuid
from pathlib import Path

from core.sqlite_file_security import prepare_private_sqlite_path


_NAME_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,80}$")


def _now():
    return datetime.now(timezone.utc)


def _stamp(value):
    return value.astimezone(timezone.utc).isoformat()


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class PairingChallenge:
    code: str
    expires_at: str


@dataclass(frozen=True)
class PairedDevice:
    device_id: str
    owner_id: str
    name: str
    created_at: str
    last_seen_at: str | None


@dataclass(frozen=True)
class DeviceCredential:
    token: str
    device: PairedDevice


class DevicePairingError(PermissionError):
    """Generic invalid/expired/reused pairing or device credential."""


class DevicePairingService:
    """Issue short-lived, single-use pairing codes and revocable device tokens."""

    def __init__(self, database_path: str | Path, *, pairing_ttl_seconds: int = 180):
        if isinstance(pairing_ttl_seconds, bool) or not isinstance(pairing_ttl_seconds, int) or not 30 <= pairing_ttl_seconds <= 600:
            raise ValueError("pairing_ttl_seconds must be between 30 and 600")
        self.database_path = prepare_private_sqlite_path(database_path)
        self.pairing_ttl_seconds = pairing_ttl_seconds
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS device_pairing_challenges (
                    code_hash TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    consumed_at TEXT
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS paired_devices (
                    device_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    token_hash TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL,
                    last_seen_at TEXT,
                    revoked_at TEXT
                )
            """)
            db.execute("CREATE INDEX IF NOT EXISTS idx_paired_devices_owner ON paired_devices(owner_id, created_at)")
            db.execute("""
                CREATE TABLE IF NOT EXISTS device_revocation_operations (
                    owner_id TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('pending','completed')),
                    requested_at TEXT NOT NULL,
                    completed_at TEXT,
                    PRIMARY KEY(owner_id, device_id),
                    FOREIGN KEY(device_id) REFERENCES paired_devices(device_id)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_device_revocation_pending
                ON device_revocation_operations(status, requested_at)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS device_pairing_rate_limits (
                    bucket_hash TEXT PRIMARY KEY,
                    window_started INTEGER NOT NULL,
                    attempts INTEGER NOT NULL CHECK(attempts > 0)
                )
            """)

    def _connect(self):
        return _Connection(sqlite3.connect(self.database_path, timeout=5.0))

    @staticmethod
    def _owner(owner_id):
        if not isinstance(owner_id, str) or not 1 <= len(owner_id) <= 128 or not owner_id.strip():
            raise ValueError("owner_id must be non-empty text of at most 128 characters")
        return owner_id

    @staticmethod
    def _name(name):
        if not isinstance(name, str) or not _NAME_RE.fullmatch(name.strip()):
            raise ValueError("device name must contain 1-80 printable characters")
        return name.strip()

    @staticmethod
    def _device(row):
        return PairedDevice(
            device_id=row["device_id"], owner_id=row["owner_id"], name=row["name"],
            created_at=row["created_at"], last_seen_at=row["last_seen_at"],
        )

    def allow_pairing_attempt(self, scope: str, identity: str, *, limit: int = 10,
                              window_seconds: int = 300) -> bool:
        """Durably rate-limit pairing attempts across processes.

        Only a digest of the supplied identity is persisted. Callers must pass
        an authenticated owner ID or the ASGI server's trusted peer address.
        """
        if scope not in {"challenge", "challenge-ip", "pair"}:
            raise ValueError("unsupported pairing rate-limit scope")
        if not isinstance(identity, str) or not identity or len(identity) > 256:
            raise ValueError("invalid pairing rate-limit identity")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        if isinstance(window_seconds, bool) or not isinstance(window_seconds, int) or not 1 <= window_seconds <= 86400:
            raise ValueError("window_seconds must be between 1 and 86400")
        bucket = hashlib.sha256((scope + "\\0" + identity).encode("utf-8")).hexdigest()
        now = int(_now().timestamp())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT window_started, attempts FROM device_pairing_rate_limits WHERE bucket_hash=?",
                (bucket,),
            ).fetchone()
            if row is None:
                bucket_count = db.execute(
                    "SELECT COUNT(*) AS count FROM device_pairing_rate_limits"
                ).fetchone()["count"]
                if bucket_count >= 10000:
                    # Fail closed rather than evicting active buckets and
                    # allowing an attacker to reset another client's limit.
                    allowed = False
                else:
                    db.execute(
                        "INSERT INTO device_pairing_rate_limits(bucket_hash,window_started,attempts) VALUES(?,?,1)",
                        (bucket, now),
                    )
                    allowed = True
            elif now - row["window_started"] >= window_seconds:
                db.execute(
                    "UPDATE device_pairing_rate_limits SET window_started=?, attempts=1 WHERE bucket_hash=?",
                    (now, bucket),
                )
                allowed = True
            elif row["attempts"] >= limit:
                allowed = False
            else:
                db.execute(
                    "UPDATE device_pairing_rate_limits SET attempts=attempts+1 WHERE bucket_hash=?",
                    (bucket,),
                )
                allowed = True
            db.execute(
                "DELETE FROM device_pairing_rate_limits WHERE window_started<?",
                (now - 86400,),
            )
            # Expired buckets are removed above; active buckets are never
            # evicted because that would reset another caller's rate limit.
        return allowed

    def create_pairing_challenge(self, owner_id: str) -> PairingChallenge:
        """Create a one-time code; caller must show it only to the authenticated owner."""
        owner_id = self._owner(owner_id)
        code = secrets.token_urlsafe(32)
        now = _now()
        expires = now + timedelta(seconds=self.pairing_ttl_seconds)
        with self._connect() as db:
            db.execute(
                "INSERT INTO device_pairing_challenges(code_hash,owner_id,created_at,expires_at) VALUES(?,?,?,?)",
                (_digest(code), owner_id, _stamp(now), _stamp(expires)),
            )
            # Bound abandoned challenges per owner; expired rows are not credentials.
            db.execute("""
                DELETE FROM device_pairing_challenges
                WHERE owner_id=? AND (expires_at<=? OR code_hash IN (
                    SELECT code_hash FROM device_pairing_challenges
                    WHERE owner_id=? ORDER BY created_at DESC LIMIT -1 OFFSET 10
                ))
            """, (owner_id, _stamp(now), owner_id))
        return PairingChallenge(code=code, expires_at=_stamp(expires))

    def pair_device(self, code: str, name: str) -> DeviceCredential:
        """Consume a challenge exactly once and return a bearer token only once."""
        if not isinstance(code, str) or not 20 <= len(code) <= 128:
            raise DevicePairingError("Invalid or expired pairing challenge.")
        name = self._name(name)
        now = _now()
        code_hash = _digest(code)
        token = secrets.token_urlsafe(32)
        device_id = "dev_" + uuid.uuid4().hex
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT owner_id, expires_at, consumed_at
                FROM device_pairing_challenges WHERE code_hash=?
            """, (code_hash,)).fetchone()
            if row is None or row["consumed_at"] is not None or row["expires_at"] <= _stamp(now):
                raise DevicePairingError("Invalid or expired pairing challenge.")
            changed = db.execute("""
                UPDATE device_pairing_challenges SET consumed_at=?
                WHERE code_hash=? AND consumed_at IS NULL AND expires_at>?
            """, (_stamp(now), code_hash, _stamp(now))).rowcount
            if changed != 1:
                raise DevicePairingError("Invalid or expired pairing challenge.")
            db.execute("""
                INSERT INTO paired_devices(device_id,owner_id,name,token_hash,created_at)
                VALUES(?,?,?,?,?)
            """, (device_id, row["owner_id"], name, _digest(token), _stamp(now)))
            device_row = db.execute(
                "SELECT * FROM paired_devices WHERE device_id=?", (device_id,)
            ).fetchone()
        return DeviceCredential(token=token, device=self._device(device_row))

    def authenticate_device_in_transaction(self, db, token: str) -> PairedDevice | None:
        """Resolve and touch a device using the caller's active SQLite transaction.

        Inference job claims/completions use this against the same database as
        revocation so credential validation and the state transition serialize.
        """
        if not isinstance(token, str) or not 20 <= len(token) <= 256:
            return None
        row = db.execute("""
            SELECT * FROM paired_devices
            WHERE token_hash=? AND revoked_at IS NULL
              AND NOT EXISTS (
                  SELECT 1 FROM device_revocation_operations r
                  WHERE r.owner_id=paired_devices.owner_id
                    AND r.device_id=paired_devices.device_id
                    AND r.status='pending'
              )
        """, (_digest(token),)).fetchone()
        if row is None:
            return None
        now = _stamp(_now())
        db.execute("UPDATE paired_devices SET last_seen_at=? WHERE device_id=? AND revoked_at IS NULL",
                   (now, row["device_id"]))
        updated = db.execute("SELECT * FROM paired_devices WHERE device_id=? AND revoked_at IS NULL",
                             (row["device_id"],)).fetchone()
        return self._device(updated) if updated is not None else None

    def authenticate_device(self, token: str) -> PairedDevice | None:
        """Resolve a device token without returning its stored hash or owner secrets."""
        with self._connect() as db:
            return self.authenticate_device_in_transaction(db, token)

    def owns_active_device_in_transaction(self, db, owner_id: str, device_id: str) -> bool:
        owner_id = self._owner(owner_id)
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            return False
        row = db.execute(
            """SELECT 1 FROM paired_devices p
               WHERE p.device_id=? AND p.owner_id=? AND p.revoked_at IS NULL
                 AND NOT EXISTS (
                   SELECT 1 FROM device_revocation_operations r
                   WHERE r.owner_id=p.owner_id AND r.device_id=p.device_id
                     AND r.status='pending'
                 )""",
            (device_id, owner_id),
        ).fetchone()
        return row is not None

    def with_active_device(self, owner_id: str, device_id: str, operation):
        """Run a dependent admission while holding the device/revocation fence.

        The callback must acquire any secondary resource-ledger lock only after
        this pairing/jobs database write lock. Revocation uses the same order,
        so admission cannot commit after a pending revocation has won.
        """
        owner_id = self._owner(owner_id)
        if not callable(operation):
            raise TypeError("operation_must_be_callable")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self.owns_active_device_in_transaction(db, owner_id, device_id):
                raise PermissionError("device_not_owned_or_paired")
            return operation()

    def owns_active_device(self, owner_id: str, device_id: str) -> bool:
        """Check active device ownership using the pairing service's own database."""
        owner_id = self._owner(owner_id)
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            return False
        with self._connect() as db:
            row = db.execute(
                """SELECT 1 FROM paired_devices p
                   WHERE p.device_id=? AND p.owner_id=? AND p.revoked_at IS NULL
                     AND NOT EXISTS (
                       SELECT 1 FROM device_revocation_operations r
                       WHERE r.owner_id=p.owner_id AND r.device_id=p.device_id
                         AND r.status='pending'
                     )""",
                (device_id, owner_id),
            ).fetchone()
            return row is not None

    def list_devices(self, owner_id: str) -> list[PairedDevice]:
        owner_id = self._owner(owner_id)
        with self._connect() as db:
            rows = db.execute("""
                SELECT * FROM paired_devices
                WHERE owner_id=? AND revoked_at IS NULL ORDER BY created_at DESC LIMIT 100
            """, (owner_id,)).fetchall()
            return [self._device(row) for row in rows]


    def is_device_revocation_pending_in_transaction(self, db, owner_id: str, device_id: str) -> bool:
        """Return whether a device is fenced by an unfinished revocation saga."""
        owner_id = self._owner(owner_id)
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            return False
        row = db.execute("""
            SELECT 1 FROM device_revocation_operations
            WHERE owner_id=? AND device_id=? AND status='pending'
        """, (owner_id, device_id)).fetchone()
        return row is not None

    def pending_device_revocations(self, *, limit: int = 100) -> list[dict[str, str]]:
        """List a bounded page of durable revocation intents for reconciliation."""
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("limit_must_be_between_1_and_500")
        with self._connect() as db:
            rows = db.execute("""
                SELECT owner_id,device_id,requested_at
                FROM device_revocation_operations
                WHERE status='pending'
                ORDER BY requested_at,owner_id,device_id LIMIT ?
            """, (limit,)).fetchall()
            return [dict(row) for row in rows]

    def complete_device_revocation(self, owner_id: str, device_id: str,
                                   release_reservations) -> bool:
        """Release external reservations then acknowledge the durable intent.

        The callback must be idempotent: if this process crashes after releasing
        the ledger but before this SQLite transaction commits, reconciliation
        invokes it again. It runs while the pairing DB write lock is held, which
        establishes the required pairing DB -> reservation ledger lock order.
        """
        owner_id = self._owner(owner_id)
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            return False
        if not callable(release_reservations):
            raise TypeError("release_reservations_must_be_callable")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT status FROM device_revocation_operations
                WHERE owner_id=? AND device_id=?
            """, (owner_id, device_id)).fetchone()
            if row is None:
                return False
            if row["status"] == "completed":
                return True
            release_reservations(owner_id, device_id)
            changed = db.execute("""
                UPDATE device_revocation_operations
                SET status='completed', completed_at=?
                WHERE owner_id=? AND device_id=? AND status='pending'
            """, (_stamp(_now()), owner_id, device_id)).rowcount
            return changed == 1

    def revoke_device(self, owner_id: str, device_id: str) -> bool:
        owner_id = self._owner(owner_id)
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            return False
        with self._connect() as db:
            # Revoke the device and invalidate its outstanding inference work
            # under one SQLite write lock. Job claim/completion operations use
            # this same database, so no worker can win between these updates.
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("""
                UPDATE paired_devices SET revoked_at=?
                WHERE owner_id=? AND device_id=? AND revoked_at IS NULL
            """, (_stamp(_now()), owner_id, device_id)).rowcount
            if changed != 1:
                return False
            db.execute("""
                INSERT INTO device_revocation_operations(
                    owner_id,device_id,status,requested_at,completed_at
                ) VALUES(?,?,'pending',?,NULL)
                ON CONFLICT(owner_id,device_id) DO UPDATE SET
                    status='pending', requested_at=excluded.requested_at,
                    completed_at=NULL
            """, (owner_id, device_id, _stamp(_now())))
            has_jobs = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='inference_jobs'"
            ).fetchone()
            if has_jobs:
                db.execute("""
                    UPDATE inference_jobs
                    SET status='cancelled', lease_expires_at=NULL,
                        lease_token_hash=NULL, error_code='device_revoked', updated_at=?
                    WHERE device_id=? AND status IN ('queued','running')
                """, (_stamp(_now()), device_id))
            return True


    def with_authenticated_device(self, token: str, operation):
        """Authenticate a device and run its heartbeat transition under the revocation fence.

        The callback receives the authenticated PairedDevice. It must acquire
        dependent stores only after this pairing/jobs SQLite write lock.
        """
        if not callable(operation):
            raise TypeError("operation_must_be_callable")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            device = self.authenticate_device_in_transaction(db, token)
            if device is None:
                return None
            return operation(device)

    def with_active_device_ids(self, owner_id: str, operation):
        """Run a bounded read callback with a consistent active-device snapshot."""
        owner_id = self._owner(owner_id)
        if not callable(operation):
            raise TypeError("operation_must_be_callable")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""
                SELECT p.device_id FROM paired_devices p
                WHERE p.owner_id=? AND p.revoked_at IS NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM device_revocation_operations r
                    WHERE r.owner_id=p.owner_id AND r.device_id=p.device_id
                      AND r.status='pending'
                  )
                ORDER BY p.created_at DESC LIMIT 100
            """, (owner_id,)).fetchall()
            return operation({row["device_id"] for row in rows})

    def is_device_revocation_pending(self, owner_id: str, device_id: str) -> bool:
        """Check the durable revocation journal without exposing its contents."""
        with self._connect() as db:
            return self.is_device_revocation_pending_in_transaction(
                db, owner_id, device_id,
            )


class _Connection:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA busy_timeout=5000")
        self.connection.execute("PRAGMA foreign_keys=ON")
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

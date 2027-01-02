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
from typing import Callable

from core.sqlite_file_security import prepare_private_sqlite_path


_NAME_RE = re.compile(r"^[^\x00-\x1f\x7f]{1,80}$")
_DEVICE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{20,256}$")

_MAX_RATE_LIMIT_SUBJECTS_PER_ACTION = 10000


def _is_utf8_bounded(value: str, maximum: int) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return len(value.encode("utf-8")) <= maximum
    except UnicodeEncodeError:
        return False


def _now():
    return datetime.now(timezone.utc)


def _stamp(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamp_must_be_timezone_aware_datetime")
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


class PairingRateLimited(DevicePairingError):
    """Raised when a persistent owner or source pairing limit is exhausted."""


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
                    state TEXT NOT NULL CHECK(state IN ('pending','completed')),
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(owner_id, device_id)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS device_pairing_rate_limits (
                    action TEXT NOT NULL CHECK(action IN ('challenge','pair')),
                    subject_hash TEXT NOT NULL,
                    window_started_at TEXT NOT NULL,
                    attempts INTEGER NOT NULL CHECK(attempts > 0),
                    PRIMARY KEY(action, subject_hash)
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_device_revocation_pending
                ON device_revocation_operations(state, created_at)
            """)

    def _connect(self):
        return _Connection(sqlite3.connect(self.database_path, timeout=5.0))

    @staticmethod
    def _owner(owner_id):
        if not isinstance(owner_id, str) or not 1 <= len(owner_id) <= 128 or not owner_id.strip() or not _is_utf8_bounded(owner_id, 128):
            raise ValueError("owner_id must be non-empty text of at most 128 characters")
        return owner_id

    @staticmethod
    def _name(name):
        if not isinstance(name, str) or not _NAME_RE.fullmatch(name.strip()) or not _is_utf8_bounded(name.strip(), 320):
            raise ValueError("device name must contain 1-80 printable characters")
        return name.strip()

    @staticmethod
    def _device(row):
        return PairedDevice(
            device_id=row["device_id"], owner_id=row["owner_id"], name=row["name"],
            created_at=row["created_at"], last_seen_at=row["last_seen_at"],
        )

    @staticmethod
    def _consume_rate_limit(db, action: str, subject: str, *, limit: int,
                            window_seconds: int, now: datetime) -> None:
        """Consume one persistent fixed-window attempt inside the caller's transaction."""
        if not isinstance(subject, str) or not subject or len(subject) > 512 or not _is_utf8_bounded(subject, 2048):
            raise ValueError("invalid_pairing_rate_limit_subject")
        subject_hash = hashlib.sha256(
            (action + "\x00" + subject).encode("utf-8")
        ).hexdigest()
        stamp = _stamp(now)
        # Keep this abuse-control table bounded even when attackers rotate source
        # addresses. Expired windows no longer contribute to admission decisions.
        retention_cutoff = _stamp(now - timedelta(days=1))
        db.execute(
            "DELETE FROM device_pairing_rate_limits WHERE window_started_at<=?",
            (retention_cutoff,),
        )
        row = db.execute(
            "SELECT window_started_at, attempts FROM device_pairing_rate_limits "
            "WHERE action=? AND subject_hash=?",
            (action, subject_hash),
        ).fetchone()
        if row is None:
            # Never evict active subjects: doing so would reset their quotas.
            # At capacity, fail closed for new subjects until retention cleanup
            # frees space. Existing subjects can still consume their own quota.
            count = db.execute(
                "SELECT COUNT(*) FROM device_pairing_rate_limits WHERE action=?",
                (action,),
            ).fetchone()[0]
            if count >= _MAX_RATE_LIMIT_SUBJECTS_PER_ACTION:
                raise PairingRateLimited("Pairing rate-limit capacity is exhausted.")
            db.execute(
                "INSERT INTO device_pairing_rate_limits"
                "(action,subject_hash,window_started_at,attempts) VALUES(?,?,?,1)",
                (action, subject_hash, stamp),
            )
            return
        started = datetime.fromisoformat(row["window_started_at"])
        if started + timedelta(seconds=window_seconds) <= now:
            db.execute(
                "UPDATE device_pairing_rate_limits SET window_started_at=?,attempts=1 "
                "WHERE action=? AND subject_hash=?",
                (stamp, action, subject_hash),
            )
            return
        if int(row["attempts"]) >= limit:
            raise PairingRateLimited("Pairing rate limit exceeded.")
        db.execute(
            "UPDATE device_pairing_rate_limits SET attempts=attempts+1 "
            "WHERE action=? AND subject_hash=?",
            (action, subject_hash),
        )

    def create_pairing_challenge(self, owner_id: str) -> PairingChallenge:
        """Create a one-time code; caller must show it only to the authenticated owner."""
        owner_id = self._owner(owner_id)
        code = secrets.token_urlsafe(32)
        now = _now()
        expires = now + timedelta(seconds=self.pairing_ttl_seconds)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._consume_rate_limit(
                db, "challenge", owner_id, limit=10,
                window_seconds=900, now=now,
            )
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

    def pair_device(self, code: str, name: str, *, rate_limit_key: str = "unknown") -> DeviceCredential:
        """Consume a challenge exactly once and return a bearer token only once.

        The source key is supplied by the embedding HTTP server from its direct
        ASGI peer address. Forwarded headers are deliberately not trusted here.
        """
        now = _now()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self._consume_rate_limit(
                db, "pair", rate_limit_key, limit=20,
                window_seconds=900, now=now,
            )
        # Persist the attempt counter before validating attacker-controlled input.
        if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{20,128}", code):
            raise DevicePairingError("Invalid or expired pairing challenge.")
        name = self._name(name)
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
        if not isinstance(token, str) or not _DEVICE_TOKEN_RE.fullmatch(token):
            return None
        row = db.execute("""
            SELECT * FROM paired_devices
            WHERE token_hash=? AND revoked_at IS NULL
        """, (_digest(token),)).fetchone()
        if row is None:
            return None
        if self.device_revocation_pending_in_transaction(db, row["owner_id"], row["device_id"]):
            raise PermissionError("device_revocation_pending")
        now = _stamp(_now())
        db.execute("UPDATE paired_devices SET last_seen_at=? WHERE device_id=? AND revoked_at IS NULL",
                   (now, row["device_id"]))
        updated = db.execute("SELECT * FROM paired_devices WHERE device_id=? AND revoked_at IS NULL",
                             (row["device_id"],)).fetchone()
        return self._device(updated) if updated is not None else None

    def with_authenticated_device(self, token: str, operation: Callable[[PairedDevice], object]):
        """Run a dependent operation while serialized against device revocation.

        The pairing write lock remains held until the callback and its transaction
        finish. Callbacks must use a consistent lock order (pairing DB first).
        """
        if not isinstance(token, str) or not _DEVICE_TOKEN_RE.fullmatch(token):
            return None
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM paired_devices
                WHERE token_hash=? AND revoked_at IS NULL
            """, (_digest(token),)).fetchone()
            if row is None:
                return None
            if self.device_revocation_pending_in_transaction(
                db, row["owner_id"], row["device_id"],
            ):
                raise PermissionError("device_revocation_pending")
            now = _stamp(_now())
            changed = db.execute("""
                UPDATE paired_devices SET last_seen_at=?
                WHERE device_id=? AND revoked_at IS NULL
            """, (now, row["device_id"])).rowcount
            if changed != 1:
                return None
            updated = db.execute(
                "SELECT * FROM paired_devices WHERE device_id=? AND revoked_at IS NULL",
                (row["device_id"],),
            ).fetchone()
            if updated is None:
                return None
            return operation(self._device(updated))

    def with_active_device(self, owner_id: str, device_id: str,
                           operation: Callable[[PairedDevice], object]):
        """Run an owner-scoped operation while holding the revocation lock."""
        owner_id = self._owner(owner_id)
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            raise ValueError("invalid_device_id")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT * FROM paired_devices
                WHERE owner_id=? AND device_id=? AND revoked_at IS NULL
            """, (owner_id, device_id)).fetchone()
            if row is None:
                raise DevicePairingError("Invalid or revoked paired device.")
            if self.device_revocation_pending_in_transaction(db, owner_id, device_id):
                raise PermissionError("device_revocation_pending")
            return operation(self._device(row))

    def with_online_device_in_transaction(
        self, db: sqlite3.Connection, owner_id: str, device_id: str,
        operation: Callable[[PairedDevice], object], *,
        online_window_seconds: int = 90,
    ):
        """Validate an online owner device using the caller's pairing DB transaction.

        The caller must hold this service's pairing/jobs database write lock
        (BEGIN IMMEDIATE). This method never opens or commits a connection, so
        admission can persist its job intent before acquiring the reservation
        ledger lock without reversing the global lock order.
        """
        if not isinstance(db, sqlite3.Connection) or not db.in_transaction:
            raise ValueError("active_pairing_database_transaction_required")
        databases = db.execute("PRAGMA database_list").fetchall()
        main_path = next((row[2] for row in databases if row[1] == "main"), "")
        if not main_path or Path(main_path).resolve() != Path(self.database_path).resolve():
            raise ValueError("pairing_database_transaction_required")
        owner_id = self._owner(owner_id)
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            raise ValueError("invalid_device_id")
        if type(online_window_seconds) is not int or not 15 <= online_window_seconds <= 3600:
            raise ValueError("invalid_online_window_seconds")
        cutoff = _stamp(_now() - timedelta(seconds=online_window_seconds))
        row = db.execute("""
            SELECT * FROM paired_devices
            WHERE owner_id=? AND device_id=? AND revoked_at IS NULL
        """, (owner_id, device_id)).fetchone()
        if row is None:
            raise DevicePairingError("Invalid or revoked paired device.")
        if self.device_revocation_pending_in_transaction(db, owner_id, device_id):
            raise PermissionError("device_revocation_pending")
        try:
            state = db.execute("""
                SELECT status,last_seen_at FROM device_agent_state
                WHERE owner_id=? AND device_id=?
            """, (owner_id, device_id)).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                raise DevicePairingError("paired_device_offline_or_degraded") from None
            raise
        if state is None or state["status"] == "degraded" or state["last_seen_at"] < cutoff:
            raise DevicePairingError("paired_device_offline_or_degraded")
        return operation(self._device(row))

    def with_online_device(self, owner_id: str, device_id: str,
                           operation: Callable[[PairedDevice], object], *,
                           online_window_seconds: int = 90):
        """Run an owner-scoped operation only for a recently heartbeating device."""
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            return self.with_online_device_in_transaction(
                db, owner_id, device_id, operation,
                online_window_seconds=online_window_seconds,
            )
    def with_active_device_ids(self, owner_id: str,
                               operation: Callable[[set[str]], object]):
        """Run a device-presence snapshot callback under the revocation lock."""
        owner_id = self._owner(owner_id)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute("""
                SELECT device.device_id FROM paired_devices AS device
                WHERE device.owner_id=? AND device.revoked_at IS NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM device_revocation_operations AS revocation
                    WHERE revocation.owner_id=device.owner_id
                      AND revocation.device_id=device.device_id
                      AND revocation.state='pending'
                  )
            """, (owner_id,)).fetchall()
            return operation({row["device_id"] for row in rows})

    def authenticate_device(self, token: str) -> PairedDevice | None:
        """Resolve a device token without returning its stored hash or owner secrets."""
        result = self.with_authenticated_device(token, lambda device: device)
        return result if isinstance(result, PairedDevice) else None

    def owns_active_device_in_transaction(self, db, owner_id: str, device_id: str) -> bool:
        owner_id = self._owner(owner_id)
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            return False
        row = db.execute(
            "SELECT 1 FROM paired_devices WHERE device_id=? AND owner_id=? AND revoked_at IS NULL",
            (device_id, owner_id),
        ).fetchone()
        return row is not None

    def owns_active_device(self, owner_id: str, device_id: str) -> bool:
        """Check active device ownership using the pairing service's own database."""
        owner_id = self._owner(owner_id)
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            return False
        with self._connect() as db:
            row = db.execute(
                "SELECT 1 FROM paired_devices WHERE device_id=? AND owner_id=? AND revoked_at IS NULL",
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

    def begin_device_revocation(self, owner_id: str, device_id: str) -> None:
        """Persist revocation intent before touching the separate reservation ledger."""
        owner_id = self._owner(owner_id)
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            raise ValueError("invalid_device_id")
        stamp = _stamp(_now())
        with self._connect() as db:
            db.execute("""
                INSERT INTO device_revocation_operations
                    (owner_id,device_id,state,created_at,updated_at)
                VALUES(?,?,'pending',?,?)
                ON CONFLICT(owner_id,device_id) DO UPDATE SET
                    state='pending',updated_at=excluded.updated_at
            """, (owner_id, device_id, stamp, stamp))

    def complete_device_revocation(self, owner_id: str, device_id: str) -> None:
        owner_id = self._owner(owner_id)
        stamp = _stamp(_now())
        with self._connect() as db:
            db.execute("""
                UPDATE device_revocation_operations SET state='completed',updated_at=?
                WHERE owner_id=? AND device_id=?
            """, (stamp, owner_id, device_id))

    def pending_device_revocations(self, *, limit: int = 100) -> list[tuple[str, str]]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("invalid_limit")
        with self._connect() as db:
            rows = db.execute("""
                SELECT owner_id,device_id FROM device_revocation_operations
                WHERE state='pending' ORDER BY created_at,owner_id,device_id LIMIT ?
            """, (limit,)).fetchall()
        return [(row["owner_id"], row["device_id"]) for row in rows]

    def is_device_revocation_pending(self, owner_id: str, device_id: str) -> bool:
        owner_id = self._owner(owner_id)
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            raise ValueError("invalid_device_id")
        with self._connect() as db:
            return self.device_revocation_pending_in_transaction(db, owner_id, device_id)

    def device_revocation_pending_in_transaction(
        self, db: sqlite3.Connection, owner_id: str, device_id: str,
    ) -> bool:
        row = db.execute("""
            SELECT 1 FROM device_revocation_operations
            WHERE owner_id=? AND device_id=? AND state='pending'
        """, (self._owner(owner_id), device_id)).fetchone()
        return row is not None

    def revoke_device(self, owner_id: str, device_id: str, *,
                      before_commit: Callable[[], object] | None = None,
                      in_transaction: Callable[[sqlite3.Connection], object] | None = None) -> bool:
        """Revoke a device and invalidate dependent leases before commit.

        The callback runs while the pairing write lock is held. If it fails,
        revocation rolls back, so dependent state cannot be half-invalidated.
        Callbacks must preserve the global lock order: pairing DB first.
        """
        owner_id = self._owner(owner_id)
        if not isinstance(device_id, str) or not 1 <= len(device_id) <= 128:
            return False
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("""
                UPDATE paired_devices SET revoked_at=?
                WHERE owner_id=? AND device_id=? AND revoked_at IS NULL
            """, (_stamp(_now()), owner_id, device_id)).rowcount
            already_revoked = False
            if changed != 1:
                row = db.execute(
                    "SELECT revoked_at FROM paired_devices WHERE owner_id=? AND device_id=?",
                    (owner_id, device_id),
                ).fetchone()
                if row is None or row["revoked_at"] is None:
                    return False
                already_revoked = True
            # Repeat dependent invalidation to recover crashes before journal acknowledgement.
            if in_transaction is not None:
                if not callable(in_transaction):
                    raise TypeError("in_transaction_must_be_callable")
                in_transaction(db)
            if before_commit is not None:
                if not callable(before_commit):
                    raise TypeError("before_commit_must_be_callable")
                before_commit()
            return not already_revoked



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

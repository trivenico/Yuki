"""Authenticated, atomic resource leases for paired Yuki compute devices."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
from pathlib import Path
import re
import secrets
import sqlite3

from core.auth import BuiltInAuthService
from core.device_pairing import DevicePairingService
from core.sqlite_file_security import prepare_private_sqlite_path

_ID = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}$")
_MAX = 2**60


def _stamp(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("clock_must_return_timezone_aware_datetime")
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _amount(value: object) -> bool:
    return type(value) is int and 0 <= value <= _MAX


@dataclass(frozen=True)
class ResourceReservation:
    reservation_id: str
    owner_id: str
    device_id: str
    task_id: str
    memory_bytes: int
    cpu_millicores: int
    gpu_memory_bytes: int
    fencing_token: int
    expires_at: str
    status: str
    token: str = field(repr=False)


class ReservationError(RuntimeError):
    pass


class CapacityUnavailable(ReservationError):
    pass


class ReservationConflict(ReservationError):
    pass


class StaleReservation(ReservationError):
    pass


class DeviceResourceReservationService:
    """Issues leases only to authenticated users and publishes capacity from paired devices."""

    def __init__(self, database_path: str | Path, auth_service: BuiltInAuthService,
                 pairing_service: DevicePairingService, *, lease_seconds: int = 120,
                 capacity_max_age_seconds: int = 60, clock=None,
                 max_active_reservations_per_owner: int = 64,
                 max_active_reservations_per_device: int = 16,
                 capacity_safety_margin_ratio: float = 0.05,
                 online_window_seconds: int = 90):
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service_must_be_BuiltInAuthService")
        if not isinstance(pairing_service, DevicePairingService):
            raise TypeError("pairing_service_must_be_DevicePairingService")
        if type(lease_seconds) is not int or not 5 <= lease_seconds <= 3600:
            raise ValueError("invalid_lease_seconds")
        if type(capacity_max_age_seconds) is not int or not 1 <= capacity_max_age_seconds <= 3600:
            raise ValueError("invalid_capacity_max_age_seconds")
        if type(max_active_reservations_per_owner) is not int or not 1 <= max_active_reservations_per_owner <= 10000:
            raise ValueError("invalid_owner_reservation_limit")
        if type(max_active_reservations_per_device) is not int or not 1 <= max_active_reservations_per_device <= 1000:
            raise ValueError("invalid_device_reservation_limit")
        if isinstance(capacity_safety_margin_ratio, bool) or not isinstance(capacity_safety_margin_ratio, (int, float)) or not 0 <= capacity_safety_margin_ratio <= 0.5:
            raise ValueError("invalid_capacity_safety_margin_ratio")
        if type(online_window_seconds) is not int or not 15 <= online_window_seconds <= 3600:
            raise ValueError("invalid_online_window_seconds")
        self.path = prepare_private_sqlite_path(database_path)
        if Path(self.path).resolve() == Path(pairing_service.database_path).resolve():
            raise ValueError("reservation_database_must_be_separate_from_pairing_database")
        self.auth_service = auth_service
        self.pairing_service = pairing_service
        self.lease_seconds = lease_seconds
        self.capacity_max_age_seconds = capacity_max_age_seconds
        self.clock = clock if clock is not None else (lambda: datetime.now(timezone.utc))
        self.max_active_reservations_per_owner = max_active_reservations_per_owner
        self.max_active_reservations_per_device = max_active_reservations_per_device
        self.capacity_safety_margin_ratio = float(capacity_safety_margin_ratio)
        self.online_window_seconds = online_window_seconds
        self._clock_now()
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS resource_capacity(
                    owner_id TEXT NOT NULL, device_id TEXT NOT NULL,
                    memory_bytes INTEGER NOT NULL CHECK(memory_bytes>=0),
                    cpu_millicores INTEGER NOT NULL CHECK(cpu_millicores>=0),
                    gpu_memory_bytes INTEGER NOT NULL CHECK(gpu_memory_bytes>=0),
                    observed_at TEXT NOT NULL, generation INTEGER NOT NULL DEFAULT 1,
                    next_fence INTEGER NOT NULL DEFAULT 1,
                    source_sequence INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(owner_id,device_id));
                CREATE TABLE IF NOT EXISTS resource_capacity_watermarks(
                    owner_id TEXT NOT NULL, device_id TEXT NOT NULL,
                    source_sequence INTEGER NOT NULL,
                    PRIMARY KEY(owner_id,device_id));
                CREATE TABLE IF NOT EXISTS resource_reservations(
                    reservation_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
                    device_id TEXT NOT NULL, task_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL, memory_bytes INTEGER NOT NULL,
                    cpu_millicores INTEGER NOT NULL, gpu_memory_bytes INTEGER NOT NULL,
                    fencing_token INTEGER NOT NULL, token_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('active','released','expired')),
                    UNIQUE(owner_id,idempotency_key));
                CREATE UNIQUE INDEX IF NOT EXISTS uq_active_resource_task
                    ON resource_reservations(owner_id,device_id,task_id) WHERE status='active';
                CREATE INDEX IF NOT EXISTS ix_active_resource_leases
                    ON resource_reservations(owner_id,device_id,status,expires_at);
            """)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(resource_capacity)")}
            if "source_sequence" not in columns:
                db.execute(
                    "ALTER TABLE resource_capacity ADD COLUMN source_sequence INTEGER NOT NULL DEFAULT 0"
                )

    def _with_authenticated_device(self, token, operation):
        result = self.pairing_service.with_authenticated_device(
            token, lambda device: (True, operation(device))
        )
        if result is None:
            raise PermissionError("invalid_device_credential")
        return result[1]

    def _clock_now(self):
        value = self.clock()
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("clock_must_return_timezone_aware_datetime")
        return value

    @contextmanager
    def _db(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        try:
            yield db
            if db.in_transaction:
                db.commit()
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def _id(value: object, label: str) -> str:
        if not isinstance(value, str) or not _ID.fullmatch(value):
            raise ValueError("invalid_" + label)
        return value

    def publish_capacity(self, device_token: str, *, memory_bytes: int,
                         cpu_millicores: int, gpu_memory_bytes: int = 0,
                         source_sequence: int | None = None) -> int:
        """Publish capacity while serialized against paired-device revocation."""
        return self._with_authenticated_device(
            device_token,
            lambda device: self._publish_capacity_for_device(
                device, memory_bytes=memory_bytes, cpu_millicores=cpu_millicores,
                gpu_memory_bytes=gpu_memory_bytes, source_sequence=source_sequence,
            ),
        )

    def _publish_capacity_for_device(self, device, *, memory_bytes: int,
                                     cpu_millicores: int, gpu_memory_bytes: int,
                                     source_sequence: int | None,
                                     allow_staged_sequence: bool = False) -> int:
        for name, value in (("memory_bytes", memory_bytes),
                            ("cpu_millicores", cpu_millicores),
                            ("gpu_memory_bytes", gpu_memory_bytes)):
            if not _amount(value):
                raise ValueError("invalid_" + name)
        if source_sequence is not None and (
            type(source_sequence) is not int or not 1 <= source_sequence <= 2**63 - 1
        ):
            raise ValueError("invalid_source_sequence")
        observed = _stamp(self._clock_now())
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            watermark = db.execute(
                "SELECT source_sequence FROM resource_capacity_watermarks WHERE owner_id=? AND device_id=?",
                (device.owner_id, device.device_id),
            ).fetchone()
            current = db.execute(
                "SELECT generation,source_sequence FROM resource_capacity WHERE owner_id=? AND device_id=?",
                (device.owner_id, device.device_id),
            ).fetchone()
            latest_sequence = max(
                int(watermark["source_sequence"]) if watermark else 0,
                int(current["source_sequence"]) if current else 0,
            )
            staged_refresh = (
                allow_staged_sequence
                and source_sequence is not None
                and watermark is not None
                and source_sequence == int(watermark["source_sequence"])
                and (current is None or source_sequence > int(current["source_sequence"]))
            )
            if source_sequence is not None and (
                source_sequence < latest_sequence
                or (current is not None and source_sequence <= int(current["source_sequence"]))
                or (source_sequence == latest_sequence and not staged_refresh)
            ):
                return int(current["generation"]) if current else 0
            now_s = _stamp(self._clock_now())
            active = db.execute(
                """SELECT memory_bytes,cpu_millicores,gpu_memory_bytes
                   FROM resource_reservations
                   WHERE owner_id=? AND device_id=? AND status='active' AND expires_at>?""",
                (device.owner_id, device.device_id, now_s),
            ).fetchall()
            used = tuple(sum(int(row[index]) for row in active) for index in range(3))
            if any(used[index] > value for index, value in enumerate(
                (memory_bytes, cpu_millicores, gpu_memory_bytes)
            )):
                raise CapacityUnavailable("capacity_below_active_reservations")
            next_sequence = source_sequence if source_sequence is not None else latest_sequence + 1
            db.execute("""
                INSERT INTO resource_capacity(
                    owner_id,device_id,memory_bytes,cpu_millicores,gpu_memory_bytes,
                    observed_at,generation,next_fence,source_sequence
                ) VALUES(?,?,?,?,?,?,1,1,?)
                ON CONFLICT(owner_id,device_id) DO UPDATE SET
                  memory_bytes=excluded.memory_bytes,
                  cpu_millicores=excluded.cpu_millicores,
                  gpu_memory_bytes=excluded.gpu_memory_bytes,
                  observed_at=excluded.observed_at,
                  generation=resource_capacity.generation+1,
                  source_sequence=excluded.source_sequence
            """, (device.owner_id, device.device_id, memory_bytes,
                  cpu_millicores, gpu_memory_bytes, observed, next_sequence))
            db.execute("""
                INSERT INTO resource_capacity_watermarks(owner_id,device_id,source_sequence)
                VALUES(?,?,?)
                ON CONFLICT(owner_id,device_id) DO UPDATE SET
                    source_sequence=MAX(resource_capacity_watermarks.source_sequence,excluded.source_sequence)
            """, (device.owner_id, device.device_id, next_sequence))
            row = db.execute(
                "SELECT generation FROM resource_capacity WHERE owner_id=? AND device_id=?",
                (device.owner_id, device.device_id)).fetchone()
            return int(row["generation"])

    def advance_capacity_sequence(self, device_token: str, *, source_sequence: int) -> None:
        """Advance heartbeat freshness under the paired-device revocation lock."""
        return self.pairing_service.with_authenticated_device(
            device_token,
            lambda device: self._advance_capacity_sequence_for_device(
                device, source_sequence=source_sequence
            ),
        )

    def _advance_capacity_sequence_for_device(self, device, *, source_sequence: int) -> None:
        if type(source_sequence) is not int or not 1 <= source_sequence <= 2**63 - 1:
            raise ValueError("invalid_source_sequence")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                INSERT INTO resource_capacity_watermarks(owner_id,device_id,source_sequence)
                VALUES(?,?,?)
                ON CONFLICT(owner_id,device_id) DO UPDATE SET
                    source_sequence=MAX(resource_capacity_watermarks.source_sequence,excluded.source_sequence)
            """, (device.owner_id, device.device_id, source_sequence))

    def reserve(self, session_token: str, device_id: str, task_id: str, *,
                memory_bytes: int, cpu_millicores: int, gpu_memory_bytes: int = 0,
                idempotency_key: str, reservation_secret: str) -> ResourceReservation:
        """Reserve resources only while the target device is active and locked."""
        principal = self.auth_service.resolve_session(session_token)
        if principal is None:
            raise PermissionError("authenticated_user_session_required")
        owner_id = principal.user_id
        device_id = self._id(device_id, "device_id")
        task_id = self._id(task_id, "task_id")
        idempotency_key = self._id(idempotency_key, "idempotency_key")
        for name, value in (("memory_bytes", memory_bytes),
                            ("cpu_millicores", cpu_millicores),
                            ("gpu_memory_bytes", gpu_memory_bytes)):
            if not _amount(value):
                raise ValueError("invalid_" + name)
        if (not isinstance(reservation_secret, str) or not 32 <= len(reservation_secret) <= 256
                or not reservation_secret.isascii()):
            raise ValueError("invalid_reservation_secret")
        return self.pairing_service.with_online_device(
            owner_id, device_id,
            lambda _device: self._reserve_for_active_device(
                owner_id, device_id, task_id, memory_bytes=memory_bytes,
                cpu_millicores=cpu_millicores, gpu_memory_bytes=gpu_memory_bytes,
                idempotency_key=idempotency_key, reservation_secret=reservation_secret,
            ),
            online_window_seconds=self.online_window_seconds,
        )

    def _reserve_for_active_device(self, owner_id: str, device_id: str, task_id: str, *,
                                   memory_bytes: int, cpu_millicores: int,
                                   gpu_memory_bytes: int, idempotency_key: str,
                                   reservation_secret: str) -> ResourceReservation:
        requested = (memory_bytes, cpu_millicores, gpu_memory_bytes)
        now_dt = self._clock_now()
        now_s = _stamp(now_dt)
        now_dt = now_dt.astimezone(timezone.utc)
        expires = _stamp(now_dt + timedelta(seconds=self.lease_seconds))
        token_hash = hashlib.sha256(reservation_secret.encode("ascii")).hexdigest()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""UPDATE resource_reservations SET status='expired'
                WHERE owner_id=? AND device_id=? AND status='active' AND expires_at<=?""",
                (owner_id, device_id, now_s))
            old = db.execute("""SELECT * FROM resource_reservations
                WHERE owner_id=? AND idempotency_key=?""", (owner_id, idempotency_key)).fetchone()
            if old:
                same = (old["device_id"], old["task_id"], old["memory_bytes"],
                        old["cpu_millicores"], old["gpu_memory_bytes"]) == (
                        device_id, task_id, *requested)
                if not same:
                    raise ReservationConflict("idempotency_key_reused")
                if not hmac.compare_digest(old["token_hash"], token_hash):
                    raise ReservationConflict("reservation_secret_mismatch")
                if old["status"] != "active" or old["expires_at"] <= now_s:
                    if old["expires_at"] <= now_s:
                        # Commit expiry before raising: the surrounding context
                        # manager rolls back on exceptions, which would otherwise
                        # restore this elapsed lease to active and strand capacity.
                        db.execute(
                            """UPDATE resource_reservations SET status='expired'
                               WHERE reservation_id=? AND owner_id=? AND status='active'
                                 AND expires_at<=?""",
                            (old["reservation_id"], owner_id, now_s),
                        )
                        db.commit()
                    raise StaleReservation("idempotent_reservation_is_no_longer_active")
                return ResourceReservation(
                    old["reservation_id"], old["owner_id"], old["device_id"], old["task_id"],
                    old["memory_bytes"], old["cpu_millicores"], old["gpu_memory_bytes"],
                    old["fencing_token"], old["expires_at"], old["status"], reservation_secret)
            owner_active = db.execute(
                """SELECT COUNT(*) FROM resource_reservations
                   WHERE owner_id=? AND status='active' AND expires_at>?""",
                (owner_id, now_s),
            ).fetchone()[0]
            device_active = db.execute(
                """SELECT COUNT(*) FROM resource_reservations
                   WHERE owner_id=? AND device_id=? AND status='active' AND expires_at>?""",
                (owner_id, device_id, now_s),
            ).fetchone()[0]
            if int(owner_active) >= self.max_active_reservations_per_owner:
                raise CapacityUnavailable("owner_reservation_quota_exceeded")
            if int(device_active) >= self.max_active_reservations_per_device:
                raise CapacityUnavailable("device_reservation_quota_exceeded")
            cap = db.execute("""SELECT * FROM resource_capacity
                WHERE owner_id=? AND device_id=?""", (owner_id, device_id)).fetchone()
            if cap is None:
                raise CapacityUnavailable("capacity_not_published")
            watermark = db.execute("""
                SELECT source_sequence FROM resource_capacity_watermarks
                WHERE owner_id=? AND device_id=?
            """, (owner_id, device_id)).fetchone()
            if watermark is not None and int(watermark["source_sequence"]) > int(cap["source_sequence"]):
                raise CapacityUnavailable("capacity_snapshot_superseded")
            observed = datetime.fromisoformat(cap["observed_at"])
            age = now_dt - observed.astimezone(timezone.utc)
            if age < timedelta(0) or age > timedelta(seconds=self.capacity_max_age_seconds):
                raise CapacityUnavailable("capacity_snapshot_stale")
            # Aggregate in Python integers instead of SQLite SUM(INTEGER), which
            # raises integer overflow when many individually valid reservations
            # exceed SQLite's signed 64-bit aggregate range. Overflow must fail
            # closed as capacity exhaustion, not escape as an operational error.
            active = db.execute("""SELECT memory_bytes,cpu_millicores,gpu_memory_bytes
                FROM resource_reservations WHERE owner_id=? AND device_id=?
                AND status='active' AND expires_at>?""",
                (owner_id, device_id, now_s)).fetchall()
            used = tuple(sum(int(row[index]) for row in active) for index in range(3))
            usable_capacity = tuple(
                int(cap[key]) - int(int(cap[key]) * self.capacity_safety_margin_ratio)
                for key in ("memory_bytes", "cpu_millicores", "gpu_memory_bytes")
            )
            if any(used[i] + requested[i] > usable_capacity[i] for i in range(3)):
                raise CapacityUnavailable("insufficient_unreserved_capacity")
            fence = int(cap["next_fence"])
            db.execute("""UPDATE resource_capacity SET next_fence=next_fence+1
                WHERE owner_id=? AND device_id=?""", (owner_id, device_id))
            rid = secrets.token_hex(16)
            try:
                db.execute("""INSERT INTO resource_reservations VALUES(
                    ?,?,?,?,?,?,?,?,?,?,?,?,'active')""",
                    (rid, owner_id, device_id, task_id, idempotency_key, *requested,
                     fence, token_hash, now_s, expires))
            except sqlite3.IntegrityError as exc:
                raise ReservationConflict("active_reservation_conflict") from exc
        return ResourceReservation(rid, owner_id, device_id, task_id, *requested,
                                   fence, expires, "active", reservation_secret)

    def revoke_device_reservations(self, owner_id: str, device_id: str) -> int:
        """Invalidate every active reservation before paired-device revocation commits.

        Caller must hold the pairing service's write lock. This method only
        acquires the reservation ledger lock, preserving lock order:
        pairing database -> reservation ledger.
        """
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128:
            raise ValueError("invalid_owner")
        device_id = self._id(device_id, "device_id")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute(
                """UPDATE resource_reservations
                   SET status='released'
                   WHERE owner_id=? AND device_id=? AND status='active'""",
                (owner_id, device_id),
            )
            return int(changed.rowcount)

    def with_active_reservation(
        self, owner_id: str, device_id: str, task_id: str,
        reservation_id: str, fencing_token: int, operation,
    ):
        """Run a dependent state transition while holding the reservation fence.

        The caller must already hold the paired-device write lock (or the
        shared pairing/jobs SQLite transaction). This preserves the global
        lock order: pairing/jobs database -> reservation ledger. The callback
        runs before the ledger transaction commits, so a stale, expired,
        released, or superseded reservation cannot authorize a transition.
        """
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128:
            raise ValueError("invalid_owner")
        device_id = self._id(device_id, "device_id")
        task_id = self._id(task_id, "task_id")
        if not isinstance(reservation_id, str) or not re.fullmatch(r"[0-9a-f]{32}", reservation_id):
            raise ValueError("invalid_reservation_id")
        if type(fencing_token) is not int or fencing_token < 1:
            raise ValueError("invalid_fencing_token")
        if not callable(operation):
            raise TypeError("operation_must_be_callable")
        now = _stamp(self._clock_now())
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT reservation_id,owner_id,device_id,task_id,
                          fencing_token,expires_at,status
                   FROM resource_reservations WHERE reservation_id=?""",
                (reservation_id,),
            ).fetchone()
            if (
                row is None
                or row["owner_id"] != owner_id
                or row["device_id"] != device_id
                or row["task_id"] != task_id
                or int(row["fencing_token"]) != fencing_token
                or row["status"] != "active"
                or row["expires_at"] <= now
            ):
                raise StaleReservation("reservation_fence_not_active")
            return operation(row)

    def renew_active_reservation(
        self, owner_id: str, device_id: str, task_id: str,
        reservation_id: str, fencing_token: int, operation,
    ):
        """Renew an exact active lease while its dependent transition is pending.

        The caller must acquire the pairing/jobs write transaction first. This
        method acquires the reservation ledger second, preserving the global
        lock order. The callback runs before the ledger transaction commits;
        if it raises, the lease extension rolls back with it.
        """
        owner_id = self._id(owner_id, "owner_id")
        device_id = self._id(device_id, "device_id")
        task_id = self._id(task_id, "task_id")
        if not isinstance(reservation_id, str) or not re.fullmatch(r"[0-9a-f]{32}", reservation_id):
            raise ValueError("invalid_reservation_id")
        if type(fencing_token) is not int or fencing_token < 1:
            raise ValueError("invalid_fencing_token")
        if not callable(operation):
            raise TypeError("operation_must_be_callable")

        now_dt = self._clock_now()
        now = _stamp(now_dt)
        proposed_expiry = _stamp(
            now_dt.astimezone(timezone.utc) + timedelta(seconds=self.lease_seconds)
        )
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT reservation_id,owner_id,device_id,task_id,
                          fencing_token,expires_at,status
                   FROM resource_reservations WHERE reservation_id=?""",
                (reservation_id,),
            ).fetchone()
            if (
                row is None or row["owner_id"] != owner_id
                or row["device_id"] != device_id or row["task_id"] != task_id
                or int(row["fencing_token"]) != fencing_token
                or row["status"] != "active" or row["expires_at"] <= now
            ):
                raise StaleReservation("reservation_fence_not_active")

            # Never shorten a still-live reservation if the service clocks or
            # lease durations differ. All persisted timestamps are UTC ISO-8601.
            expiry = max(row["expires_at"], proposed_expiry)
            changed = db.execute(
                """UPDATE resource_reservations SET expires_at=?
                   WHERE reservation_id=? AND owner_id=? AND device_id=?
                     AND task_id=? AND status='active' AND fencing_token=?
                     AND expires_at>?""",
                (expiry, reservation_id, owner_id, device_id, task_id,
                 fencing_token, now),
            ).rowcount
            if changed != 1:
                raise StaleReservation("reservation_fence_not_active")
            updated = dict(row)
            updated["expires_at"] = expiry
            return operation(updated)

    def release_active_reservation(
        self, owner_id: str, device_id: str, task_id: str,
        reservation_id: str, fencing_token: int, operation,
    ):
        """Release an exact active lease with a dependent state transition.

        The caller must already hold the pairing/jobs write transaction. This
        acquires the reservation ledger lock second. Callback failure rolls
        back the release, preventing a partial dependent transition.
        """
        owner_id = self._id(owner_id, "owner_id")
        device_id = self._id(device_id, "device_id")
        task_id = self._id(task_id, "task_id")
        if not isinstance(reservation_id, str) or not re.fullmatch(r"[0-9a-f]{32}", reservation_id):
            raise ValueError("invalid_reservation_id")
        if type(fencing_token) is not int or fencing_token < 1:
            raise ValueError("invalid_fencing_token")
        if not callable(operation):
            raise TypeError("operation_must_be_callable")

        now = _stamp(self._clock_now())
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                """SELECT reservation_id,owner_id,device_id,task_id,
                          fencing_token,expires_at,status
                   FROM resource_reservations WHERE reservation_id=?""",
                (reservation_id,),
            ).fetchone()
            if (
                row is None or row["owner_id"] != owner_id
                or row["device_id"] != device_id or row["task_id"] != task_id
                or int(row["fencing_token"]) != fencing_token
            ):
                raise StaleReservation("reservation_fence_not_active")
            # A release reconciler may crash after the ledger commit but before
            # its dependent journal acknowledgement commits. Replaying the
            # exact same owner/device/task/fence is safe: invoke the dependent
            # callback again without changing the already-terminal ledger row.
            if row["status"] in {"released", "expired"}:
                return operation(dict(row))
            if row["status"] != "active" or row["expires_at"] <= now:
                raise StaleReservation("reservation_fence_not_active")
            changed = db.execute(
                """UPDATE resource_reservations SET status='released'
                   WHERE reservation_id=? AND owner_id=? AND device_id=?
                     AND task_id=? AND status='active' AND fencing_token=?
                     AND expires_at>?""",
                (reservation_id, owner_id, device_id, task_id, fencing_token, now),
            ).rowcount
            if changed != 1:
                raise StaleReservation("reservation_fence_not_active")
            return operation(dict(row))

    def expire_stale_reservations(self, *, limit: int = 1000) -> int:
        """Mark a bounded batch of expired leases terminal for crash recovery.

        Safe to call repeatedly from startup or a maintenance task. Expiry is
        decided using the service clock and never extends or resurrects a lease.
        """
        if type(limit) is not int or not 1 <= limit <= 10_000:
            raise ValueError("invalid_expiry_batch_limit")
        now = _stamp(self._clock_now())
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute(
                """UPDATE resource_reservations SET status='expired'
                   WHERE reservation_id IN (
                       SELECT reservation_id FROM resource_reservations
                       WHERE status='active' AND expires_at<=?
                       ORDER BY expires_at,reservation_id LIMIT ?
                   ) AND status='active' AND expires_at<=?""",
                (now, limit, now),
            )
            return int(changed.rowcount)

    def renew(self, device_token: str, reservation_id: str, token: str, *,
              fencing_token: int) -> str:
        return self._transition(
            device_token, reservation_id, token, fencing_token, renew=True
        )

    def release(self, device_token: str, reservation_id: str, token: str, *,
                fencing_token: int) -> bool:
        try:
            self._transition(
                device_token, reservation_id, token, fencing_token, renew=False
            )
            return True
        except StaleReservation:
            return False

    def _transition(self, device_token: str, reservation_id: str, token: str,
                    fencing_token: int, *, renew: bool):
        if renew:
            return self.pairing_service.with_authenticated_device(
                device_token,
                lambda device: self._transition_for_device(
                    device, reservation_id, token, fencing_token, renew=True
                ),
            )
        # Release uses the same active-device fence as renewal. Revocation must
        # invalidate leases before committing, so stale credentials cannot act.
        return self.pairing_service.with_authenticated_device(
            device_token,
            lambda device: self._transition_for_device(
                device, reservation_id, token, fencing_token, renew=False
            ),
        )

    def _transition_for_device(self, device, reservation_id: str, token: str,
                               fencing_token: int, *, renew: bool):
        if not isinstance(reservation_id, str) or not re.fullmatch(r"[0-9a-f]{32}", reservation_id):
            raise ValueError("invalid_reservation_id")
        if (not isinstance(token, str) or not 32 <= len(token) <= 256 or not token.isascii()):
            raise ValueError("invalid_reservation_token")
        if type(fencing_token) is not int or fencing_token < 1:
            raise ValueError("invalid_fencing_token")
        now = _stamp(self._clock_now())
        token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT owner_id, device_id, token_hash, fencing_token, status, expires_at "
                "FROM resource_reservations WHERE reservation_id=?",
                (reservation_id,),
            ).fetchone()
            if (
                row is None
                or row["owner_id"] != device.owner_id
                or row["device_id"] != device.device_id
                or not hmac.compare_digest(row["token_hash"], token_hash)
                or row["fencing_token"] != fencing_token
                or row["status"] != "active"
                or row["expires_at"] <= now
            ):
                raise StaleReservation("reservation_expired_or_not_owned")
            if renew:
                expiry = _stamp(datetime.fromisoformat(now) + timedelta(seconds=self.lease_seconds))
                sql = """UPDATE resource_reservations SET expires_at=? WHERE
                    reservation_id=? AND fencing_token=? AND status='active' AND expires_at>?"""
                args = (expiry, reservation_id, fencing_token, now)
            else:
                sql = """UPDATE resource_reservations SET status='released' WHERE
                    reservation_id=? AND fencing_token=? AND status='active' AND expires_at>?"""
                args = (reservation_id, fencing_token, now)
            if db.execute(sql, args).rowcount != 1:
                raise StaleReservation("reservation_expired_or_not_owned")
        return expiry if renew else None

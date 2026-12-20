"""SQLite-backed atomic resource reservations for paired inference devices."""
from __future__ import annotations

from dataclasses import dataclass, field
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import re
import secrets
import sqlite3
from pathlib import Path
from typing import Callable

from core.sqlite_file_security import prepare_private_sqlite_path

_ID = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}$")
_MAX = 2**60


def _stamp(value: datetime) -> str:
    if value.tzinfo is None:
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


class StaleCapacitySequence(ReservationError):
    """Raised when a device replays or reorders a previously accepted heartbeat."""


class DeviceResourceReservationService:
    """Capacity snapshots plus atomic leases; never dispatches work itself."""

    def __init__(self, database_path: str | Path, *, lease_seconds: int = 120,
                 capacity_max_age_seconds: int = 60,
                 clock: Callable[[], datetime] | None = None, pairing_service=None):
        if type(lease_seconds) is not int or not 5 <= lease_seconds <= 3600:
            raise ValueError("invalid_lease_seconds")
        if type(capacity_max_age_seconds) is not int or not 1 <= capacity_max_age_seconds <= 3600:
            raise ValueError("invalid_capacity_max_age_seconds")
        # Reservation tokens and device capacity are security-sensitive state.
        # Secure the database and its WAL/SHM parent before SQLite opens it.
        self.path = prepare_private_sqlite_path(database_path)
        self.lease_seconds = lease_seconds
        self.capacity_max_age_seconds = capacity_max_age_seconds
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._pairing_service = None
        if pairing_service is not None:
            self.bind_pairing_service(pairing_service)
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
                CREATE TABLE IF NOT EXISTS device_capacity_sequences(
                    owner_id TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    last_sequence INTEGER NOT NULL CHECK(last_sequence >= 1),
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(owner_id, device_id));
                CREATE UNIQUE INDEX IF NOT EXISTS uq_active_resource_task
                    ON resource_reservations(owner_id,device_id,task_id) WHERE status='active';
                CREATE INDEX IF NOT EXISTS ix_active_resource_leases
                    ON resource_reservations(owner_id,device_id,status,expires_at);
            """)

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

    @property
    def pairing_service(self):
        return self._pairing_service

    def bind_pairing_service(self, pairing_service) -> None:
        """Bind the canonical pairing authority for revocation-safe admission."""
        if not callable(getattr(pairing_service, "with_active_device", None)):
            raise TypeError("pairing_service_must_support_active_device_fence")
        if self._pairing_service is not None and self._pairing_service is not pairing_service:
            raise ValueError("reservation_pairing_service_already_bound")
        self._pairing_service = pairing_service

    def publish_capacity(self, owner_id: str, device_id: str, *,
                         memory_bytes: int, cpu_millicores: int,
                         gpu_memory_bytes: int = 0) -> int:
        operation = lambda: self._publish_capacity_unfenced(
            owner_id, device_id, memory_bytes=memory_bytes,
            cpu_millicores=cpu_millicores,
            gpu_memory_bytes=gpu_memory_bytes,
        )
        if self._pairing_service is None:
            return operation()
        return self._pairing_service.with_active_device(
            owner_id, device_id, operation,
        )

    def publish_authenticated_capacity(
        self, token: str, *, sequence: int, memory_bytes: int,
        cpu_millicores: int, gpu_memory_bytes: int = 0,
    ) -> int:
        """Publish capacity from an authenticated device with durable replay fencing.

        The pairing DB write lock is acquired first and held while the ledger
        atomically advances the source sequence and capacity snapshot. A
        revocation therefore serializes before or after the complete update.
        """
        if self._pairing_service is None:
            raise RuntimeError("pairing_service_required_for_authenticated_capacity")
        if type(sequence) is not int or sequence < 1:
            raise ValueError("invalid_capacity_sequence")

        def publish(device):
            return self._publish_sequenced_capacity_unfenced(
                device.owner_id, device.device_id, sequence=sequence,
                memory_bytes=memory_bytes, cpu_millicores=cpu_millicores,
                gpu_memory_bytes=gpu_memory_bytes,
            )

        result = self._pairing_service.with_authenticated_device(token, publish)
        if result is None:
            raise PermissionError("device_not_owned_or_paired")
        return result

    def _publish_sequenced_capacity_unfenced(
        self, owner_id: str, device_id: str, *, sequence: int,
        memory_bytes: int, cpu_millicores: int, gpu_memory_bytes: int = 0,
    ) -> int:
        owner_id = self._id(owner_id, "owner_id")
        device_id = self._id(device_id, "device_id")
        if type(sequence) is not int or sequence < 1:
            raise ValueError("invalid_capacity_sequence")
        for name, value in (("memory_bytes", memory_bytes),
                            ("cpu_millicores", cpu_millicores),
                            ("gpu_memory_bytes", gpu_memory_bytes)):
            if not _amount(value):
                raise ValueError("invalid_" + name)
        observed = _stamp(self.clock())
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            watermark = db.execute(
                "SELECT last_sequence FROM device_capacity_sequences WHERE owner_id=? AND device_id=?",
                (owner_id, device_id),
            ).fetchone()
            if watermark is not None and sequence <= int(watermark["last_sequence"]):
                raise StaleCapacitySequence("capacity_sequence_replayed_or_stale")
            db.execute("""
                INSERT INTO device_capacity_sequences(owner_id,device_id,last_sequence,updated_at)
                VALUES(?,?,?,?)
                ON CONFLICT(owner_id,device_id) DO UPDATE SET
                  last_sequence=excluded.last_sequence,
                  updated_at=excluded.updated_at
            """, (owner_id, device_id, sequence, observed))
            db.execute("""
                INSERT INTO resource_capacity VALUES(?,?,?,?,?,?,1,1)
                ON CONFLICT(owner_id,device_id) DO UPDATE SET
                  memory_bytes=excluded.memory_bytes,
                  cpu_millicores=excluded.cpu_millicores,
                  gpu_memory_bytes=excluded.gpu_memory_bytes,
                  observed_at=excluded.observed_at,
                  generation=resource_capacity.generation+1
            """, (owner_id, device_id, memory_bytes, cpu_millicores,
                  gpu_memory_bytes, observed))
            return int(db.execute(
                "SELECT generation FROM resource_capacity WHERE owner_id=? AND device_id=?",
                (owner_id, device_id),
            ).fetchone()[0])

    def capacity_sequence(self, owner_id: str, device_id: str) -> int | None:
        """Return the persisted high-water mark for diagnostics and recovery tests."""
        owner_id = self._id(owner_id, "owner_id")
        device_id = self._id(device_id, "device_id")
        with self._db() as db:
            row = db.execute(
                "SELECT last_sequence FROM device_capacity_sequences WHERE owner_id=? AND device_id=?",
                (owner_id, device_id),
            ).fetchone()
        return int(row["last_sequence"]) if row is not None else None

    def _publish_capacity_unfenced(self, owner_id: str, device_id: str, *,
                                   memory_bytes: int, cpu_millicores: int,
                                   gpu_memory_bytes: int = 0) -> int:
        owner_id = self._id(owner_id, "owner_id")
        device_id = self._id(device_id, "device_id")
        for name, value in (("memory_bytes", memory_bytes),
                            ("cpu_millicores", cpu_millicores),
                            ("gpu_memory_bytes", gpu_memory_bytes)):
            if not _amount(value):
                raise ValueError("invalid_" + name)
        observed = _stamp(self.clock())
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                INSERT INTO resource_capacity VALUES(?,?,?,?,?,?,1,1)
                ON CONFLICT(owner_id,device_id) DO UPDATE SET
                  memory_bytes=excluded.memory_bytes,
                  cpu_millicores=excluded.cpu_millicores,
                  gpu_memory_bytes=excluded.gpu_memory_bytes,
                  observed_at=excluded.observed_at,
                  generation=resource_capacity.generation+1
            """, (owner_id,device_id,memory_bytes,cpu_millicores,gpu_memory_bytes,observed))
            return int(db.execute(
                "SELECT generation FROM resource_capacity WHERE owner_id=? AND device_id=?",
                (owner_id,device_id)).fetchone()[0])

    def reserve(self, owner_id: str, device_id: str, task_id: str, *,
                memory_bytes: int, cpu_millicores: int, gpu_memory_bytes: int = 0,
                idempotency_key: str,
                reservation_secret: str | None = None) -> ResourceReservation:
        """Create a reservation with optional secret-bound lost-response retry.

        Recovery callers must generate a fresh high-entropy URL-safe secret,
        e.g. secrets.token_urlsafe(32), and retain it securely for retries.
        Only its SHA-256 digest is stored. The exact secret is required to
        recover the original active lease; metadata lookup never reveals it.
        """
        operation = lambda: self._reserve_unfenced(
            owner_id, device_id, task_id, memory_bytes=memory_bytes,
            cpu_millicores=cpu_millicores,
            gpu_memory_bytes=gpu_memory_bytes,
            idempotency_key=idempotency_key,
            reservation_secret=reservation_secret,
        )
        if self._pairing_service is None:
            return operation()
        return self._pairing_service.with_active_device(
            owner_id, device_id, operation,
        )

    def _reserve_unfenced(self, owner_id: str, device_id: str, task_id: str, *,
                          memory_bytes: int, cpu_millicores: int,
                          gpu_memory_bytes: int = 0,
                          idempotency_key: str,
                          reservation_secret: str | None = None) -> ResourceReservation:
        owner_id = self._id(owner_id, "owner_id")
        device_id = self._id(device_id, "device_id")
        task_id = self._id(task_id, "task_id")
        idempotency_key = self._id(idempotency_key, "idempotency_key")
        for name, value in (("memory_bytes", memory_bytes),
                            ("cpu_millicores", cpu_millicores),
                            ("gpu_memory_bytes", gpu_memory_bytes)):
            if not _amount(value):
                raise ValueError("invalid_" + name)
        if reservation_secret is not None and (
            not isinstance(reservation_secret, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]{40,128}", reservation_secret)
        ):
            raise ValueError("invalid_reservation_secret")
        requested = (memory_bytes,cpu_millicores,gpu_memory_bytes)
        now_dt = self.clock()
        now_s = _stamp(now_dt)
        now_dt = now_dt.astimezone(timezone.utc)
        expires = _stamp(now_dt + timedelta(seconds=self.lease_seconds))
        token = reservation_secret or secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""UPDATE resource_reservations SET status='expired'
                WHERE owner_id=? AND device_id=? AND status='active' AND expires_at<=?""",
                (owner_id,device_id,now_s))
            old = db.execute("SELECT * FROM resource_reservations WHERE owner_id=? AND idempotency_key=?",
                             (owner_id,idempotency_key)).fetchone()
            if old:
                same = (old["device_id"],old["task_id"],old["memory_bytes"],
                        old["cpu_millicores"],old["gpu_memory_bytes"]) == (
                        device_id,task_id,*requested)
                if not same:
                    raise ReservationConflict("idempotency_key_reused")
                if reservation_secret is None or not hmac.compare_digest(
                    str(old["token_hash"]), token_hash,
                ):
                    raise ReservationConflict("reservation_already_exists; recovery_secret_required")
                if old["status"] != "active" or old["expires_at"] <= now_s:
                    raise ReservationConflict("reservation_not_active")
                return ResourceReservation(
                    old["reservation_id"], old["owner_id"], old["device_id"],
                    old["task_id"], int(old["memory_bytes"]),
                    int(old["cpu_millicores"]), int(old["gpu_memory_bytes"]),
                    int(old["fencing_token"]), old["expires_at"], old["status"], token,
                )
            cap = db.execute("SELECT * FROM resource_capacity WHERE owner_id=? AND device_id=?",
                             (owner_id,device_id)).fetchone()
            if cap is None:
                raise CapacityUnavailable("capacity_not_published")
            observed = datetime.fromisoformat(cap["observed_at"]).astimezone(timezone.utc)
            snapshot_age = now_dt - observed
            # A future-dated snapshot is also untrusted: clock skew must never
            # make stale device capacity appear fresh.
            if snapshot_age < timedelta(0) or snapshot_age > timedelta(seconds=self.capacity_max_age_seconds):
                raise CapacityUnavailable("capacity_snapshot_stale")
            used = db.execute("""SELECT COALESCE(SUM(memory_bytes),0),
                COALESCE(SUM(cpu_millicores),0),COALESCE(SUM(gpu_memory_bytes),0)
                FROM resource_reservations WHERE owner_id=? AND device_id=?
                AND status='active' AND expires_at>?""", (owner_id,device_id,now_s)).fetchone()
            if any(used[i] + requested[i] > cap[k] for i,k in enumerate(
                    ("memory_bytes","cpu_millicores","gpu_memory_bytes"))):
                raise CapacityUnavailable("insufficient_unreserved_capacity")
            fence = int(cap["next_fence"])
            db.execute("UPDATE resource_capacity SET next_fence=next_fence+1 WHERE owner_id=? AND device_id=?",
                       (owner_id,device_id))
            rid = secrets.token_hex(16)
            try:
                db.execute("""INSERT INTO resource_reservations VALUES(?,?,?,?,?,?,?,?,?,?,?,?,'active')""",
                    (rid,owner_id,device_id,task_id,idempotency_key,*requested,fence,token_hash,now_s,expires))
            except sqlite3.IntegrityError as exc:
                raise ReservationConflict("active_reservation_conflict") from exc
        return ResourceReservation(rid,owner_id,device_id,task_id,*requested,fence,expires,"active",token)

    def get_reservation_by_id(self, owner_id: str, reservation_id: str) -> dict | None:
        """Return owner-scoped reservation metadata without its secret material."""
        owner_id = self._id(owner_id, "owner_id")
        if not isinstance(reservation_id, str) or not re.fullmatch(r"[0-9a-f]{32}", reservation_id):
            raise ValueError("invalid_reservation_id")
        with self._db() as db:
            row = db.execute(
                """SELECT reservation_id,owner_id,device_id,task_id,idempotency_key,
                          memory_bytes,cpu_millicores,gpu_memory_bytes,
                          fencing_token,expires_at,status
                   FROM resource_reservations
                   WHERE owner_id=? AND reservation_id=?""",
                (owner_id, reservation_id),
            ).fetchone()
        return dict(row) if row is not None else None

    def get_reservation_by_idempotency_key(
        self, owner_id: str, idempotency_key: str,
    ) -> dict | None:
        """Return non-secret metadata for an owner-scoped saga retry/recovery."""
        owner_id = self._id(owner_id, "owner_id")
        idempotency_key = self._id(idempotency_key, "idempotency_key")
        with self._db() as db:
            row = db.execute(
                """SELECT reservation_id,owner_id,device_id,task_id,idempotency_key,
                          memory_bytes,cpu_millicores,gpu_memory_bytes,
                          fencing_token,expires_at,status
                   FROM resource_reservations
                   WHERE owner_id=? AND idempotency_key=?""",
                (owner_id, idempotency_key),
            ).fetchone()
        return dict(row) if row is not None else None

    def with_active_reservation(
        self, owner_id: str, device_id: str, task_id: str,
        reservation_id: str, fencing_token: int, operation,
    ):
        """Run a dependent transition while holding the exact reservation fence.

        Callers must acquire the shared pairing/jobs database write transaction
        first. This method then acquires the reservation ledger write lock,
        preserving the global lock order: pairing/jobs DB -> reservation DB.
        The callback executes before the ledger transaction commits, so a
        released, expired, superseded, or mismatched lease cannot authorize
        the dependent state transition.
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
        now = _stamp(self.clock())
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
        """Renew an exact active lease and commit its dependent job transition."""
        owner_id = self._id(owner_id, "owner_id")
        device_id = self._id(device_id, "device_id")
        task_id = self._id(task_id, "task_id")
        if not isinstance(reservation_id, str) or not re.fullmatch(r"[0-9a-f]{32}", reservation_id):
            raise ValueError("invalid_reservation_id")
        if type(fencing_token) is not int or fencing_token < 1:
            raise ValueError("invalid_fencing_token")
        if not callable(operation):
            raise TypeError("operation_must_be_callable")
        now_dt = self.clock()
        now = _stamp(now_dt)
        expires = _stamp(now_dt.astimezone(timezone.utc) + timedelta(seconds=self.lease_seconds))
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
            changed = db.execute(
                "UPDATE resource_reservations SET expires_at=? "
                "WHERE reservation_id=? AND status='active' AND fencing_token=? AND expires_at>?",
                (expires, reservation_id, fencing_token, now),
            ).rowcount
            if changed != 1:
                raise StaleReservation("reservation_fence_not_active")
            return operation(row)

    def release_active_reservation(
        self, owner_id: str, device_id: str, task_id: str,
        reservation_id: str, fencing_token: int, operation,
    ):
        """Release an exact active lease and commit a dependent DB transition.

        The caller must already hold the shared pairing/jobs DB write lock.
        This acquires the ledger lock second; callback failure rolls back the
        release so a caller can never commit a job transition without it.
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
        now = _stamp(self.clock())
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
            changed = db.execute(
                "UPDATE resource_reservations SET status='released' "
                "WHERE reservation_id=? AND status='active' AND fencing_token=?",
                (reservation_id, fencing_token),
            ).rowcount
            if changed != 1:
                raise StaleReservation("reservation_fence_not_active")
            return operation(row)

    def revoke_device_reservations(self, owner_id: str, device_id: str) -> int:
        """Idempotently release every active reservation owned by a revoked device.

        This is the reservation-ledger compensation step for the durable device
        revocation journal. Call it only after the pairing service has persisted
        the pending revocation intent. Reconciliation may safely call it again
        after a crash because already released rows are left unchanged.
        """
        owner_id = self._id(owner_id, "owner_id")
        device_id = self._id(device_id, "device_id")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            changed = db.execute("""
                UPDATE resource_reservations
                SET status='released'
                WHERE owner_id=? AND device_id=? AND status='active'
            """, (owner_id, device_id)).rowcount
            return int(changed)

    def renew(self, reservation_id: str, token: str, *, fencing_token: int) -> str:
        return self._transition(reservation_id,token,fencing_token,renew=True)

    def release(self, reservation_id: str, token: str, *, fencing_token: int) -> bool:
        try:
            self._transition(reservation_id,token,fencing_token,renew=False)
            return True
        except StaleReservation:
            return False

    def _transition(self, reservation_id: str, token: str, fencing_token: int, *, renew: bool):
        if not isinstance(reservation_id,str) or not re.fullmatch(r"[0-9a-f]{32}",reservation_id):
            raise ValueError("invalid_reservation_id")
        if not isinstance(token,str) or not 20 <= len(token) <= 256:
            raise ValueError("invalid_reservation_token")
        if type(fencing_token) is not int or fencing_token < 1:
            raise ValueError("invalid_fencing_token")
        now = _stamp(self.clock())
        try:
            token_bytes = token.encode("ascii")
        except UnicodeEncodeError as exc:
            raise ValueError("invalid_reservation_token") from exc
        token_hash = hashlib.sha256(token_bytes).hexdigest()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if renew:
                expiry = _stamp(datetime.fromisoformat(now) + timedelta(seconds=self.lease_seconds))
                sql = """UPDATE resource_reservations SET expires_at=? WHERE
                    reservation_id=? AND token_hash=? AND fencing_token=?
                    AND status='active' AND expires_at>?"""
                args = (expiry,reservation_id,token_hash,fencing_token,now)
            else:
                sql = """UPDATE resource_reservations SET status='released' WHERE
                    reservation_id=? AND token_hash=? AND fencing_token=?
                    AND status='active' AND expires_at>?"""
                args = (reservation_id,token_hash,fencing_token,now)
            changed = db.execute(sql,args).rowcount
            if changed != 1:
                raise StaleReservation("reservation_expired_or_not_owned")
        return expiry if renew else None

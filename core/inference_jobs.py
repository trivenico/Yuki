"""Persistent, owner-scoped inference jobs with optional authenticated payload encryption."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import uuid
from pathlib import Path
from core.device_pairing import DevicePairingService
from core.device_resource_reservations import DeviceResourceReservationService, StaleReservation
from core.sqlite_file_security import prepare_private_sqlite_path

_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,119}$")
_DEVICE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _now():
    return datetime.now(timezone.utc)


def _stamp(value):
    return value.astimezone(timezone.utc).isoformat()


@dataclass(frozen=True)
class InferenceJob:
    job_id: str
    owner_id: str
    model_id: str
    device_id: str
    status: str
    input_text: str | None = field(repr=False)
    result_text: str | None = field(repr=False)
    error_code: str | None
    created_at: str
    updated_at: str
    lease_expires_at: str | None
    reservation_id: str | None = None
    reservation_fencing_token: int | None = None
    lease_token: str | None = field(default=None, repr=False, compare=False)

    def public_dict(self):
        value = asdict(self)
        value.pop("input_text")
        value.pop("lease_token", None)
        return value


class InferenceJobService:
    """SQLite job queue; encrypted mode keeps prompt/result plaintext out of the DB."""

    MAX_ATTEMPTS = 5

    def __init__(self, database_path, pairing, *, lease_seconds=120,
                 max_jobs_per_owner=1000, cipher=None, clock=None,
                 reservation_service=None):
        if not isinstance(pairing, DevicePairingService):
            raise TypeError("pairing must be a DevicePairingService")
        if type(lease_seconds) is not int or not 15 <= lease_seconds <= 3600:
            raise ValueError("invalid_lease_seconds")
        if type(max_jobs_per_owner) is not int or not 1 <= max_jobs_per_owner <= 100000:
            raise ValueError("invalid_max_jobs_per_owner")
        if cipher is not None and not all(callable(getattr(cipher, name, None))
                                          for name in ("encrypt", "decrypt")):
            raise TypeError("cipher must implement authenticated encrypt/decrypt")
        if clock is not None and not callable(clock):
            raise TypeError("clock must be callable")
        self._clock = clock or _now
        self.database_path = prepare_private_sqlite_path(database_path)
        self.pairing = pairing
        self.lease_seconds = lease_seconds
        self.max_jobs_per_owner = max_jobs_per_owner
        self._cipher = cipher
        if reservation_service is not None and not isinstance(
            reservation_service, DeviceResourceReservationService
        ):
            raise TypeError("reservation_service must be a DeviceResourceReservationService")
        if reservation_service is not None:
            # Reservation admission must share the same active-device fence;
            # otherwise revocation could race the separate-ledger reserve.
            reservation_service.bind_pairing_service(pairing)
        self.reservation_service = reservation_service
        if Path(self.database_path).resolve() != Path(pairing.database_path).expanduser().resolve():
            raise ValueError("inference_jobs_and_device_pairing_must_share_database")
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS inference_jobs(
                job_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, model_id TEXT NOT NULL,
                device_id TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('queued','running','succeeded','failed','cancelled')),
                input_text TEXT NOT NULL, result_text TEXT, error_code TEXT,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                lease_expires_at TEXT, lease_token_hash TEXT)""")
            columns = {row[1] for row in db.execute("PRAGMA table_info(inference_jobs)")}
            migrations = (
                ("lease_token_hash", "TEXT"),
                ("reservation_id", "TEXT"),
                ("reservation_fencing_token", "INTEGER"),
                ("attempt_count", "INTEGER NOT NULL DEFAULT 0"),
                ("input_key_id", "TEXT"), ("input_ciphertext", "BLOB"),
                ("result_key_id", "TEXT"), ("result_ciphertext", "BLOB"),
            )
            for name, declaration in migrations:
                if name not in columns:
                    db.execute(f"ALTER TABLE inference_jobs ADD COLUMN {name} {declaration}")
            if self._cipher is not None:
                self._migrate_plaintext_rows(db)
            db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_owner ON inference_jobs(owner_id,created_at)")
            db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_device_state ON inference_jobs(device_id,status,created_at)")
            db.execute("""CREATE TABLE IF NOT EXISTS inference_reservation_operations(
                operation_id TEXT PRIMARY KEY,
                owner_id TEXT NOT NULL,
                device_id TEXT NOT NULL,
                job_id TEXT NOT NULL,
                reservation_id TEXT NOT NULL,
                fencing_token INTEGER NOT NULL CHECK(fencing_token > 0),
                status TEXT NOT NULL CHECK(status IN ('pending','completed','blocked')),
                last_error_code TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_reservation_operations_pending
                ON inference_reservation_operations(owner_id,status,created_at)""")
            db.execute("""CREATE TABLE IF NOT EXISTS inference_reservation_intents(
                operation_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL, device_id TEXT NOT NULL,
                job_id TEXT NOT NULL UNIQUE, idempotency_key TEXT NOT NULL,
                memory_bytes INTEGER NOT NULL, cpu_millicores INTEGER NOT NULL,
                gpu_memory_bytes INTEGER NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('pending','completed','blocked')),
                reservation_id TEXT, fencing_token INTEGER, last_error_code TEXT,
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                UNIQUE(owner_id,idempotency_key)
            )""")
            db.execute("""CREATE INDEX IF NOT EXISTS idx_reservation_intents_pending
                ON inference_reservation_intents(status,created_at)""")

    @property
    def encryption_enabled(self):
        return self._cipher is not None

    def _now(self):
        """Return a validated UTC instant from the injected clock."""
        value = self._clock()
        if (not isinstance(value, datetime) or value.tzinfo is None
                or value.utcoffset() is None):
            raise ValueError("inference_clock_must_return_timezone_aware_datetime")
        return value.astimezone(timezone.utc)

    @staticmethod
    def _aad(job_id, owner_id, field_name):
        return json.dumps([1, job_id, owner_id, field_name],
                          separators=(",", ":")).encode("utf-8")

    def _encrypt_text(self, job_id, owner_id, field_name, value):
        if value is None:
            return None, None
        key_id, ciphertext = self._cipher.encrypt(
            value.encode("utf-8"),
            associated_data=self._aad(job_id, owner_id, field_name),
        )
        if (not isinstance(key_id, str) or not key_id or len(key_id) > 128
                or not isinstance(ciphertext, bytes) or len(ciphertext) < 29):
            raise ValueError("invalid_inference_ciphertext")
        return key_id, sqlite3.Binary(ciphertext)

    def _decrypt_text(self, row, field_name):
        key_id = row[field_name + "_key_id"]
        ciphertext = row[field_name + "_ciphertext"]
        legacy = row["input_text" if field_name == "input" else "result_text"]
        if ciphertext is None:
            if legacy is None:
                return None
            if self._cipher is not None:
                raise ValueError("unencrypted_inference_payload")
            return legacy
        if self._cipher is None or not key_id:
            raise ValueError("inference_decryption_key_unavailable")
        try:
            plaintext = self._cipher.decrypt(
                key_id, bytes(ciphertext),
                associated_data=self._aad(row["job_id"], row["owner_id"], field_name),
            )
            return plaintext.decode("utf-8")
        except Exception:
            raise ValueError("inference_payload_decryption_failed") from None

    def _migrate_plaintext_rows(self, db):
        rows = db.execute("""SELECT * FROM inference_jobs
            WHERE input_ciphertext IS NULL
               OR (result_text IS NOT NULL AND result_ciphertext IS NULL)""").fetchall()
        for row in rows:
            input_key, input_cipher = row["input_key_id"], row["input_ciphertext"]
            result_key, result_cipher = row["result_key_id"], row["result_ciphertext"]
            if input_cipher is None:
                input_key, input_cipher = self._encrypt_text(
                    row["job_id"], row["owner_id"], "input", row["input_text"])
            if row["result_text"] is not None and result_cipher is None:
                result_key, result_cipher = self._encrypt_text(
                    row["job_id"], row["owner_id"], "result", row["result_text"])
            db.execute("""UPDATE inference_jobs SET input_text='', result_text=NULL,
                input_key_id=?, input_ciphertext=?, result_key_id=?, result_ciphertext=?
                WHERE job_id=?""",
                (input_key, input_cipher, result_key, result_cipher, row["job_id"]))

    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=5000")
        return _Connection(db)

    def _job(self, row, *, lease_token=None):
        if row is None:
            return None
        values = dict(row)
        values["input_text"] = self._decrypt_text(row, "input")
        values["result_text"] = self._decrypt_text(row, "result")
        for name in ("lease_token_hash", "attempt_count", "input_key_id",
                     "input_ciphertext", "result_key_id", "result_ciphertext"):
            values.pop(name, None)
        values["lease_token"] = lease_token
        return InferenceJob(**values)

    def create_job(self, owner_id, *, model_id, device_id, input_text):
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128:
            raise ValueError("invalid_owner")
        if not isinstance(model_id, str) or not _MODEL.fullmatch(model_id):
            raise ValueError("invalid_model_id")
        if not isinstance(device_id, str) or not _DEVICE.fullmatch(device_id):
            raise ValueError("invalid_device_id")
        if not isinstance(input_text, str) or not input_text.strip() or len(input_text.encode()) > 64000:
            raise ValueError("invalid_input")
        now = self._now()
        stamp = _stamp(now)
        job_id = uuid.uuid4().hex
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self.pairing.owns_active_device_in_transaction(db, owner_id, device_id):
                raise PermissionError("device_not_owned_or_paired")
            count = db.execute("""SELECT COUNT(*) FROM inference_jobs
                WHERE owner_id=? AND status IN ('queued','running')""", (owner_id,)).fetchone()[0]
            if count >= self.max_jobs_per_owner:
                raise ValueError("owner_job_limit_reached")
            input_key, input_cipher = (self._encrypt_text(job_id, owner_id, "input", input_text)
                                       if self._cipher is not None else (None, None))
            stored_input = "" if self._cipher is not None else input_text
            db.execute("""INSERT INTO inference_jobs(
                job_id,owner_id,model_id,device_id,status,input_text,result_text,error_code,
                created_at,updated_at,lease_expires_at,lease_token_hash,input_key_id,input_ciphertext
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL,?,?)""",
                (job_id, owner_id, model_id, device_id, "queued", stored_input, None,
                 None, stamp, stamp, None, input_key, input_cipher))
            row = db.execute("SELECT * FROM inference_jobs WHERE job_id=?", (job_id,)).fetchone()
        return self._job(row)

    def create_reserved_job(self, owner_id, *, model_id, device_id, input_text,
                           memory_bytes, cpu_millicores, gpu_memory_bytes=0,
                           idempotency_key):
        """Persist the job and reserve intent before touching the separate ledger."""
        if self.reservation_service is None:
            raise RuntimeError("reservation_service_required")
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128:
            raise ValueError("invalid_owner")
        if not isinstance(model_id, str) or not _MODEL.fullmatch(model_id):
            raise ValueError("invalid_model_id")
        if not isinstance(device_id, str) or not _DEVICE.fullmatch(device_id):
            raise ValueError("invalid_device_id")
        if not isinstance(input_text, str) or not input_text.strip() or len(input_text.encode()) > 64000:
            raise ValueError("invalid_input")
        if not isinstance(idempotency_key, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", idempotency_key):
            raise ValueError("invalid_idempotency_key")
        for name, amount in (("memory_bytes", memory_bytes),
                             ("cpu_millicores", cpu_millicores),
                             ("gpu_memory_bytes", gpu_memory_bytes)):
            if type(amount) is not int or not 0 <= amount <= 2**60:
                raise ValueError("invalid_" + name)
        stamp = _stamp(self._now())
        job_id = uuid.uuid4().hex
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not self.pairing.owns_active_device_in_transaction(db, owner_id, device_id):
                raise PermissionError("device_not_owned_or_paired")
            existing = db.execute(
                "SELECT * FROM inference_reservation_intents WHERE owner_id=? AND idempotency_key=?",
                (owner_id, idempotency_key),
            ).fetchone()
            if existing is not None:
                existing_job = db.execute(
                    "SELECT * FROM inference_jobs WHERE owner_id=? AND job_id=?",
                    (owner_id, existing["job_id"]),
                ).fetchone()
                existing_value = self._job(existing_job) if existing_job is not None else None
                if (existing_job is None or existing_job["device_id"] != device_id
                        or existing_job["model_id"] != model_id
                        or existing_value.input_text != input_text
                        or int(existing["memory_bytes"]) != memory_bytes
                        or int(existing["cpu_millicores"]) != cpu_millicores
                        or int(existing["gpu_memory_bytes"]) != gpu_memory_bytes):
                    raise ValueError("idempotency_key_reused")
                return existing_value
            count = db.execute("""SELECT COUNT(*) FROM inference_jobs
                WHERE owner_id=? AND status IN ('queued','running')""", (owner_id,)).fetchone()[0]
            if count >= self.max_jobs_per_owner:
                raise ValueError("owner_job_limit_reached")
            input_key, input_cipher = (self._encrypt_text(job_id, owner_id, "input", input_text)
                                       if self._cipher is not None else (None, None))
            stored_input = "" if self._cipher is not None else input_text
            db.execute("""INSERT INTO inference_jobs(
                job_id,owner_id,model_id,device_id,status,input_text,result_text,error_code,
                created_at,updated_at,lease_expires_at,lease_token_hash,input_key_id,input_ciphertext
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,NULL,?,?)""",
                (job_id, owner_id, model_id, device_id, "queued", stored_input, None,
                 None, stamp, stamp, None, input_key, input_cipher))
            db.execute("""INSERT INTO inference_reservation_intents(
                operation_id,owner_id,device_id,job_id,idempotency_key,
                memory_bytes,cpu_millicores,gpu_memory_bytes,status,
                reservation_id,fencing_token,last_error_code,created_at,updated_at
            ) VALUES(?,?,?,?,?,?,?,?,'pending',NULL,NULL,NULL,?,?)""",
                ("reserve:"+job_id, owner_id, device_id, job_id, idempotency_key,
                 memory_bytes, cpu_millicores, gpu_memory_bytes, stamp, stamp))
            row = db.execute("SELECT * FROM inference_jobs WHERE job_id=?", (job_id,)).fetchone()
        self.reconcile_pending_reservation_intents(limit=1)
        return self.get_job(owner_id, job_id) or self._job(row)

    def reconcile_pending_reservation_intents(self, *, limit=100, device_id=None):
        """Recover reserve-before-bind intents; bounded and safe to repeat."""
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("invalid_limit")
        if self.reservation_service is None:
            return 0
        if device_id is not None and (not isinstance(device_id, str) or not _DEVICE.fullmatch(device_id)):
            raise ValueError("invalid_device_id")
        with self._connect() as db:
            if device_id is None:
                intents = db.execute("""SELECT * FROM inference_reservation_intents
                    WHERE status='pending' ORDER BY created_at LIMIT ?""", (limit,)).fetchall()
            else:
                intents = db.execute("""SELECT * FROM inference_reservation_intents
                    WHERE status='pending' AND device_id=?
                    ORDER BY created_at LIMIT ?""", (device_id, limit)).fetchall()
        completed = 0
        for intent in intents:
            try:
                # A cancellation may commit while the reserve intent is still
                # pending. Do not create fresh capacity for a terminal job.
                with self._connect() as state_db:
                    current_job = state_db.execute(
                        "SELECT status FROM inference_jobs WHERE owner_id=? AND job_id=?",
                        (intent["owner_id"], intent["job_id"]),
                    ).fetchone()
                if current_job is None:
                    self._set_reservation_intent_status(
                        intent["operation_id"], "blocked", "job_missing")
                    continue
                terminal_before_reserve = current_job["status"] in ("cancelled", "failed", "succeeded")
                metadata = self.reservation_service.get_reservation_by_idempotency_key(
                    intent["owner_id"], intent["idempotency_key"])
                if metadata is None and terminal_before_reserve:
                    self._set_reservation_intent_status(
                        intent["operation_id"], "completed", None)
                    completed += 1
                    continue
                if metadata is None:
                    try:
                        self.reservation_service.reserve(
                            intent["owner_id"], intent["device_id"], intent["job_id"],
                            memory_bytes=int(intent["memory_bytes"]),
                            cpu_millicores=int(intent["cpu_millicores"]),
                            gpu_memory_bytes=int(intent["gpu_memory_bytes"]),
                            idempotency_key=intent["idempotency_key"])
                    except Exception:
                        metadata = self.reservation_service.get_reservation_by_idempotency_key(
                            intent["owner_id"], intent["idempotency_key"])
                        if metadata is None:
                            continue
                    else:
                        metadata = self.reservation_service.get_reservation_by_idempotency_key(
                            intent["owner_id"], intent["idempotency_key"])
                if (metadata is None or metadata["device_id"] != intent["device_id"]
                        or metadata["task_id"] != intent["job_id"]
                        or int(metadata["memory_bytes"]) != int(intent["memory_bytes"])
                        or int(metadata["cpu_millicores"]) != int(intent["cpu_millicores"])
                        or int(metadata["gpu_memory_bytes"]) != int(intent["gpu_memory_bytes"])):
                    self._set_reservation_intent_status(
                        intent["operation_id"], "blocked", "reservation_identity_mismatch")
                    continue
                now = self._now()
                with self._connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    job = db.execute("""SELECT * FROM inference_jobs
                        WHERE owner_id=? AND job_id=?""",
                        (intent["owner_id"], intent["job_id"])).fetchone()
                    if job is None:
                        self._set_reservation_intent_status(intent["operation_id"], "blocked", "job_missing", db=db)
                        continue
                    if job["status"] in ("cancelled", "failed", "succeeded"):
                        if metadata["status"] == "active" and datetime.fromisoformat(metadata["expires_at"]) > now:
                            self.reservation_service.release_active_reservation(
                                intent["owner_id"], intent["device_id"], intent["job_id"],
                                metadata["reservation_id"], int(metadata["fencing_token"]),
                                lambda _reservation: True)
                        self._set_reservation_intent_status(intent["operation_id"], "completed", None, db=db)
                    elif (metadata["status"] == "active"
                          and datetime.fromisoformat(metadata["expires_at"]) > now
                          and job["reservation_id"] is None):
                        def bind(_reservation):
                            changed = db.execute("""UPDATE inference_jobs SET
                                reservation_id=?,reservation_fencing_token=?,updated_at=?
                                WHERE owner_id=? AND job_id=? AND status='queued'
                                  AND reservation_id IS NULL""",
                                (metadata["reservation_id"], int(metadata["fencing_token"]),
                                 _stamp(now), intent["owner_id"], intent["job_id"])).rowcount
                            if changed != 1:
                                raise ValueError("job_not_bindable")
                        self.reservation_service.with_active_reservation(
                            intent["owner_id"], intent["device_id"], intent["job_id"],
                            metadata["reservation_id"], int(metadata["fencing_token"]), bind)
                        self._set_reservation_intent_status(
                            intent["operation_id"], "completed", None,
                            reservation_id=metadata["reservation_id"],
                            fencing_token=int(metadata["fencing_token"]), db=db)
                    elif (job["reservation_id"] == metadata["reservation_id"]
                          and int(job["reservation_fencing_token"] or 0) == int(metadata["fencing_token"])):
                        self._set_reservation_intent_status(
                            intent["operation_id"], "completed", None,
                            reservation_id=metadata["reservation_id"],
                            fencing_token=int(metadata["fencing_token"]), db=db)
                    else:
                        self._set_reservation_intent_status(
                            intent["operation_id"], "blocked", "reservation_not_active_or_binding_conflict", db=db)
                completed += 1
            except Exception:
                continue
        return completed

    def _set_reservation_intent_status(self, operation_id, status, error_code,
                                       *, reservation_id=None, fencing_token=None, db=None):
        def update(connection):
            connection.execute("""UPDATE inference_reservation_intents SET status=?,
                last_error_code=?,reservation_id=COALESCE(?,reservation_id),
                fencing_token=COALESCE(?,fencing_token),updated_at=?
                WHERE operation_id=? AND status='pending'""",
                (status, error_code, reservation_id, fencing_token,
                 _stamp(self._now()), operation_id))
        if db is not None:
            update(db)
        else:
            with self._connect() as connection:
                update(connection)

    def bind_reservation(self, owner_id, job_id, *, reservation_id, fencing_token):
        """Bind a queued job to an exact active owner/device/task reservation."""
        if self.reservation_service is None:
            raise RuntimeError("reservation_service_required")
        if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ValueError("invalid_job_id")
        stamp = _stamp(self._now())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM inference_jobs WHERE owner_id=? AND job_id=?",
                (owner_id, job_id),
            ).fetchone()
            if row is None:
                raise LookupError("job_not_found")
            if row["status"] != "queued":
                raise ValueError("job_not_bindable")
            if not self.pairing.owns_active_device_in_transaction(
                db, owner_id, row["device_id"],
            ):
                raise PermissionError("device_not_owned_or_paired")
            if row["reservation_id"] is not None:
                # Retrying a bind after a lost response must be safe. Only the
                # exact same reservation generation is idempotent, and it must
                # still be active under the ledger's transaction fence.
                if (row["reservation_id"] != reservation_id
                        or row["reservation_fencing_token"] is None
                        or int(row["reservation_fencing_token"]) != fencing_token):
                    raise ValueError("job_reservation_binding_conflict")
                bound = self.reservation_service.with_active_reservation(
                    owner_id, row["device_id"], job_id, reservation_id,
                    fencing_token,
                    lambda _reservation: db.execute(
                        "SELECT * FROM inference_jobs WHERE owner_id=? AND job_id=?",
                        (owner_id, job_id),
                    ).fetchone(),
                )
                return self._job(bound)
            def bind(_reservation):
                changed = db.execute(
                    """UPDATE inference_jobs SET reservation_id=?,
                       reservation_fencing_token=?,updated_at=?
                       WHERE owner_id=? AND job_id=? AND status='queued'
                         AND reservation_id IS NULL""",
                    (reservation_id, fencing_token, stamp, owner_id, job_id),
                ).rowcount
                if changed != 1:
                    raise ValueError("job_not_bindable")
                return db.execute(
                    "SELECT * FROM inference_jobs WHERE owner_id=? AND job_id=?",
                    (owner_id, job_id),
                ).fetchone()
            bound = self.reservation_service.with_active_reservation(
                owner_id, row["device_id"], job_id, reservation_id,
                fencing_token, bind,
            )
        return self._job(bound)

    def _with_reservation(self, row, operation):
        if (self.reservation_service is None or not row["reservation_id"]
                or row["reservation_fencing_token"] is None):
            raise StaleReservation("job_reservation_required")
        return self.reservation_service.with_active_reservation(
            row["owner_id"], row["device_id"], row["job_id"],
            row["reservation_id"], int(row["reservation_fencing_token"]), operation,
        )

    def claim_next(self, device_token):
        if self.reservation_service is not None:
            # Authenticate before triggering recovery, and limit it to this
            # device so unauthenticated callers cannot drive global work.
            with self._connect() as auth_db:
                auth_db.execute("BEGIN IMMEDIATE")
                authenticated = self.pairing.authenticate_device_in_transaction(
                    auth_db, device_token,
                )
                if authenticated is None:
                    raise PermissionError("invalid_device_credential")
                recovery_device_id = authenticated.device_id
            self.reconcile_pending_reservation_intents(
                limit=10, device_id=recovery_device_id,
            )
        now = self._now()
        stamp = _stamp(now)
        expiry = _stamp(now + timedelta(seconds=self.lease_seconds))
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            device = self.pairing.authenticate_device_in_transaction(db, device_token)
            if device is None:
                raise PermissionError("invalid_device_credential")
            # Expiry is terminal: never replay a provider call whose original
            # worker may still be running. Journal the exact reservation release
            # in this same jobs transaction so a crash cannot strand capacity.
            if self.reservation_service is not None:
                db.execute("""INSERT OR IGNORE INTO inference_reservation_operations(
                    operation_id,owner_id,device_id,job_id,reservation_id,fencing_token,
                    status,last_error_code,created_at,updated_at
                )
                SELECT 'expire:' || job_id,owner_id,device_id,job_id,reservation_id,
                    reservation_fencing_token,'pending',NULL,?,?
                FROM inference_jobs
                WHERE device_id=? AND status='running' AND lease_expires_at<=?
                    AND reservation_id IS NOT NULL
                    AND reservation_fencing_token IS NOT NULL""",
                    (stamp, stamp, device.device_id, stamp))
            db.execute("""UPDATE inference_jobs SET status='failed',
                error_code='worker_lease_expired_no_replay',lease_expires_at=NULL,
                lease_token_hash=NULL,updated_at=?
                WHERE device_id=? AND status='running' AND lease_expires_at<=?""",
                (stamp, device.device_id, stamp))
            reservation_filter = " AND reservation_id IS NOT NULL AND reservation_fencing_token IS NOT NULL" if self.reservation_service is not None else ""
            row = db.execute(
                "SELECT * FROM inference_jobs WHERE device_id=? AND status='queued'" +
                reservation_filter + " ORDER BY created_at,job_id LIMIT 1",
                (device.device_id,),
            ).fetchone()
            lease_token = None
            claimed = None
            if row is not None:
                lease_token = secrets.token_urlsafe(32)
                token_hash = hashlib.sha256(lease_token.encode("ascii")).hexdigest()
                def claim(_reservation=None):
                    changed = db.execute("""UPDATE inference_jobs SET status='running',
                        lease_expires_at=?,lease_token_hash=?,updated_at=?,
                        attempt_count=attempt_count+1
                        WHERE job_id=? AND status='queued'""",
                        (expiry, token_hash, stamp, row["job_id"])).rowcount
                    if changed != 1:
                        return None
                    return db.execute("SELECT * FROM inference_jobs WHERE job_id=?",
                                      (row["job_id"],)).fetchone()
                if self.reservation_service is not None:
                    try:
                        claimed = self._with_reservation(row, claim)
                    except StaleReservation:
                        db.execute("""UPDATE inference_jobs SET status='failed',
                            error_code='reservation_invalid',updated_at=?
                            WHERE job_id=? AND status='queued'""", (stamp, row["job_id"]))
                else:
                    claimed = claim()
        # Release work is intentionally outside the jobs transaction. The
        # durable outbox above makes it retryable if the ledger is unavailable.
        if self.reservation_service is not None:
            self.reconcile_pending_reservation_operations(
                owner_id=device.owner_id, limit=100,
            )
        return self._job(claimed, lease_token=lease_token) if claimed is not None else None

    def renew_job_lease(self, device_token, job_id, *, lease_token):
        """Renew only the currently active claim using its exact secret token."""
        if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ValueError("invalid_job_id")
        if not isinstance(lease_token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}", lease_token):
            raise ValueError("invalid_lease_token")
        now = self._now()
        stamp = _stamp(now)
        expiry = _stamp(now + timedelta(seconds=self.lease_seconds))
        token_hash = hashlib.sha256(lease_token.encode("ascii")).hexdigest()
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            device = self.pairing.authenticate_device_in_transaction(db, device_token)
            if device is None:
                raise PermissionError("invalid_device_credential")
            row = db.execute(
                "SELECT * FROM inference_jobs WHERE job_id=? AND device_id=?",
                (job_id, device.device_id),
            ).fetchone()
            if row is None or row["status"] != "running" or not row["lease_expires_at"] or row["lease_expires_at"] <= stamp or not hmac.compare_digest(row["lease_token_hash"] or "", token_hash):
                return False
            def renew(_reservation=None):
                return db.execute("""UPDATE inference_jobs SET
                    lease_expires_at=?,updated_at=?
                    WHERE job_id=? AND device_id=? AND status='running'
                      AND lease_expires_at>? AND lease_token_hash=?""",
                    (expiry, stamp, job_id, device.device_id, stamp, token_hash)).rowcount
            if self.reservation_service is not None:
                if not row["reservation_id"] or row["reservation_fencing_token"] is None:
                    return False
                try:
                    changed = self.reservation_service.renew_active_reservation(
                        row["owner_id"], row["device_id"], row["job_id"],
                        row["reservation_id"], int(row["reservation_fencing_token"]),
                        renew,
                    )
                except StaleReservation:
                    return False
            else:
                changed = renew()
            return changed == 1

    def complete_job(self, device_token, job_id, *, lease_token, result_text=None, error_code=None):
        if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ValueError("invalid_job_id")
        if not isinstance(lease_token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{40,64}", lease_token):
            raise ValueError("invalid_lease_token")
        if (result_text is None) == (error_code is None):
            raise ValueError("provide_exactly_one_result_or_error")
        if result_text is not None and (not isinstance(result_text, str) or len(result_text.encode()) > 256000):
            raise ValueError("invalid_result")
        if error_code is not None and (not isinstance(error_code, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", error_code)):
            raise ValueError("invalid_error_code")
        stamp = _stamp(self._now())
        operation_id = "complete:" + job_id
        needs_release = False
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            device = self.pairing.authenticate_device_in_transaction(db, device_token)
            if device is None:
                raise PermissionError("invalid_device_credential")
            row = db.execute("SELECT * FROM inference_jobs WHERE job_id=? AND device_id=?",
                             (job_id, device.device_id)).fetchone()
            if row is None:
                raise LookupError("job_not_found")
            token_hash = hashlib.sha256(lease_token.encode("ascii")).hexdigest()
            stored_hash = row["lease_token_hash"] or ""
            if (row["status"] != "running" or not row["lease_expires_at"]
                    or row["lease_expires_at"] <= stamp
                    or not hmac.compare_digest(stored_hash, token_hash)):
                raise ValueError("job_lease_expired_or_not_owned")
            state = "succeeded" if result_text is not None else "failed"
            result_key, result_cipher = (self._encrypt_text(
                job_id, row["owner_id"], "result", result_text)
                if self._cipher is not None and result_text is not None else (None, None))
            stored_result = None if self._cipher is not None else result_text

            has_id = row["reservation_id"] is not None
            has_fence = row["reservation_fencing_token"] is not None
            if has_id != has_fence:
                raise StaleReservation("job_reservation_binding_invalid")
            if self.reservation_service is not None and not has_id:
                raise StaleReservation("job_reservation_required")
            if has_id and self.reservation_service is None:
                raise RuntimeError("reservation_service_required_for_completion")

            changed = db.execute("""UPDATE inference_jobs SET status=?,result_text=?,error_code=?,
                lease_expires_at=NULL,lease_token_hash=NULL,updated_at=?,
                result_key_id=?,result_ciphertext=?
                WHERE job_id=? AND status='running' AND lease_token_hash=?""",
                (state, stored_result, error_code, stamp, result_key, result_cipher,
                 job_id, token_hash)).rowcount
            if changed != 1:
                raise ValueError("job_lease_expired_or_not_owned")

            if self.reservation_service is not None:
                # Persist the terminal result and exact release intent in one
                # jobs-database transaction. The reservation ledger is updated
                # only afterwards by the idempotent outbox reconciler. This
                # closes the crash window where the ledger committed release
                # but the job/result transaction had not committed yet.
                db.execute("""INSERT OR IGNORE INTO inference_reservation_operations(
                    operation_id,owner_id,device_id,job_id,reservation_id,fencing_token,
                    status,last_error_code,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,'pending',NULL,?,?)""",
                    (operation_id, row["owner_id"], row["device_id"], job_id,
                     row["reservation_id"], int(row["reservation_fencing_token"]),
                     stamp, stamp))
                needs_release = True
            updated = db.execute(
                "SELECT * FROM inference_jobs WHERE job_id=?", (job_id,),
            ).fetchone()

        if needs_release:
            # Failure is safe: the terminal result and release intent are
            # durable, and startup/periodic reconciliation can retry.
            self.reconcile_pending_reservation_operations(
                owner_id=updated["owner_id"], limit=100,
            )
            with self._connect() as db:
                updated = db.execute(
                    "SELECT * FROM inference_jobs WHERE job_id=?", (job_id,),
                ).fetchone()
        return self._job(updated)

    def cancel_job(self, owner_id, job_id):
        """Durably cancel a job before attempting its cross-database release.

        The outbox row and terminal job state commit in the jobs database
        together. A process crash after that commit cannot lose the release
        intent; reconciliation can safely retry the exact reservation fence.
        """
        stamp = _stamp(self._now())
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT * FROM inference_jobs WHERE owner_id=? AND job_id=?",
                (owner_id, job_id),
            ).fetchone()
            if row is None or row["status"] not in ("queued", "running"):
                return False
            has_id = row["reservation_id"] is not None
            has_fence = row["reservation_fencing_token"] is not None
            if has_id != has_fence:
                raise StaleReservation("job_reservation_binding_invalid")
            changed = db.execute("""UPDATE inference_jobs SET status='cancelled',
                lease_expires_at=NULL,lease_token_hash=NULL,updated_at=?
                WHERE owner_id=? AND job_id=? AND status IN ('queued','running')""",
                (stamp, owner_id, job_id)).rowcount
            if changed != 1:
                return False
            if self.reservation_service is not None and has_id:
                operation_id = "cancel:" + job_id
                db.execute("""INSERT OR IGNORE INTO inference_reservation_operations(
                    operation_id,owner_id,device_id,job_id,reservation_id,fencing_token,
                    status,last_error_code,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,'pending',NULL,?,?)""",
                    (operation_id, owner_id, row["device_id"], job_id,
                     row["reservation_id"], int(row["reservation_fencing_token"]),
                     stamp, stamp))
        # Best effort is deliberate: a failure leaves the durable outbox row
        # pending and never rolls the already-committed cancellation backwards.
        self.reconcile_pending_reservation_operations(owner_id=owner_id, limit=100)
        return True

    def reconcile_pending_reservation_operations(self, *, owner_id=None, limit=100):
        """Release exact terminal-job reservations from the durable jobs outbox.

        This is bounded and idempotent. It never releases by task alone: owner,
        device, job/task, reservation ID and fencing generation are all checked.
        Expired/released exact generations are complete; mismatches are blocked
        for operator review rather than risking a newer reservation.
        """
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("invalid_limit")
        if self.reservation_service is None:
            return 0
        now = self._now()
        stamp = _stamp(now)
        with self._connect() as db:
            if owner_id is None:
                rows = db.execute("""SELECT * FROM inference_reservation_operations
                    WHERE status='pending' ORDER BY created_at LIMIT ?""",
                    (limit,)).fetchall()
            else:
                rows = db.execute("""SELECT * FROM inference_reservation_operations
                    WHERE owner_id=? AND status='pending'
                    ORDER BY created_at LIMIT ?""", (owner_id, limit)).fetchall()
        completed = 0
        for operation in rows:
            try:
                metadata = self.reservation_service.get_reservation_by_id(
                    operation["owner_id"], operation["reservation_id"],
                )
            except Exception:
                # Ledger unavailability is retryable; retain the durable intent.
                continue
            if (metadata is None
                    or metadata["device_id"] != operation["device_id"]
                    or metadata["task_id"] != operation["job_id"]
                    or int(metadata["fencing_token"]) != int(operation["fencing_token"])):
                with self._connect() as db:
                    db.execute("""UPDATE inference_reservation_operations
                        SET status='blocked',last_error_code='reservation_identity_mismatch',
                            updated_at=? WHERE operation_id=? AND status='pending'""",
                        (stamp, operation["operation_id"]))
                continue
            expired = datetime.fromisoformat(metadata["expires_at"]) <= now
            if metadata["status"] == "released" or metadata["status"] == "expired" or expired:
                resolved = True
            elif metadata["status"] == "active":
                try:
                    self.reservation_service.release_active_reservation(
                        operation["owner_id"], operation["device_id"], operation["job_id"],
                        operation["reservation_id"], int(operation["fencing_token"]),
                        lambda _reservation: True,
                    )
                    resolved = True
                except StaleReservation:
                    latest = self.reservation_service.get_reservation_by_id(
                        operation["owner_id"], operation["reservation_id"],
                    )
                    resolved = bool(
                        latest is not None
                        and latest["device_id"] == operation["device_id"]
                        and latest["task_id"] == operation["job_id"]
                        and int(latest["fencing_token"]) == int(operation["fencing_token"])
                        and (latest["status"] in ("released", "expired")
                             or datetime.fromisoformat(latest["expires_at"]) <= now)
                    )
                except Exception:
                    # Keep transient storage/provider failures retryable.
                    continue
            else:
                resolved = False
            if resolved:
                with self._connect() as db:
                    changed = db.execute("""UPDATE inference_reservation_operations
                        SET status='completed',last_error_code=NULL,updated_at=?
                        WHERE operation_id=? AND status='pending'""",
                        (stamp, operation["operation_id"])).rowcount
                completed += int(changed == 1)
        return completed

    def get_job(self, owner_id, job_id):
        with self._connect() as db:
            row = db.execute("""SELECT * FROM inference_jobs
                WHERE owner_id=? AND job_id=?""", (owner_id, job_id)).fetchone()
        return self._job(row) if row else None

    def list_jobs(self, owner_id, *, limit=100):
        if type(limit) is not int or not 1 <= limit <= 100:
            raise ValueError("invalid_limit")
        with self._connect() as db:
            rows = db.execute("""SELECT * FROM inference_jobs WHERE owner_id=?
                ORDER BY created_at DESC LIMIT ?""", (owner_id, limit)).fetchall()
        return [self._job(row) for row in rows]


class _Connection:
    """Commit/rollback and always close SQLite connections on every platform."""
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

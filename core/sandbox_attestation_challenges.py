"""Durable one-time challenges for signed sandbox host attestations.

This store prevents replay only when hosted in the trusted Yuki control plane
and called after cryptographic verification. It does not authenticate a host
verifier, collect evidence, or authorize workload execution.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
import secrets
import sqlite3
import time
from pathlib import Path
from contextlib import closing

from core.sqlite_file_security import prepare_private_sqlite_path
from core.sandbox_runtime import SandboxRuntimeError
from core.sandbox_lifecycle_store import SandboxLifecycleStore, _ZERO_DIGEST, _sha

_DIGEST_RE = re.compile(r"^[a-f0-9]{64}$")
_NONCE_RE = re.compile(r"^[a-f0-9]{64,128}$")
_RUNTIME_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


@dataclass(frozen=True, slots=True)
class SandboxAttestationChallenge:
    nonce: str
    manifest_digest: str
    runtime_instance_id: str
    process_pid: int
    process_start_time_ticks: int
    host_boot_id: str
    issued_at_unix: int
    expires_at_unix: int


@dataclass(frozen=True, slots=True)
class SandboxAttestationConsumption:
    nonce_digest: str
    consumed_at_unix: int
    status: str = "consumed"


class SandboxAttestationChallengeStore:
    """Private SQLite challenge ledger with atomic single-use consumption."""

    def __init__(self, database_path: str | Path):
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""
                CREATE TABLE IF NOT EXISTS sandbox_attestation_challenges (
                    nonce_digest TEXT PRIMARY KEY,
                    manifest_digest TEXT NOT NULL,
                    runtime_instance_id TEXT NOT NULL,
                    process_pid INTEGER NOT NULL CHECK(process_pid > 0),
                    process_start_time_ticks INTEGER NOT NULL CHECK(process_start_time_ticks >= 0),
                    host_boot_id TEXT NOT NULL,
                    issued_at_unix INTEGER NOT NULL,
                    expires_at_unix INTEGER NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('issued', 'consumed', 'expired')),
                    consumed_at_unix INTEGER,
                    CHECK(expires_at_unix > issued_at_unix),
                    CHECK((status = 'consumed' AND consumed_at_unix IS NOT NULL)
                       OR (status != 'consumed' AND consumed_at_unix IS NULL))
                )
            """)
            db.execute("""
                CREATE INDEX IF NOT EXISTS idx_sandbox_attestation_expiry
                ON sandbox_attestation_challenges(status, expires_at_unix)
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS sandbox_docker_delivery_verifications (
                    certificate_sha256 TEXT NOT NULL,
                    delivery_id TEXT NOT NULL,
                    envelope_sha256 TEXT NOT NULL,
                    challenge_nonce_sha256 TEXT NOT NULL UNIQUE,
                    owner_id TEXT NOT NULL,
                    attempt_id TEXT NOT NULL,
                    lifecycle_version INTEGER NOT NULL CHECK(lifecycle_version >= 0),
                    payload_sha256 TEXT NOT NULL,
                    consumed_at_unix INTEGER NOT NULL,
                    PRIMARY KEY(certificate_sha256, delivery_id)
                )
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS sandbox_docker_delivery_verifications_no_update
                BEFORE UPDATE ON sandbox_docker_delivery_verifications
                BEGIN SELECT RAISE(ABORT, 'delivery_verification_immutable'); END
            """)
            db.execute("""
                CREATE TRIGGER IF NOT EXISTS sandbox_docker_delivery_verifications_no_delete
                BEFORE DELETE ON sandbox_docker_delivery_verifications
                BEGIN SELECT RAISE(ABORT, 'delivery_verification_immutable'); END
            """)

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @staticmethod
    def _validate_binding(
        manifest_digest: str,
        runtime_instance_id: str,
        process_pid: int,
        process_start_time_ticks: int,
        host_boot_id: str,
    ) -> None:
        if type(manifest_digest) is not str or not _DIGEST_RE.fullmatch(manifest_digest):
            raise SandboxRuntimeError("challenge manifest digest is invalid")
        if type(runtime_instance_id) is not str or not _RUNTIME_ID_RE.fullmatch(runtime_instance_id):
            raise SandboxRuntimeError("challenge runtime identity is invalid")
        if type(process_pid) is not int or process_pid <= 0:
            raise SandboxRuntimeError("challenge process PID is invalid")
        if type(process_start_time_ticks) is not int or process_start_time_ticks < 0:
            raise SandboxRuntimeError("challenge process start time is invalid")
        if type(host_boot_id) is not str or not re.fullmatch(r"[A-Fa-f0-9-]{16,64}", host_boot_id):
            raise SandboxRuntimeError("challenge host boot identity is invalid")

    @staticmethod
    def _nonce_digest(nonce: str) -> str:
        return hashlib.sha256(nonce.encode("ascii")).hexdigest()

    def issue(
        self,
        *,
        manifest_digest: str,
        runtime_instance_id: str,
        process_pid: int,
        process_start_time_ticks: int,
        host_boot_id: str,
        ttl_seconds: int = 30,
        now_unix: int | None = None,
    ) -> SandboxAttestationChallenge:
        self._validate_binding(
            manifest_digest, runtime_instance_id, process_pid,
            process_start_time_ticks, host_boot_id,
        )
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 300:
            raise SandboxRuntimeError("challenge TTL must be between 1 and 300 seconds")
        now = int(time.time()) if now_unix is None else now_unix
        if type(now) is not int or now < 0:
            raise SandboxRuntimeError("challenge issuance time is invalid")

        # Collision is cryptographically negligible; INSERT's primary key remains
        # the final guard rather than silently replacing an existing challenge.
        nonce = secrets.token_hex(32)
        digest = self._nonce_digest(nonce)
        expires = now + ttl_seconds
        try:
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""
                    INSERT INTO sandbox_attestation_challenges (
                        nonce_digest, manifest_digest, runtime_instance_id,
                        process_pid, process_start_time_ticks, host_boot_id,
                        issued_at_unix, expires_at_unix, status, consumed_at_unix
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'issued', NULL)
                """, (
                    digest, manifest_digest, runtime_instance_id, process_pid,
                    process_start_time_ticks, host_boot_id, now, expires,
                ))
                db.commit()
        except sqlite3.IntegrityError as exc:
            raise SandboxRuntimeError("challenge nonce collision or ledger constraint failure") from exc
        except sqlite3.Error as exc:
            raise SandboxRuntimeError("challenge ledger could not persist issuance") from exc
        return SandboxAttestationChallenge(
            nonce=nonce,
            manifest_digest=manifest_digest,
            runtime_instance_id=runtime_instance_id,
            process_pid=process_pid,
            process_start_time_ticks=process_start_time_ticks,
            host_boot_id=host_boot_id,
            issued_at_unix=now,
            expires_at_unix=expires,
        )

    def consume_verified(
        self,
        *,
        nonce: str,
        manifest_digest: str,
        runtime_instance_id: str,
        process_pid: int,
        process_start_time_ticks: int,
        host_boot_id: str,
        now_unix: int | None = None,
    ) -> SandboxAttestationConsumption:
        """Atomically consume an exact challenge after signature verification."""
        if type(nonce) is not str or not _NONCE_RE.fullmatch(nonce):
            raise SandboxRuntimeError("challenge nonce is invalid")
        self._validate_binding(
            manifest_digest, runtime_instance_id, process_pid,
            process_start_time_ticks, host_boot_id,
        )
        now = int(time.time()) if now_unix is None else now_unix
        if type(now) is not int or now < 0:
            raise SandboxRuntimeError("challenge consumption time is invalid")
        digest = self._nonce_digest(nonce)
        try:
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("""
                    SELECT * FROM sandbox_attestation_challenges
                    WHERE nonce_digest = ?
                """, (digest,)).fetchone()
                if row is None:
                    db.rollback()
                    raise SandboxRuntimeError("challenge is unknown or already pruned")
                if row["status"] != "issued":
                    db.rollback()
                    raise SandboxRuntimeError("challenge has already been consumed or expired")
                if row["expires_at_unix"] <= now:
                    db.execute("""
                        UPDATE sandbox_attestation_challenges
                        SET status = 'expired'
                        WHERE nonce_digest = ? AND status = 'issued'
                    """, (digest,))
                    db.commit()
                    raise SandboxRuntimeError("challenge has expired")
                expected = (
                    row["manifest_digest"], row["runtime_instance_id"],
                    row["process_pid"], row["process_start_time_ticks"],
                    row["host_boot_id"],
                )
                supplied = (
                    manifest_digest, runtime_instance_id, process_pid,
                    process_start_time_ticks, host_boot_id,
                )
                if expected != supplied:
                    db.rollback()
                    raise SandboxRuntimeError("challenge binding does not match verified attestation")
                changed = db.execute("""
                    UPDATE sandbox_attestation_challenges
                    SET status = 'consumed', consumed_at_unix = ?
                    WHERE nonce_digest = ? AND status = 'issued' AND expires_at_unix > ?
                """, (now, digest, now)).rowcount
                if changed != 1:
                    db.rollback()
                    raise SandboxRuntimeError("challenge could not be consumed exactly once")
                db.commit()
        except SandboxRuntimeError:
            raise
        except sqlite3.Error as exc:
            raise SandboxRuntimeError("challenge ledger could not consume challenge") from exc
        return SandboxAttestationConsumption(
            nonce_digest=digest,
            consumed_at_unix=now,
        )

    def consume_verified_with_lifecycle(
        self,
        *,
        lifecycle_store: SandboxLifecycleStore,
        owner_id: str,
        attempt_id: str,
        expected_lifecycle_version: int,
        nonce: str,
        manifest_digest: str,
        runtime_instance_id: str,
        process_pid: int,
        process_start_time_ticks: int,
        host_boot_id: str,
        now_unix: int | None = None,
        delivery_certificate_sha256: str | None = None,
        delivery_id: str | None = None,
        delivery_envelope_sha256: str | None = None,
        delivery_receipt: dict | None = None,
    ) -> SandboxAttestationConsumption:
        """Atomically fence lifecycle version, consume challenge and accept a delivery receipt.

        Both stores must point at the exact same SQLite database file. A single
        BEGIN IMMEDIATE then serializes lifecycle transitions and challenge use.
        """
        if not isinstance(lifecycle_store, SandboxLifecycleStore):
            raise SandboxRuntimeError("trusted lifecycle store required")
        if Path(self.database_path).resolve() != Path(lifecycle_store.database_path).resolve():
            raise SandboxRuntimeError("lifecycle and challenge stores must share one database")
        if type(owner_id) is not str or not owner_id.strip() or len(owner_id) > 200 or "\x00" in owner_id:
            raise SandboxRuntimeError("challenge lifecycle owner invalid")
        if type(attempt_id) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", attempt_id):
            raise SandboxRuntimeError("challenge lifecycle attempt invalid")
        if type(expected_lifecycle_version) is not int or expected_lifecycle_version < 0:
            raise SandboxRuntimeError("challenge lifecycle version invalid")
        if type(nonce) is not str or not _NONCE_RE.fullmatch(nonce):
            raise SandboxRuntimeError("challenge nonce is invalid")
        self._validate_binding(
            manifest_digest, runtime_instance_id, process_pid,
            process_start_time_ticks, host_boot_id,
        )
        now = int(time.time()) if now_unix is None else now_unix
        if type(now) is not int or now < 0:
            raise SandboxRuntimeError("challenge consumption time is invalid")
        delivery_values = (
            delivery_certificate_sha256, delivery_id,
            delivery_envelope_sha256, delivery_receipt,
        )
        if any(value is not None for value in delivery_values):
            if (type(delivery_certificate_sha256) is not str
                    or not _DIGEST_RE.fullmatch(delivery_certificate_sha256)
                    or type(delivery_id) is not str
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{15,127}", delivery_id)
                    or type(delivery_envelope_sha256) is not str
                    or not _DIGEST_RE.fullmatch(delivery_envelope_sha256)
                    or type(delivery_receipt) is not dict
                    or set(delivery_receipt) != {"lifecycle_attempt_id", "lifecycle_version", "payload_digest"}
                    or delivery_receipt.get("lifecycle_attempt_id") != attempt_id
                    or type(delivery_receipt.get("lifecycle_version")) is not int
                    or delivery_receipt.get("lifecycle_version") != expected_lifecycle_version
                    or type(delivery_receipt.get("payload_digest")) is not str
                    or not _DIGEST_RE.fullmatch(delivery_receipt["payload_digest"])):
                raise SandboxRuntimeError("delivery receipt transaction binding invalid")
        digest = self._nonce_digest(nonce)
        try:
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                lifecycle_row = db.execute("""
                    SELECT * FROM sandbox_lifecycle_attempts
                    WHERE attempt_id=? AND owner_id=?
                """, (attempt_id, owner_id)).fetchone()
                if lifecycle_row is None:
                    raise SandboxRuntimeError("challenge lifecycle attempt not found")
                stored = lifecycle_store._stored(lifecycle_row)
                events = db.execute("""
                    SELECT sequence, owner_id, previous_digest, event_json, event_digest
                    FROM sandbox_lifecycle_events
                    WHERE attempt_id=? AND owner_id=? ORDER BY sequence
                """, (attempt_id, owner_id)).fetchall()
                if len(events) != stored.event_count:
                    raise SandboxRuntimeError("challenge lifecycle event chain invalid")
                previous = _ZERO_DIGEST
                final_event = None
                for sequence, event_row in enumerate(events, start=1):
                    if (event_row["sequence"] != sequence or event_row["owner_id"] != owner_id
                            or event_row["previous_digest"] != previous):
                        raise SandboxRuntimeError("challenge lifecycle event chain invalid")
                    try:
                        event = json.loads(event_row["event_json"])
                    except (TypeError, ValueError, json.JSONDecodeError):
                        raise SandboxRuntimeError("challenge lifecycle event chain invalid") from None
                    if (type(event) is not dict or event.get("attempt_id") != attempt_id
                            or event.get("owner_id") != owner_id):
                        raise SandboxRuntimeError("challenge lifecycle event chain invalid")
                    event_digest = _sha(previous + event_row["event_json"])
                    if event_digest != event_row["event_digest"]:
                        raise SandboxRuntimeError("challenge lifecycle event chain invalid")
                    previous = event_digest
                    final_event = event
                if (previous != stored.event_head_digest or len(events) != stored.version + 1
                        or type(final_event) is not dict
                        or final_event.get("record_digest") != lifecycle_row["record_digest"]):
                    raise SandboxRuntimeError("challenge lifecycle event chain invalid")
                record = stored.record
                if (stored.version != expected_lifecycle_version
                        or record.state not in {"started", "running"}
                        or record.container_id != runtime_instance_id
                        or record.process_pid != process_pid
                        or record.process_start_time_ticks != process_start_time_ticks
                        or record.identity.manifest_digest != manifest_digest
                        or record.identity.supervisor.host_boot_id != host_boot_id):
                    raise SandboxRuntimeError("challenge lifecycle version fence failed")

                row = db.execute("""
                    SELECT * FROM sandbox_attestation_challenges WHERE nonce_digest=?
                """, (digest,)).fetchone()
                if row is None:
                    raise SandboxRuntimeError("challenge is unknown or already pruned")
                if row["status"] != "issued":
                    raise SandboxRuntimeError("challenge has already been consumed or expired")
                if row["expires_at_unix"] <= now:
                    db.execute("""
                        UPDATE sandbox_attestation_challenges SET status='expired'
                        WHERE nonce_digest=? AND status='issued'
                    """, (digest,))
                    db.commit()
                    raise SandboxRuntimeError("challenge has expired")
                expected = (
                    row["manifest_digest"], row["runtime_instance_id"],
                    row["process_pid"], row["process_start_time_ticks"], row["host_boot_id"],
                )
                supplied = (
                    manifest_digest, runtime_instance_id, process_pid,
                    process_start_time_ticks, host_boot_id,
                )
                if expected != supplied:
                    raise SandboxRuntimeError("challenge binding does not match verified attestation")
                changed = db.execute("""
                    UPDATE sandbox_attestation_challenges
                    SET status='consumed', consumed_at_unix=?
                    WHERE nonce_digest=? AND status='issued' AND expires_at_unix>?
                """, (now, digest, now)).rowcount
                if changed != 1:
                    raise SandboxRuntimeError("challenge could not be consumed exactly once")
                if delivery_certificate_sha256 is not None:
                    receipt_json = json.dumps(
                        delivery_receipt, sort_keys=True, separators=(",", ":"), allow_nan=False,
                    )
                    receipt_changed = db.execute("""
                        UPDATE sandbox_docker_delivery_receipts
                        SET status='accepted', receipt_json=?, updated_at_unix=?
                        WHERE certificate_sha256=? AND delivery_id=?
                          AND envelope_sha256=? AND status='started'
                    """, (
                        receipt_json, now, delivery_certificate_sha256, delivery_id,
                        delivery_envelope_sha256,
                    )).rowcount
                    if receipt_changed != 1:
                        raise SandboxRuntimeError("delivery receipt reservation missing or conflicting")
                    try:
                        db.execute("""
                            INSERT INTO sandbox_docker_delivery_verifications
                            (certificate_sha256,delivery_id,envelope_sha256,challenge_nonce_sha256,
                             owner_id,attempt_id,lifecycle_version,payload_sha256,consumed_at_unix)
                            VALUES (?,?,?,?,?,?,?,?,?)
                        """, (
                            delivery_certificate_sha256, delivery_id, delivery_envelope_sha256,
                            digest, owner_id, attempt_id, expected_lifecycle_version,
                            delivery_receipt["payload_digest"], now,
                        ))
                    except sqlite3.IntegrityError as exc:
                        raise SandboxRuntimeError(
                            "delivery verification evidence conflicts with prior consumption"
                        ) from exc
                db.commit()
        except SandboxRuntimeError:
            raise
        except (sqlite3.Error, ValueError, TypeError) as exc:
            raise SandboxRuntimeError("atomic lifecycle challenge consumption failed") from exc
        return SandboxAttestationConsumption(nonce_digest=digest, consumed_at_unix=now)

    def prune(self, *, now_unix: int | None = None, retain_seconds: int = 86400) -> int:
        """Delete expired/consumed challenge rows after a bounded retention period."""
        now = int(time.time()) if now_unix is None else now_unix
        if type(now) is not int or now < 0 or type(retain_seconds) is not int or not 3600 <= retain_seconds <= 31_536_000:
            raise SandboxRuntimeError("challenge retention parameters are invalid")
        cutoff = now - retain_seconds
        try:
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""
                    UPDATE sandbox_attestation_challenges
                    SET status = 'expired'
                    WHERE status = 'issued' AND expires_at_unix <= ?
                """, (now,))
                deleted = db.execute("""
                    DELETE FROM sandbox_attestation_challenges
                    WHERE status IN ('consumed', 'expired') AND expires_at_unix < ?
                """, (cutoff,)).rowcount
                db.commit()
                return int(deleted)
        except sqlite3.Error as exc:
            raise SandboxRuntimeError("challenge ledger pruning failed") from exc

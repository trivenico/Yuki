"""Durable single-use nonce and immutable receipt ledger.

This is a trusted-control-plane persistence primitive. Its public write path
accepts raw signed bytes and performs Ed25519 verification with constructor-
pinned operator keys before atomically consuming the nonce and storing a receipt.
It does not prove that the signed runner observations are truthful.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
import secrets
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any

from core.sqlite_file_security import prepare_private_sqlite_path
from core.sandbox_runtime import SandboxRuntimeError
from evaluation.execution_receipts import VerifiedExecutionReceipt, verify_execution_receipt

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_DIGEST = re.compile(r"^[a-f0-9]{64}$")


class ExecutionReceiptStoreUnavailable(RuntimeError):
    """The durable receipt ledger could not complete a storage operation."""


@dataclass(frozen=True, slots=True)
class ExecutionReceiptChallenge:
    nonce: str
    owner_id: str
    experiment_id: str
    evaluation_run_id: str
    candidate_digest: str
    benchmark_digest: str
    runner_config_digest: str
    manifest_digest: str
    key_id: str
    candidate_id: str
    benchmark_id: str
    benchmark_version: int
    runner_id: str
    issued_at_unix: int
    expires_at_unix: int


@dataclass(frozen=True, slots=True)
class StoredExecutionReceipt:
    receipt_id: str
    owner_id: str
    experiment_id: str
    evaluation_run_id: str | None
    nonce_digest: str
    payload_digest: str
    status: str
    candidate_digest: str
    benchmark_digest: str
    runner_id: str
    runner_version: str
    runtime_instance_id: str
    started_at_unix: int
    key_id: str
    candidate_id: str
    benchmark_id: str
    benchmark_version: int
    runner_config_digest: str
    manifest_digest: str
    output_digest: str
    metrics_digest: str
    completed_at_unix: int


class ExecutionReceiptStore:
    """Private SQLite ledger with atomic nonce consumption and immutable receipts."""

    def __init__(self, database_path: str | Path, *, trusted_runner_keys: dict[str, bytes]):
        if not isinstance(database_path, (str, Path)) or not str(database_path).strip():
            raise ValueError("database_path must be a non-empty path")
        if type(trusted_runner_keys) is not dict or not trusted_runner_keys:
            raise ValueError("operator-pinned trusted_runner_keys are required")
        pinned = {}
        for key_id, public_key in trusted_runner_keys.items():
            self._identifier(key_id, "trusted key_id")
            if type(public_key) is not bytes or len(public_key) != 32:
                raise ValueError("each pinned Ed25519 public key must be exactly 32 bytes")
            pinned[key_id] = bytes(public_key)
        self._trusted_runner_keys = pinned
        self.database_path = prepare_private_sqlite_path(database_path)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS execution_receipt_challenges (
                    nonce_digest TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    experiment_id TEXT NOT NULL,
                    evaluation_run_id TEXT NOT NULL,
                    candidate_digest TEXT NOT NULL,
                    benchmark_digest TEXT NOT NULL,
                    runner_config_digest TEXT NOT NULL,
                    manifest_digest TEXT NOT NULL,
                    key_id TEXT NOT NULL,
                    candidate_id TEXT NOT NULL,
                    benchmark_id TEXT NOT NULL,
                    benchmark_version INTEGER NOT NULL CHECK(benchmark_version > 0),
                    runner_id TEXT NOT NULL,
                    issued_at_unix INTEGER NOT NULL,
                    expires_at_unix INTEGER NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('issued','consumed','expired')),
                    CHECK(expires_at_unix > issued_at_unix)
                );
                CREATE TABLE IF NOT EXISTS verified_execution_receipts (
                    receipt_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    experiment_id TEXT NOT NULL,
                    evaluation_run_id TEXT NOT NULL,
                    nonce_digest TEXT NOT NULL UNIQUE,
                    payload_digest TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('succeeded','failed','cancelled','timed_out')),
                    candidate_digest TEXT NOT NULL,
                    benchmark_digest TEXT NOT NULL,
                    runner_id TEXT NOT NULL,
                    runner_version TEXT NOT NULL,
                    runtime_instance_id TEXT NOT NULL,
                    started_at_unix INTEGER NOT NULL,
                    key_id TEXT NOT NULL,
                    candidate_id TEXT NOT NULL,
                    benchmark_id TEXT NOT NULL,
                    benchmark_version INTEGER NOT NULL CHECK(benchmark_version > 0),
                    runner_config_digest TEXT NOT NULL,
                    manifest_digest TEXT NOT NULL,
                    output_digest TEXT NOT NULL,
                    metrics_digest TEXT NOT NULL,
                    completed_at_unix INTEGER NOT NULL,
                    UNIQUE(owner_id, experiment_id, receipt_id)
                );
                CREATE INDEX IF NOT EXISTS idx_execution_receipts_owner_experiment
                    ON verified_execution_receipts(owner_id, experiment_id, completed_at_unix);
                CREATE TRIGGER IF NOT EXISTS verified_execution_receipts_no_update
                    BEFORE UPDATE ON verified_execution_receipts
                    BEGIN SELECT RAISE(ABORT, 'execution_receipt_immutable'); END;
                CREATE TRIGGER IF NOT EXISTS verified_execution_receipts_no_delete
                    BEFORE DELETE ON verified_execution_receipts
                    BEGIN SELECT RAISE(ABORT, 'execution_receipt_immutable'); END;
            """)
            # Additive compatibility for ledgers created by earlier Yuki builds.
            # Legacy rows remain unbound (NULL) and cannot satisfy the new challenge
            # comparison; new writes always populate every identity field.
            migrations = {
                "execution_receipt_challenges": {
                    "key_id": "TEXT", "candidate_id": "TEXT", "benchmark_id": "TEXT", "evaluation_run_id": "TEXT",
                    "benchmark_version": "INTEGER", "runner_id": "TEXT",
                },
                "verified_execution_receipts": {
                    "key_id": "TEXT", "candidate_id": "TEXT", "benchmark_id": "TEXT",
                    "evaluation_run_id": "TEXT",
                    "benchmark_version": "INTEGER", "runner_version": "TEXT",
                    "runtime_instance_id": "TEXT", "started_at_unix": "INTEGER",
                },
            }
            for table, columns in migrations.items():
                existing = {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}
                for column, sql_type in columns.items():
                    if column not in existing:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}")

    def _connect(self) -> sqlite3.Connection:
        self.database_path = prepare_private_sqlite_path(self.database_path)
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=10000")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        return db

    @staticmethod
    def _identifier(value: str, field: str) -> str:
        if type(value) is not str or not _ID.fullmatch(value):
            raise SandboxRuntimeError(f"{field} is invalid")
        return value

    @staticmethod
    def _digest(value: str, field: str) -> str:
        if type(value) is not str or not _DIGEST.fullmatch(value):
            raise SandboxRuntimeError(f"{field} must be a lowercase SHA-256 digest")
        return value

    @staticmethod
    def _nonce_digest(nonce: str) -> str:
        return hashlib.sha256(nonce.encode("ascii")).hexdigest()

    def issue(
        self, *, owner_id: str, experiment_id: str, evaluation_run_id: str, candidate_digest: str,
        benchmark_digest: str, runner_config_digest: str, manifest_digest: str,
        key_id: str, candidate_id: str, benchmark_id: str, benchmark_version: int,
        runner_id: str, ttl_seconds: int = 300, now_unix: int | None = None,
    ) -> ExecutionReceiptChallenge:
        owner = self._identifier(owner_id, "owner_id")
        experiment = self._identifier(experiment_id, "experiment_id")
        evaluation_run = self._identifier(evaluation_run_id, "evaluation_run_id")
        candidate = self._digest(candidate_digest, "candidate_digest")
        benchmark = self._digest(benchmark_digest, "benchmark_digest")
        runner_config = self._digest(runner_config_digest, "runner_config_digest")
        manifest = self._digest(manifest_digest, "manifest_digest")
        key = self._identifier(key_id, "key_id")
        candidate_name = self._identifier(candidate_id, "candidate_id")
        benchmark_name = self._identifier(benchmark_id, "benchmark_id")
        runner = self._identifier(runner_id, "runner_id")
        if type(benchmark_version) is not int or benchmark_version < 1:
            raise SandboxRuntimeError("benchmark_version must be a positive integer")
        if key not in self._trusted_runner_keys:
            raise SandboxRuntimeError("challenge key_id is not operator-trusted")
        if type(ttl_seconds) is not int or not 1 <= ttl_seconds <= 3600:
            raise SandboxRuntimeError("execution receipt challenge TTL must be 1–3600 seconds")
        now = int(time.time()) if now_unix is None else now_unix
        if type(now) is not int or now < 0:
            raise SandboxRuntimeError("challenge issuance time is invalid")
        nonce = secrets.token_hex(32)
        nonce_digest = self._nonce_digest(nonce)
        expires = now + ttl_seconds
        try:
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute("""
                    INSERT INTO execution_receipt_challenges (
                        nonce_digest, owner_id, experiment_id, evaluation_run_id, candidate_digest,
                        benchmark_digest, runner_config_digest, manifest_digest,
                        key_id, candidate_id, benchmark_id, benchmark_version, runner_id,
                        issued_at_unix, expires_at_unix, status
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'issued')
                """, (nonce_digest, owner, experiment, evaluation_run, candidate, benchmark,
                      runner_config, manifest, key, candidate_name, benchmark_name,
                      benchmark_version, runner, now, expires))
                db.commit()
        except sqlite3.Error as exc:
            raise SandboxRuntimeError("execution receipt challenge could not be persisted") from exc
        return ExecutionReceiptChallenge(nonce, owner, experiment, evaluation_run, candidate,
            benchmark, runner_config, manifest, key, candidate_name, benchmark_name,
            benchmark_version, runner, now, expires)

    def get_challenge(self, *, nonce: str) -> ExecutionReceiptChallenge:
        """Resolve a persisted challenge from its high-entropy nonce.

        This is control-plane-only data. The nonce is never accepted as proof
        of runner identity; callers must independently authenticate the peer.
        """
        if type(nonce) is not str or not re.fullmatch(r"[a-f0-9]{64}", nonce):
            raise SandboxRuntimeError("execution receipt nonce is invalid")
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM execution_receipt_challenges WHERE nonce_digest=?",
                (self._nonce_digest(nonce),),
            ).fetchone()
        if row is None:
            raise KeyError("execution receipt challenge not found")
        return ExecutionReceiptChallenge(
            nonce=nonce, owner_id=row["owner_id"], experiment_id=row["experiment_id"],
            evaluation_run_id=row["evaluation_run_id"], candidate_digest=row["candidate_digest"],
            benchmark_digest=row["benchmark_digest"], runner_config_digest=row["runner_config_digest"],
            manifest_digest=row["manifest_digest"], key_id=row["key_id"],
            candidate_id=row["candidate_id"], benchmark_id=row["benchmark_id"],
            benchmark_version=row["benchmark_version"], runner_id=row["runner_id"],
            issued_at_unix=row["issued_at_unix"], expires_at_unix=row["expires_at_unix"],
        )

    def get_for_nonce(self, *, owner_id: str, nonce: str) -> StoredExecutionReceipt:
        """Return the immutable receipt already consumed by this challenge, if any."""
        owner = self._identifier(owner_id, "owner_id")
        if type(nonce) is not str or not re.fullmatch(r"[a-f0-9]{64}", nonce):
            raise SandboxRuntimeError("execution receipt nonce is invalid")
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM verified_execution_receipts WHERE owner_id=? AND nonce_digest=?",
                (owner, self._nonce_digest(nonce)),
            ).fetchone()
        if row is None:
            raise KeyError("verified execution receipt not found for challenge")
        return self._from_row(row)

    def verify_existing_retry(
        self, *, payload: bytes, signature: bytes, expected_key_id: str,
        expected_nonce: str, expected_owner_id: str, expected_experiment_id: str,
        expected_evaluation_run_id: str, expected_candidate_id: str, expected_candidate_digest: str,
        expected_benchmark_id: str, expected_benchmark_version: int,
        expected_benchmark_digest: str, expected_runner_id: str,
        expected_runner_config_digest: str, expected_manifest_digest: str,
    ) -> StoredExecutionReceipt:
        """Return an accepted receipt only for its exact, still-valid signed retry.

        The stored payload digest is checked before verification. Verification
        uses the original accepted completion timestamp as its freshness
        reference, so a lost HTTP response can be retried after the normal
        submission freshness window without relaxing first-acceptance rules.
        """
        if type(payload) is not bytes or not payload:
            raise SandboxRuntimeError("execution receipt retry payload is invalid")
        existing = self.get_for_nonce(owner_id=expected_owner_id, nonce=expected_nonce)
        if not secrets.compare_digest(existing.payload_digest, hashlib.sha256(payload).hexdigest()):
            raise SandboxRuntimeError("execution receipt retry payload differs from accepted receipt")
        public_key = self._trusted_runner_keys.get(expected_key_id)
        if public_key is None:
            raise SandboxRuntimeError("execution receipt key identity is not operator-trusted")
        verified = verify_execution_receipt(
            payload=payload, signature=signature, trusted_public_key=public_key,
            expected_key_id=expected_key_id, expected_nonce=expected_nonce,
            expected_owner_id=expected_owner_id, expected_experiment_id=expected_experiment_id,
            expected_evaluation_run_id=expected_evaluation_run_id,
            expected_candidate_id=expected_candidate_id, expected_candidate_digest=expected_candidate_digest,
            expected_benchmark_id=expected_benchmark_id,
            expected_benchmark_version=expected_benchmark_version,
            expected_benchmark_digest=expected_benchmark_digest,
            expected_runner_id=expected_runner_id,
            expected_runner_config_digest=expected_runner_config_digest,
            expected_manifest_digest=expected_manifest_digest,
            now_unix=existing.completed_at_unix,
        )
        stored_bindings = (
            existing.owner_id, existing.experiment_id, existing.evaluation_run_id,
            existing.key_id, existing.candidate_id, existing.candidate_digest,
            existing.benchmark_id, existing.benchmark_version, existing.benchmark_digest,
            existing.runner_id, existing.runner_config_digest, existing.manifest_digest,
            existing.runner_version, existing.runtime_instance_id,
            existing.status, existing.started_at_unix, existing.output_digest,
            existing.metrics_digest, existing.completed_at_unix,
        )
        verified_bindings = (
            verified.owner_id, verified.experiment_id, verified.evaluation_run_id,
            verified.key_id, verified.candidate_id, verified.candidate_digest,
            verified.benchmark_id, verified.benchmark_version, verified.benchmark_digest,
            verified.runner_id, verified.runner_config_digest, verified.manifest_digest,
            verified.runner_version, verified.runtime_instance_id,
            verified.status, verified.started_at_unix, verified.output_digest,
            verified.metrics_digest, verified.completed_at_unix,
        )
        if (verified.signature_verified is not True
                or verified.payload_digest != existing.payload_digest
                or stored_bindings != verified_bindings):
            raise SandboxRuntimeError("execution receipt retry does not match immutable accepted receipt")
        return existing

    def verify_and_record(
        self, *, payload: bytes, signature: bytes, expected_key_id: str,
        expected_nonce: str, expected_owner_id: str, expected_experiment_id: str,
        expected_evaluation_run_id: str, expected_candidate_id: str, expected_candidate_digest: str,
        expected_benchmark_id: str, expected_benchmark_version: int,
        expected_benchmark_digest: str, expected_runner_id: str,
        expected_runner_config_digest: str, expected_manifest_digest: str,
        expected_certificate_sha256: str | None = None, expected_spiffe_id: str | None = None,
        now_unix: int | None = None,
    ) -> StoredExecutionReceipt:
        """Verify signed bytes and, when configured, atomically fence registry revocation.

        The identity registry must share this SQLite database. BEGIN IMMEDIATE
        then serializes this authorization read against registry revoke/rotate.
        """
        if (expected_certificate_sha256 is not None or expected_spiffe_id is not None):
            if (type(expected_certificate_sha256) is not str
                    or not re.fullmatch(r"[a-f0-9]{64}", expected_certificate_sha256)
                    or type(expected_spiffe_id) is not str or not expected_spiffe_id):
                raise SandboxRuntimeError("atomic runner identity binding is invalid")
        public_key = self._trusted_runner_keys.get(expected_key_id)
        if public_key is None:
            raise SandboxRuntimeError("execution receipt key identity is not operator-trusted")
        receipt = verify_execution_receipt(
            payload=payload, signature=signature, trusted_public_key=public_key,
            expected_key_id=expected_key_id, expected_nonce=expected_nonce,
            expected_owner_id=expected_owner_id, expected_experiment_id=expected_experiment_id,
            expected_evaluation_run_id=expected_evaluation_run_id,
            expected_candidate_id=expected_candidate_id, expected_candidate_digest=expected_candidate_digest,
            expected_benchmark_id=expected_benchmark_id,
            expected_benchmark_version=expected_benchmark_version,
            expected_benchmark_digest=expected_benchmark_digest,
            expected_runner_id=expected_runner_id,
            expected_runner_config_digest=expected_runner_config_digest,
            expected_manifest_digest=expected_manifest_digest, now_unix=now_unix,
        )
        def record_verified_locally() -> StoredExecutionReceipt:
            if not isinstance(receipt, VerifiedExecutionReceipt) or receipt.signature_verified is not True:
                raise SandboxRuntimeError("only a signature-verified execution receipt can be recorded")
            if receipt.verification_status != "signature_verified":
                raise SandboxRuntimeError("execution receipt verification status is not accepted")
            now = int(time.time()) if now_unix is None else now_unix
            if type(now) is not int or now < 0:
                raise SandboxRuntimeError("receipt ledger time is invalid")
            nonce_digest = self._nonce_digest(receipt.nonce)
            receipt_id = secrets.token_hex(16)
            try:
                with closing(self._connect()) as db:
                    db.execute("BEGIN IMMEDIATE")
                    if expected_certificate_sha256 is not None:
                        active_identity = db.execute(
                            """SELECT owner_id,runner_id,key_id FROM research_runner_identities
                            WHERE certificate_sha256=? AND spiffe_id=? AND active=1""",
                            (expected_certificate_sha256, expected_spiffe_id),
                        ).fetchone()
                        if active_identity is None or (
                            active_identity["owner_id"], active_identity["runner_id"], active_identity["key_id"]
                        ) != (expected_owner_id, expected_runner_id, expected_key_id):
                            raise PermissionError("research_runner_identity_not_active_at_receipt_commit")
                    challenge = db.execute(
                        "SELECT * FROM execution_receipt_challenges WHERE nonce_digest=?",
                        (nonce_digest,),
                    ).fetchone()
                    if challenge is None or challenge["status"] != "issued":
                        raise SandboxRuntimeError("execution receipt nonce is unknown, expired, or already consumed")
                    if challenge["expires_at_unix"] <= now:
                        db.execute("UPDATE execution_receipt_challenges SET status='expired' WHERE nonce_digest=? AND status='issued'", (nonce_digest,))
                        db.commit()
                        raise SandboxRuntimeError("execution receipt nonce has expired")
                    expected = (
                        challenge["owner_id"], challenge["experiment_id"], challenge["evaluation_run_id"],
                        challenge["candidate_digest"], challenge["benchmark_digest"],
                        challenge["runner_config_digest"], challenge["manifest_digest"],
                        challenge["key_id"], challenge["candidate_id"], challenge["benchmark_id"],
                        challenge["benchmark_version"], challenge["runner_id"],
                    )
                    actual = (
                        receipt.owner_id, receipt.experiment_id, receipt.evaluation_run_id, receipt.candidate_digest,
                        receipt.benchmark_digest, receipt.runner_config_digest, receipt.manifest_digest,
                        receipt.key_id, receipt.candidate_id, receipt.benchmark_id,
                        receipt.benchmark_version, receipt.runner_id,
                    )
                    if expected != actual:
                        raise SandboxRuntimeError("execution receipt does not match its issued challenge")
                    db.execute("""
                        INSERT INTO verified_execution_receipts (
                            receipt_id, owner_id, experiment_id, evaluation_run_id, nonce_digest, payload_digest,
                            status, candidate_digest, benchmark_digest, runner_id, runner_version,
                            runtime_instance_id, started_at_unix, key_id, candidate_id, benchmark_id,
                            benchmark_version, runner_config_digest, manifest_digest, output_digest,
                            metrics_digest, completed_at_unix
                        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """, (receipt_id, receipt.owner_id, receipt.experiment_id, receipt.evaluation_run_id, nonce_digest,
                          receipt.payload_digest, receipt.status, receipt.candidate_digest,
                          receipt.benchmark_digest, receipt.runner_id, receipt.runner_version,
                          receipt.runtime_instance_id, receipt.started_at_unix, receipt.key_id,
                          receipt.candidate_id, receipt.benchmark_id, receipt.benchmark_version,
                          receipt.runner_config_digest, receipt.manifest_digest,
                          receipt.output_digest, receipt.metrics_digest, receipt.completed_at_unix))
                    changed = db.execute(
                        "UPDATE execution_receipt_challenges SET status='consumed' WHERE nonce_digest=? AND status='issued'",
                        (nonce_digest,),
                    ).rowcount
                    if changed != 1:
                        raise SandboxRuntimeError("execution receipt nonce was consumed concurrently")
                    row = db.execute("SELECT * FROM verified_execution_receipts WHERE receipt_id=?", (receipt_id,)).fetchone()
                    db.commit()
                    return self._from_row(row)
            except sqlite3.IntegrityError as exc:
                raise SandboxRuntimeError("execution receipt replay or immutable-ledger constraint failure") from exc
            except sqlite3.Error as exc:
                raise ExecutionReceiptStoreUnavailable("execution receipt ledger unavailable") from exc
    

        return record_verified_locally()

    @staticmethod
    def _from_row(row: sqlite3.Row) -> StoredExecutionReceipt:
        return StoredExecutionReceipt(
            receipt_id=row["receipt_id"], owner_id=row["owner_id"],
            experiment_id=row["experiment_id"], evaluation_run_id=row["evaluation_run_id"],
            nonce_digest=row["nonce_digest"],
            payload_digest=row["payload_digest"], status=row["status"],
            candidate_digest=row["candidate_digest"], benchmark_digest=row["benchmark_digest"],
            runner_id=row["runner_id"], runner_version=row["runner_version"],
            runtime_instance_id=row["runtime_instance_id"], started_at_unix=row["started_at_unix"],
            key_id=row["key_id"], candidate_id=row["candidate_id"],
            benchmark_id=row["benchmark_id"], benchmark_version=row["benchmark_version"],
            runner_config_digest=row["runner_config_digest"],
            manifest_digest=row["manifest_digest"], output_digest=row["output_digest"],
            metrics_digest=row["metrics_digest"], completed_at_unix=row["completed_at_unix"],
        )

    def get(self, *, owner_id: str, receipt_id: str) -> StoredExecutionReceipt:
        owner = self._identifier(owner_id, "owner_id")
        identifier = self._identifier(receipt_id, "receipt_id")
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM verified_execution_receipts WHERE owner_id=? AND receipt_id=?",
                (owner, identifier),
            ).fetchone()
        if row is None:
            raise KeyError("verified execution receipt not found")
        return self._from_row(row)

    def get_successful_receipt(
        self, *, owner_id: str, experiment_id: str, evaluation_run_id: str, receipt_id: str,
        candidate_id: str, candidate_digest: str, benchmark_id: str,
        benchmark_version: int, benchmark_digest: str, runner_id: str,
        key_id: str, runner_config_digest: str, manifest_digest: str,
    ) -> StoredExecutionReceipt:
        """Return one exact successful receipt or fail closed.

        All identity and digest bindings are required; a merely successful
        receipt belonging to the same experiment is not sufficient.
        """
        owner = self._identifier(owner_id, "owner_id")
        experiment = self._identifier(experiment_id, "experiment_id")
        evaluation_run = self._identifier(evaluation_run_id, "evaluation_run_id")
        receipt = self._identifier(receipt_id, "receipt_id")
        candidate = self._identifier(candidate_id, "candidate_id")
        benchmark = self._identifier(benchmark_id, "benchmark_id")
        runner = self._identifier(runner_id, "runner_id")
        key = self._identifier(key_id, "key_id")
        if type(benchmark_version) is not int or benchmark_version < 1:
            raise SandboxRuntimeError("benchmark_version must be a positive integer")
        digests = tuple(self._digest(value, field) for value, field in (
            (candidate_digest, "candidate_digest"),
            (benchmark_digest, "benchmark_digest"),
            (runner_config_digest, "runner_config_digest"),
            (manifest_digest, "manifest_digest"),
        ))
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT * FROM verified_execution_receipts
                WHERE owner_id=? AND experiment_id=? AND evaluation_run_id=? AND receipt_id=?
                  AND status='succeeded' AND candidate_id=? AND candidate_digest=?
                  AND benchmark_id=? AND benchmark_version=? AND benchmark_digest=?
                  AND runner_id=? AND key_id=? AND runner_config_digest=?
                  AND manifest_digest=?
            """, (owner, experiment, evaluation_run, receipt, candidate, digests[0],
                  benchmark, benchmark_version, digests[1], runner, key,
                  digests[2], digests[3])).fetchone()
        if row is None:
            raise KeyError("matching successful execution receipt not found")
        return self._from_row(row)

    def has_successful_receipt(
        self, *, owner_id: str, experiment_id: str, candidate_digest: str,
        benchmark_digest: str, runner_config_digest: str, manifest_digest: str,
    ) -> bool:
        owner = self._identifier(owner_id, "owner_id")
        experiment = self._identifier(experiment_id, "experiment_id")
        values = tuple(self._digest(v, f) for v, f in (
            (candidate_digest, "candidate_digest"), (benchmark_digest, "benchmark_digest"),
            (runner_config_digest, "runner_config_digest"), (manifest_digest, "manifest_digest"),
        ))
        with closing(self._connect()) as db:
            row = db.execute("""
                SELECT 1 FROM verified_execution_receipts
                WHERE owner_id=? AND experiment_id=? AND status='succeeded'
                  AND candidate_digest=? AND benchmark_digest=?
                  AND runner_config_digest=? AND manifest_digest=?
                LIMIT 1
            """, (owner, experiment, *values)).fetchone()
        return row is not None

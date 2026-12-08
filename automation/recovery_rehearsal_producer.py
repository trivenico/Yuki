"""Controlled producer for signed, immutable recovery rehearsal evidence.

Adapters are trusted host integrations. This module orchestrates them, binds their
results to an approved recovery review, and archives a signed evidence manifest.
It never restores production state or replays notifications.
"""
from __future__ import annotations

import hashlib
import hmac
import inspect
import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class BackupVerificationResult:
    verified: bool
    evidence_ref: str
    backup_digest: str
    verified_at: datetime
    independent_source_check: bool


@dataclass(frozen=True)
class IsolatedRehearsalResult:
    passed: bool
    environment_ref: str
    validation_sha256: str
    started_at: datetime
    completed_at: datetime
    isolation_attested: bool
    production_mutation_performed: bool
    provider_delivery_attempted: bool


@runtime_checkable
class RecoveryBackupVerifier(Protocol):
    def verify_backup(self, *, review: dict) -> BackupVerificationResult: ...


@runtime_checkable
class IsolatedRecoveryRehearsalRunner(Protocol):
    def run_rehearsal(self, *, review: dict, backup: BackupVerificationResult) -> IsolatedRehearsalResult: ...


@runtime_checkable
class RecoverySandboxReadiness(Protocol):
    @property
    def health(self) -> dict: ...


@runtime_checkable
class ImmutableRehearsalEvidenceWriter(Protocol):
    supports_immutable_retention: bool

    def put_immutable(self, *, object_key: str, content: bytes, retention_until: datetime,
                      content_sha256: str, metadata: dict) -> dict: ...
    def get(self, *, object_key: str, version_id: str) -> bytes: ...
    def get_retention_until(self, *, object_key: str, version_id: str) -> str | datetime: ...


class RecoveryRehearsalEvidenceProducer:
    """Run backup validation and isolated rehearsal before producing signed evidence."""

    def __init__(self, *, backup_verifier: RecoveryBackupVerifier,
                 rehearsal_runner: IsolatedRecoveryRehearsalRunner,
                 archive: ImmutableRehearsalEvidenceWriter,
                 signing_key: bytes, key_id: str, retention_days: int = 90,
                 max_rehearsal_seconds: int = 1800,
                 worker_host: RecoverySandboxReadiness | None = None,
                 execution_lease_store=None, execution_lease_seconds: int = 3600):
        if not callable(getattr(backup_verifier, "verify_backup", None)):
            raise TypeError("backup_verifier_invalid")
        if not callable(getattr(rehearsal_runner, "run_rehearsal", None)):
            raise TypeError("rehearsal_runner_invalid")
        if getattr(archive, "supports_immutable_retention", False) is not True:
            raise ValueError("rehearsal_archive_must_enforce_immutable_retention")
        for method in ("put_immutable", "get", "get_retention_until"):
            if not callable(getattr(archive, method, None)):
                raise TypeError("rehearsal_archive_adapter_invalid")
        if not isinstance(signing_key, bytes) or len(signing_key) < 32:
            raise ValueError("rehearsal_signing_key_too_short")
        if not isinstance(key_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", key_id):
            raise ValueError("rehearsal_key_id_invalid")
        if type(retention_days) is not int or not 30 <= retention_days <= 36500:
            raise ValueError("retention_days_out_of_range")
        if type(max_rehearsal_seconds) is not int or not 1 <= max_rehearsal_seconds <= 86400:
            raise ValueError("max_rehearsal_seconds_out_of_range")
        if worker_host is not None and inspect.getattr_static(worker_host, "health", None) is None:
            raise TypeError("recovery_worker_host_readiness_invalid")
        if worker_host is not None:
            try:
                expected_argv = worker_host.config.build_launcher().build_argv()
                for adapter in (backup_verifier, rehearsal_runner):
                    command = getattr(adapter, "command", None)
                    if (command is None or tuple(command.argv) != tuple(expected_argv)
                            or command.profile != worker_host.config.profile):
                        raise ValueError("recovery_worker_command_configuration_mismatch")
            except AttributeError:
                raise TypeError("recovery_worker_host_configuration_invalid") from None
        if execution_lease_store is not None:
            if worker_host is None:
                raise ValueError("recovery_execution_lease_requires_worker_host")
            if not callable(getattr(execution_lease_store, "acquire", None)) or not callable(getattr(execution_lease_store, "release", None)) or not callable(getattr(execution_lease_store, "quarantine", None)):
                raise TypeError("recovery_execution_lease_store_invalid")
            if getattr(worker_host, "execution_lease_store", None) is not execution_lease_store:
                raise ValueError("recovery_worker_and_producer_lease_store_mismatch")
        if type(execution_lease_seconds) is not int or not 60 <= execution_lease_seconds <= 86400:
            raise ValueError("recovery_execution_lease_seconds_out_of_range")
        self.execution_lease_store = execution_lease_store
        self.execution_lease_seconds = execution_lease_seconds
        self.worker_host = worker_host
        self.max_rehearsal_seconds = max_rehearsal_seconds
        self.backup_verifier = backup_verifier
        self.rehearsal_runner = rehearsal_runner
        self.archive = archive
        self.signing_key = signing_key
        self.key_id = key_id
        self.retention_days = retention_days

    @staticmethod
    def _aware(value: datetime, field: str) -> datetime:
        if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
            raise ValueError(field + "_must_be_timezone_aware")
        return value.astimezone(timezone.utc)

    @staticmethod
    def _reference(value: str, field: str) -> str:
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/#-]{0,299}", value):
            raise ValueError(field + "_invalid")
        return value

    def _require_worker_ready(self) -> None:
        if self.worker_host is None:
            return
        try:
            health = self.worker_host.health
        except Exception:
            raise RuntimeError("recovery_sandbox_worker_not_ready") from None
        if not isinstance(health, dict) or health.get("status") != "ready":
            raise RuntimeError("recovery_sandbox_worker_not_ready")

    def produce(self, *, review: dict, now: datetime | None = None) -> dict:
        if self.execution_lease_store is None:
            return self._produce_under_existing_controls(review=review, now=now)
        run_id = str(uuid.uuid4())
        lease = self.execution_lease_store.acquire(
            worker_host_id=self.worker_host.config.worker_host_id,
            run_id=run_id,
            lease_seconds=self.execution_lease_seconds,
            now=now,
        )
        try:
            self._bind_execution_identity(lease_token=lease["lease_token"], run_id=run_id)
            result = self._produce_under_existing_controls(review=review, now=now, run_id=run_id)
        except BaseException:
            # The runner may have started an external process before raising.
            # Never make that execution slot available without termination proof.
            try:
                self.execution_lease_store.quarantine(
                    lease_token=lease["lease_token"],
                    reason="execution_outcome_uncertain",
                )
            except Exception:
                # Preserve the original failure; a still-active lease remains
                # non-reassignable until its expiry triggers quarantine.
                pass
            raise
        self.execution_lease_store.release(lease_token=lease["lease_token"])
        return result

    def _bind_execution_identity(self, *, lease_token: str, run_id: str) -> None:
        worker_id = self.worker_host.config.worker_host_id
        commands = []
        for adapter in (self.backup_verifier, self.rehearsal_runner):
            command = getattr(adapter, "command", None)
            if command is None or not callable(getattr(command, "bind_execution_identity", None)):
                raise TypeError("recovery_sandbox_command_identity_binding_required")
            if all(command is not existing for existing in commands):
                commands.append(command)
        for command in commands:
            command.bind_execution_identity(
                worker_host_id=worker_id, lease_token=lease_token, run_id=run_id,
            )

    def _produce_under_existing_controls(self, *, review: dict, now: datetime | None = None, run_id: str | None = None) -> dict:
        self._require_worker_ready()
        required = ("review_id", "decision", "candidate_sequence", "candidate_head_hash", "assessment_sha256")
        if not isinstance(review, dict) or any(field not in review for field in required):
            raise ValueError("recovery_review_binding_incomplete")
        if review["decision"] != "approved_for_manual_recovery":
            raise ValueError("recovery_review_not_approved")
        if type(review["candidate_sequence"]) is not int or review["candidate_sequence"] < 0:
            raise ValueError("recovery_candidate_sequence_invalid")
        for field in ("candidate_head_hash", "assessment_sha256"):
            if not isinstance(review[field], str) or not re.fullmatch(r"[a-f0-9]{64}", review[field]):
                raise ValueError("recovery_" + field + "_invalid")
        review_id = self._reference(review["review_id"], "review_id")
        current = self._aware(now or datetime.now(timezone.utc), "now")

        backup = self.backup_verifier.verify_backup(review=review)
        if (not isinstance(backup, BackupVerificationResult) or backup.verified is not True
                or backup.independent_source_check is not True):
            raise ValueError("backup_verification_failed")
        backup_ref = self._reference(backup.evidence_ref, "backup_verification_ref")
        if not isinstance(backup.backup_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", backup.backup_digest):
            raise ValueError("backup_digest_invalid")
        backup_at = self._aware(backup.verified_at, "backup_verified_at")
        if backup_at > current:
            raise ValueError("backup_verification_time_invalid")

        self._require_worker_ready()
        rehearsal = self.rehearsal_runner.run_rehearsal(review=review, backup=backup)
        self._require_worker_ready()
        if not isinstance(rehearsal, IsolatedRehearsalResult) or rehearsal.passed is not True:
            raise ValueError("isolated_rehearsal_failed")
        if (rehearsal.isolation_attested is not True
                or rehearsal.production_mutation_performed is not False
                or rehearsal.provider_delivery_attempted is not False):
            raise ValueError("rehearsal_isolation_or_side_effect_invariant_failed")
        environment_ref = self._reference(rehearsal.environment_ref, "isolated_environment_ref")
        if not isinstance(rehearsal.validation_sha256, str) or not re.fullmatch(r"[a-f0-9]{64}", rehearsal.validation_sha256):
            raise ValueError("rehearsal_validation_digest_invalid")
        started = self._aware(rehearsal.started_at, "rehearsal_started_at")
        completed = self._aware(rehearsal.completed_at, "rehearsal_completed_at")
        # The sandbox can run for minutes; compare its completion against
        # wall-clock time after it exits, not the timestamp captured before launch.
        validation_now = current if now is not None else datetime.now(timezone.utc)
        if started < backup_at or completed < started or completed > validation_now:
            raise ValueError("rehearsal_time_window_invalid")
        current = validation_now
        if (completed - started).total_seconds() > self.max_rehearsal_seconds:
            raise ValueError("rehearsal_execution_deadline_exceeded")

        run_id = run_id or str(uuid.uuid4())
        payload = {
            "version": 1, "algorithm": "HMAC-SHA256", "key_id": self.key_id,
            "run_id": run_id, "review_id": review_id,
            "candidate_sequence": review["candidate_sequence"],
            "candidate_head_hash": review["candidate_head_hash"],
            "assessment_sha256": review["assessment_sha256"],
            "backup_verification_ref": backup_ref,
            "backup_verification_sha256": backup.backup_digest,
            "isolated_environment_ref": environment_ref,
            "started_at": started.isoformat(), "completed_at": completed.isoformat(),
            "result": "PASS", "validation_sha256": rehearsal.validation_sha256,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        signature = hmac.new(self.signing_key, canonical, hashlib.sha256).hexdigest()
        content = json.dumps(
            {"payload": payload, "signature": signature},
            sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        ).encode("utf-8")
        digest = hashlib.sha256(content).hexdigest()
        object_key = f"yuki/recovery-rehearsals/{run_id}/evidence.json"
        retention_until = current + timedelta(days=self.retention_days)
        receipt = self.archive.put_immutable(
            object_key=object_key, content=content, retention_until=retention_until,
            content_sha256=digest,
            metadata={"run_id": run_id, "review_id": review_id, "key_id": self.key_id},
        )
        if not isinstance(receipt, dict) or set(receipt) != {
            "object_key", "version_id", "content_sha256", "retention_until",
        }:
            raise ValueError("rehearsal_archive_receipt_invalid")
        if receipt["object_key"] != object_key or receipt["content_sha256"] != digest:
            raise ValueError("rehearsal_archive_receipt_mismatch")
        version_id = receipt["version_id"]
        if not isinstance(version_id, str) or not version_id.strip() or len(version_id) > 512:
            raise ValueError("rehearsal_archive_version_invalid")
        receipt_retention = self._aware(datetime.fromisoformat(receipt["retention_until"].replace("Z", "+00:00")), "receipt_retention")
        provider_retention_value = self.archive.get_retention_until(object_key=object_key, version_id=version_id)
        provider_retention = self._aware(
            provider_retention_value if isinstance(provider_retention_value, datetime)
            else datetime.fromisoformat(provider_retention_value.replace("Z", "+00:00")),
            "provider_retention",
        )
        if receipt_retention != provider_retention or provider_retention < retention_until:
            raise ValueError("rehearsal_archive_retention_invalid")
        readback = self.archive.get(object_key=object_key, version_id=version_id)
        if not isinstance(readback, bytes) or hashlib.sha256(readback).hexdigest() != digest or readback != content:
            raise ValueError("rehearsal_archive_readback_mismatch")
        return {
            "receipt": {
                "object_key": object_key, "version_id": version_id,
                "content_sha256": digest, "retention_until": provider_retention.isoformat(),
            },
            "run_id": run_id, "review_id": review_id, "signer_key_id": self.key_id,
            "candidate_sequence": review["candidate_sequence"],
            "candidate_head_hash": review["candidate_head_hash"],
            "completed_at": completed.isoformat(),
            "verification": "signed_manifest_archived_and_readback_verified",
        }

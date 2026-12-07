"""POSIX subprocess adapter for host-configured recovery rehearsal sandboxes.

The configured launcher is a trusted security boundary (for example, a container
runtime or a dedicated sandbox wrapper). This adapter adds resource limits,
sanitized environment, bounded output, timeout and process-group cleanup; it is
not itself a sandbox and refuses non-POSIX hosts.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import tempfile
from datetime import datetime, timezone
from typing import Sequence

from automation.recovery_rehearsal_producer import (
    BackupVerificationResult,
    IsolatedRehearsalResult,
)


class SandboxedRecoveryCommand:
    def __init__(
        self,
        *,
        argv: Sequence[str],
        isolation_profile_id: str,
        timeout_seconds: int = 900,
        cpu_seconds: int = 600,
        memory_bytes: int = 2 * 1024 * 1024 * 1024,
        file_bytes: int = 16 * 1024 * 1024,
        output_bytes: int = 1024 * 1024,
        executable_paths: Sequence[str] = (),
    ):
        if os.name != "posix":
            raise RuntimeError("recovery_sandbox_requires_posix")
        if not isinstance(argv, (list, tuple)) or not argv or any(
            not isinstance(item, str) or not item or "\x00" in item for item in argv
        ):
            raise ValueError("sandbox_argv_invalid")
        executable = os.path.realpath(argv[0])
        allowed = {os.path.realpath(path) for path in executable_paths}
        if executable not in allowed or not os.path.isabs(argv[0]):
            raise ValueError("sandbox_executable_not_allowlisted")
        if not isinstance(isolation_profile_id, str) or not isolation_profile_id.strip():
            raise ValueError("sandbox_isolation_profile_required")
        for name, value, low, high in (
            ("timeout_seconds", timeout_seconds, 1, 3600),
            ("cpu_seconds", cpu_seconds, 1, 3600),
            ("memory_bytes", memory_bytes, 64 * 1024 * 1024, 16 * 1024 * 1024 * 1024),
            ("file_bytes", file_bytes, 1024, 1024 * 1024 * 1024),
            ("output_bytes", output_bytes, 1024, 16 * 1024 * 1024),
        ):
            if type(value) is not int or not low <= value <= high:
                raise ValueError(name + "_out_of_range")
        self.argv = tuple(argv)
        self.isolation_profile_id = isolation_profile_id
        self.timeout_seconds = timeout_seconds
        self.cpu_seconds = cpu_seconds
        self.memory_bytes = memory_bytes
        self.file_bytes = file_bytes
        self.output_bytes = output_bytes

    def execute(self, request: dict) -> dict:
        import resource

        if not isinstance(request, dict):
            raise ValueError("sandbox_request_invalid")
        payload = json.dumps(request, sort_keys=True, separators=(",", ":")).encode()
        if len(payload) > 256 * 1024:
            raise ValueError("sandbox_request_too_large")
        env = {
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "HOME": "/nonexistent",
            "YUKI_ISOLATION_PROFILE": self.isolation_profile_id,
        }

        def limits():
            resource.setrlimit(resource.RLIMIT_CPU, (self.cpu_seconds, self.cpu_seconds))
            resource.setrlimit(resource.RLIMIT_AS, (self.memory_bytes, self.memory_bytes))
            resource.setrlimit(resource.RLIMIT_FSIZE, (self.file_bytes, self.file_bytes))
            resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
            if hasattr(resource, "RLIMIT_NPROC"):
                resource.setrlimit(resource.RLIMIT_NPROC, (32, 32))

        with tempfile.TemporaryFile() as stdout_file, tempfile.TemporaryFile() as stderr_file:
            process = subprocess.Popen(
                self.argv,
                stdin=subprocess.PIPE,
                stdout=stdout_file,
                stderr=stderr_file,
                env=env,
                cwd="/",
                close_fds=True,
                start_new_session=True,
                preexec_fn=limits,
            )
            try:
                process.communicate(input=payload, timeout=self.timeout_seconds)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.wait()
                raise TimeoutError("recovery_sandbox_timeout") from None
            stdout_file.seek(0)
            output = stdout_file.read(self.output_bytes + 1)
            stderr_file.seek(0)
            error_output = stderr_file.read(min(self.output_bytes, 4096))
            if len(output) > self.output_bytes:
                raise ValueError("recovery_sandbox_output_too_large")
            if process.returncode != 0:
                raise RuntimeError("recovery_sandbox_failed_exit_" + str(process.returncode))
        try:
            result = json.loads(output.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("recovery_sandbox_response_invalid") from None
        if not isinstance(result, dict):
            raise ValueError("recovery_sandbox_response_invalid")
        return result


class SandboxedRecoveryBackupVerifier:
    def __init__(self, command: SandboxedRecoveryCommand):
        self.command = command

    def verify_backup(self, *, review) -> BackupVerificationResult:
        request = {
            "operation": "verify_backup",
            "review_id": review["review_id"],
            "candidate_sequence": review["candidate_sequence"],
            "candidate_head_hash": review["candidate_head_hash"],
            "assessment_sha256": review["assessment_sha256"],
            "isolation_profile_id": self.command.isolation_profile_id,
        }
        result = self.command.execute(request)
        required = {
            "verified", "evidence_ref", "backup_digest", "verified_at",
            "independent_source_check", "isolation_profile_id",
        }
        if set(result) != required or result["isolation_profile_id"] != self.command.isolation_profile_id:
            raise ValueError("backup_sandbox_response_shape_invalid")
        try:
            verified_at = datetime.fromisoformat(result["verified_at"].replace("Z", "+00:00"))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("backup_sandbox_timestamp_invalid") from None
        return BackupVerificationResult(
            verified=result["verified"], evidence_ref=result["evidence_ref"],
            backup_digest=result["backup_digest"], verified_at=verified_at,
            independent_source_check=result["independent_source_check"],
        )


class SandboxedIsolatedRecoveryRehearsalRunner:
    def __init__(self, command: SandboxedRecoveryCommand):
        self.command = command

    def run_rehearsal(self, *, review, backup) -> IsolatedRehearsalResult:
        request = {
            "operation": "rehearse_backup",
            "review_id": review["review_id"],
            "candidate_sequence": review["candidate_sequence"],
            "candidate_head_hash": review["candidate_head_hash"],
            "assessment_sha256": review["assessment_sha256"],
            "backup_verification_ref": backup.evidence_ref,
            "backup_digest": backup.backup_digest,
            "isolation_profile_id": self.command.isolation_profile_id,
            "production_access": False,
            "provider_delivery": False,
        }
        result = self.command.execute(request)
        required = {
            "passed", "environment_ref", "validation_sha256", "started_at",
            "completed_at", "isolation_attested", "production_mutation_performed",
            "provider_delivery_attempted", "isolation_profile_id",
        }
        if set(result) != required or result["isolation_profile_id"] != self.command.isolation_profile_id:
            raise ValueError("rehearsal_sandbox_response_shape_invalid")
        try:
            started = datetime.fromisoformat(result["started_at"].replace("Z", "+00:00"))
            completed = datetime.fromisoformat(result["completed_at"].replace("Z", "+00:00"))
        except (AttributeError, TypeError, ValueError):
            raise ValueError("rehearsal_sandbox_timestamp_invalid") from None
        return IsolatedRehearsalResult(
            passed=result["passed"], environment_ref=result["environment_ref"],
            validation_sha256=result["validation_sha256"], started_at=started,
            completed_at=completed, isolation_attested=result["isolation_attested"],
            production_mutation_performed=result["production_mutation_performed"],
            provider_delivery_attempted=result["provider_delivery_attempted"],
        )

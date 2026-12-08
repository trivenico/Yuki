"""POSIX subprocess adapter for a host-enforced recovery rehearsal sandbox.

The launcher is the security boundary and must enforce the declared image,
filesystem, network, credential and workload resource policies. This module
adds a minimal environment, bounded nonblocking I/O, timeout and process-group
cleanup. It is not itself a container or network sandbox.
"""
from __future__ import annotations

import json
import os
import re
import selectors
import signal
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from automation.recovery_rehearsal_producer import (
    BackupVerificationResult,
    IsolatedRehearsalResult,
)


@dataclass(frozen=True)
class SandboxIsolationProfile:
    profile_id: str
    image_digest: str
    network_disabled: bool
    read_only_root: bool
    production_credentials_absent: bool
    provider_credentials_absent: bool
    cpu_limit: int
    memory_limit_bytes: int
    pids_limit: int
    scratch_limit_bytes: int

    def __post_init__(self):
        if not isinstance(self.profile_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", self.profile_id):
            raise ValueError("sandbox_profile_id_invalid")
        if not isinstance(self.image_digest, str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", self.image_digest):
            raise ValueError("sandbox_image_must_be_digest_pinned")
        for name in ("network_disabled", "read_only_root", "production_credentials_absent", "provider_credentials_absent"):
            if getattr(self, name) is not True:
                raise ValueError("sandbox_profile_" + name + "_required")
        for name, value, low, high in (
            ("cpu_limit", self.cpu_limit, 1, 64),
            ("memory_limit_bytes", self.memory_limit_bytes, 64 * 1024 * 1024, 64 * 1024 * 1024 * 1024),
            ("pids_limit", self.pids_limit, 1, 4096),
            ("scratch_limit_bytes", self.scratch_limit_bytes, 1024 * 1024, 10 * 1024 * 1024 * 1024),
        ):
            if type(value) is not int or not low <= value <= high:
                raise ValueError("sandbox_profile_" + name + "_out_of_range")


class SandboxedRecoveryCommand:
    def __init__(
        self,
        *,
        argv: Sequence[str],
        isolation_profile: SandboxIsolationProfile,
        timeout_seconds: int = 900,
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
        if not isinstance(isolation_profile, SandboxIsolationProfile):
            raise TypeError("sandbox_isolation_profile_required")
        for name, value, low, high in (
            ("timeout_seconds", timeout_seconds, 1, 3600),
            ("output_bytes", output_bytes, 1024, 16 * 1024 * 1024),
        ):
            if type(value) is not int or not low <= value <= high:
                raise ValueError(name + "_out_of_range")
        self.argv = tuple(argv)
        self.profile = isolation_profile
        self.timeout_seconds = timeout_seconds
        self.output_bytes = output_bytes

    def bind_execution_identity(self, *, worker_host_id: str, lease_token: str, run_id: str) -> None:
        """Bind this one-shot container command to a durable lease identity."""
        import hashlib
        for value in (worker_host_id, run_id):
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", value):
                raise ValueError("sandbox_execution_identity_invalid")
        if not isinstance(lease_token, str) or len(lease_token) < 32:
            raise ValueError("sandbox_execution_identity_invalid")
        # A producer may be reused for later sequential runs after the durable
        # lease store has released the prior run. Replace only our reserved labels.
        base_argv = tuple(item for item in self.argv if not item.startswith("--label=io.yuki.recovery."))
        image_index = next((i for i, item in enumerate(base_argv) if "@sha256:" in item), None)
        if image_index is None:
            raise RuntimeError("sandbox_image_argument_missing")
        labels = (
            "--label=io.yuki.recovery.worker=" + worker_host_id,
            "--label=io.yuki.recovery.lease=" + hashlib.sha256(lease_token.encode()).hexdigest(),
            "--label=io.yuki.recovery.run=" + run_id,
        )
        self.argv = base_argv[:image_index] + labels + base_argv[image_index:]

    def execute(self, request: dict) -> dict:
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
            "YUKI_ISOLATION_PROFILE": self.profile.profile_id,
            "YUKI_SANDBOX_IMAGE_DIGEST": self.profile.image_digest,
            "YUKI_SANDBOX_NETWORK_DISABLED": "1",
            "YUKI_SANDBOX_READ_ONLY_ROOT": "1",
            "YUKI_SANDBOX_PRODUCTION_CREDENTIALS": "absent",
            "YUKI_SANDBOX_PROVIDER_CREDENTIALS": "absent",
            "YUKI_SANDBOX_CPU_LIMIT": str(self.profile.cpu_limit),
            "YUKI_SANDBOX_MEMORY_LIMIT_BYTES": str(self.profile.memory_limit_bytes),
            "YUKI_SANDBOX_PIDS_LIMIT": str(self.profile.pids_limit),
            "YUKI_SANDBOX_SCRATCH_LIMIT_BYTES": str(self.profile.scratch_limit_bytes),
        }
        process = subprocess.Popen(
            self.argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            env=env, cwd="/", close_fds=True, start_new_session=True,
        )
        selector = selectors.DefaultSelector()
        stdout = bytearray()
        stderr_size = 0
        pending = memoryview(payload)
        deadline = time.monotonic() + self.timeout_seconds
        try:
            for stream, event in (
                (process.stdin, selectors.EVENT_WRITE),
                (process.stdout, selectors.EVENT_READ),
                (process.stderr, selectors.EVENT_READ),
            ):
                os.set_blocking(stream.fileno(), False)
                selector.register(stream, event)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError("recovery_sandbox_timeout")
                events = selector.select(min(remaining, 0.25))
                for key, _ in events:
                    stream = key.fileobj
                    if stream is process.stdin:
                        try:
                            written = os.write(stream.fileno(), pending[:65536])
                        except BrokenPipeError:
                            written = len(pending)
                        pending = pending[written:]
                        if not pending:
                            selector.unregister(stream)
                            stream.close()
                    else:
                        chunk = os.read(stream.fileno(), 65536)
                        if not chunk:
                            selector.unregister(stream)
                            stream.close()
                        elif stream is process.stdout:
                            stdout.extend(chunk)
                            if len(stdout) > self.output_bytes:
                                raise ValueError("recovery_sandbox_output_too_large")
                        else:
                            stderr_size += len(chunk)
                if process.poll() is not None and process.stdout.closed and process.stderr.closed:
                    break
            try:
                return_code = process.wait(timeout=max(0.01, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise TimeoutError("recovery_sandbox_timeout") from None
            if return_code != 0:
                raise RuntimeError("recovery_sandbox_failed_exit_" + str(return_code))
        except BaseException:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
            raise
        finally:
            selector.close()
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream and not stream.closed:
                    stream.close()
        try:
            result = json.loads(bytes(stdout).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("recovery_sandbox_response_invalid") from None
        if not isinstance(result, dict):
            raise ValueError("recovery_sandbox_response_invalid")
        return result


@dataclass(frozen=True)
class RecoverySandboxWorkerConfig:
    """Host-only settings for a dedicated recovery-sandbox worker.

    This object must be constructed by deployment code, never from an API
    request. The worker host must be isolated from the application host and
    must not expose its container-runtime socket to the application process.
    """
    worker_host_id: str
    dedicated_worker_host: bool
    runtime_executable: str
    allowed_runtime_executables: tuple[str, ...]
    image_reference: str
    profile: SandboxIsolationProfile
    container_argv: tuple[str, ...]
    backup_directory: str | None = None

    def __post_init__(self):
        if not isinstance(self.worker_host_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", self.worker_host_id):
            raise ValueError("recovery_worker_host_id_invalid")
        if self.dedicated_worker_host is not True:
            raise ValueError("recovery_dedicated_worker_host_required")
        if not isinstance(self.allowed_runtime_executables, tuple) or not self.allowed_runtime_executables:
            raise ValueError("recovery_runtime_allowlist_required")
        if not isinstance(self.container_argv, tuple) or not self.container_argv:
            raise ValueError("recovery_container_entrypoint_required")
        # Reuse the launcher as the single source of validation for paths,
        # pinned image digest, profile and fixed container entrypoint.
        ContainerRuntimeSandbox(
            runtime_executable=self.runtime_executable,
            allowed_runtime_executables=self.allowed_runtime_executables,
            image_reference=self.image_reference,
            profile=self.profile,
            container_argv=self.container_argv,
            backup_directory=self.backup_directory,
        )

    def build_launcher(self) -> "ContainerRuntimeSandbox":
        return ContainerRuntimeSandbox(
            runtime_executable=self.runtime_executable,
            allowed_runtime_executables=self.allowed_runtime_executables,
            image_reference=self.image_reference,
            profile=self.profile,
            container_argv=self.container_argv,
            backup_directory=self.backup_directory,
        )


class ContainerRuntimeSandbox:
    """Build a fixed Docker/Podman run command from trusted host configuration.

    No request or API field can change the image, mount, runtime flags or
    container entrypoint. The host must provision a dedicated daemon/runtime
    and keep its socket and credentials inaccessible to the application.
    """

    def __init__(
        self,
        *,
        runtime_executable: str,
        allowed_runtime_executables: Sequence[str],
        image_reference: str,
        profile: SandboxIsolationProfile,
        container_argv: Sequence[str],
        backup_directory: str | None = None,
    ):
        if not isinstance(profile, SandboxIsolationProfile):
            raise TypeError("sandbox_isolation_profile_required")
        if (
            not isinstance(image_reference, str)
            or not image_reference.endswith("@" + profile.image_digest)
            or image_reference.count("@") != 1
            or not image_reference.split("@", 1)[0]
            or any(character.isspace() for character in image_reference)
        ):
            raise ValueError("sandbox_image_reference_digest_mismatch")
        if not isinstance(container_argv, (list, tuple)) or not container_argv:
            raise ValueError("sandbox_container_argv_required")
        if any(not isinstance(arg, str) or not arg or "\x00" in arg for arg in container_argv):
            raise ValueError("sandbox_container_argv_invalid")
        executable = os.path.realpath(runtime_executable)
        allowed = {os.path.realpath(path) for path in allowed_runtime_executables}
        if not os.path.isabs(runtime_executable) or executable not in allowed:
            raise ValueError("sandbox_runtime_executable_not_allowlisted")
        self.runtime_executable = executable
        self.allowed_runtime_executables = tuple(allowed_runtime_executables)
        self.image_reference = image_reference
        self.profile = profile
        self.container_argv = tuple(container_argv)
        self.backup_directory = None
        if backup_directory is not None:
            if not os.path.isabs(backup_directory) or not os.path.isdir(backup_directory):
                raise ValueError("sandbox_backup_mount_must_be_existing_directory")
            self.backup_directory = os.path.realpath(backup_directory)

    def build_argv(self, *, worker_host_id: str | None = None, lease_token: str | None = None, run_id: str | None = None) -> tuple[str, ...]:
        profile = self.profile
        identity = (worker_host_id, lease_token, run_id)
        if any(value is not None for value in identity):
            if not all(isinstance(value, str) and value for value in identity):
                raise ValueError("sandbox_execution_identity_incomplete")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", worker_host_id) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", run_id) or len(lease_token) < 32:
                raise ValueError("sandbox_execution_identity_invalid")
        args = [
            self.runtime_executable, "run", "--pull=never",
            "--network=none", "--read-only", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--pids-limit=" + str(profile.pids_limit),
            "--memory=" + str(profile.memory_limit_bytes),
            "--cpus=" + str(profile.cpu_limit),
            "--user=65532:65532", "--ipc=private", "--uts=private",
            "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=" + str(profile.scratch_limit_bytes),
        ]
        if worker_host_id is not None:
            import hashlib
            args.extend([
                "--label=io.yuki.recovery.worker=" + worker_host_id,
                "--label=io.yuki.recovery.lease=" + hashlib.sha256(lease_token.encode()).hexdigest(),
                "--label=io.yuki.recovery.run=" + run_id,
            ])
        if self.backup_directory is not None:
            args.append(
                "--mount=type=bind,src=" + self.backup_directory + ",dst=/backup,readonly"
            )
        args.extend([self.image_reference, *self.container_argv])
        return tuple(args)

    def create_command(
        self, *, timeout_seconds: int = 900, output_bytes: int = 1024 * 1024
    ) -> SandboxedRecoveryCommand:
        return SandboxedRecoveryCommand(
            argv=self.build_argv(),
            isolation_profile=self.profile,
            timeout_seconds=timeout_seconds,
            output_bytes=output_bytes,
            executable_paths=self.allowed_runtime_executables,
        )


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
            "isolation_profile_id": self.command.profile.profile_id,
        }
        result = self.command.execute(request)
        required = {
            "verified", "evidence_ref", "backup_digest", "verified_at",
            "independent_source_check", "isolation_profile_id",
        }
        if set(result) != required or result["isolation_profile_id"] != self.command.profile.profile_id:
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
            "isolation_profile_id": self.command.profile.profile_id,
            "production_access": False,
            "provider_delivery": False,
        }
        result = self.command.execute(request)
        required = {
            "passed", "environment_ref", "validation_sha256", "started_at",
            "completed_at", "isolation_attested", "production_mutation_performed",
            "provider_delivery_attempted", "isolation_profile_id",
        }
        if set(result) != required or result["isolation_profile_id"] != self.command.profile.profile_id:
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



class RecoverySandboxWorkerHost:
    """Host-supervised gate for a dedicated recovery sandbox runtime.

    This service belongs only on the dedicated worker host. It verifies that
    the configured runtime responds and that the exact digest-pinned image is
    already present before exposing a rehearsal command. It is deliberately
    not wired into the application API or ASGI lifecycle.
    """

    def __init__(self, config: RecoverySandboxWorkerConfig, *, probe_timeout_seconds: int = 15, execution_lease_store=None, termination_supervisor=None, recovery_coordinator=None):
        if not isinstance(config, RecoverySandboxWorkerConfig):
            raise TypeError("recovery_sandbox_worker_config_required")
        if type(probe_timeout_seconds) is not int or not 1 <= probe_timeout_seconds <= 60:
            raise ValueError("recovery_sandbox_probe_timeout_out_of_range")
        if execution_lease_store is not None and not callable(getattr(execution_lease_store, "quarantine_if_expired", None)):
            raise TypeError("recovery_execution_lease_store_invalid")
        self.config = config
        if termination_supervisor is not None and getattr(termination_supervisor, "worker_host_id", None) != config.worker_host_id:
            raise ValueError("recovery_termination_supervisor_host_mismatch")
        self.execution_lease_store = execution_lease_store
        if recovery_coordinator is not None and (not callable(getattr(recovery_coordinator, "prepare", None)) or not callable(getattr(recovery_coordinator, "approve_and_clear", None))):
            raise TypeError("recovery_execution_coordinator_invalid")
        if recovery_coordinator is not None and (getattr(recovery_coordinator, "lease_store", None) is not execution_lease_store or getattr(recovery_coordinator, "worker_host_id", None) != config.worker_host_id):
            raise ValueError("recovery_execution_coordinator_binding_mismatch")
        self.termination_supervisor = termination_supervisor
        self.recovery_coordinator = recovery_coordinator
        self.probe_timeout_seconds = probe_timeout_seconds
        self._ready = False
        self._last_error = "not_started"
        self._runtime_version = None

    def start(self) -> dict:
        """Perform bounded runtime and local-image checks; fail closed."""
        self._ready = False
        self._last_error = "runtime_probe_failed"
        if self.execution_lease_store is not None:
            lease = self.execution_lease_store.quarantine_if_expired()
            if lease["state"] in ("active", "quarantined"):
                self._last_error = "recovery_execution_lease_" + lease["state"]
                return self.health
        env = {
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "HOME": "/nonexistent",
        }
        try:
            version = subprocess.run(
                [self.config.runtime_executable, "version", "--format", "{{json .}}"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=env, cwd="/", close_fds=True, timeout=self.probe_timeout_seconds,
                check=True, text=True,
            )
            version_data = json.loads(version.stdout)
            if not isinstance(version_data, dict):
                raise ValueError("runtime_version_response_invalid")
            image = subprocess.run(
                [self.config.runtime_executable, "image", "inspect", "--format", "{{json .RepoDigests}}",
                 self.config.image_reference],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=env, cwd="/", close_fds=True, timeout=self.probe_timeout_seconds,
                check=True, text=True,
            )
            repo_digests = json.loads(image.stdout)
            if not isinstance(repo_digests, list) or self.config.image_reference not in repo_digests:
                raise ValueError("recovery_image_digest_not_locally_verified")
            self._runtime_version = str(version_data.get("Version") or version_data.get("Client", {}).get("Version") or "available")[:80]
            self._ready = True
            self._last_error = None
        except subprocess.TimeoutExpired:
            self._last_error = "runtime_probe_timeout"
        except (subprocess.SubprocessError, OSError):
            self._last_error = "runtime_unavailable"
        except (ValueError, TypeError, json.JSONDecodeError):
            self._last_error = "runtime_image_verification_failed"
        return self.health

    def stop(self) -> None:
        if self.execution_lease_store is not None:
            lease = self.execution_lease_store.quarantine_if_expired()
            if lease["state"] in ("active", "quarantined"):
                raise RuntimeError("recovery_execution_lease_" + lease["state"])
        self._ready = False
        self._last_error = "stopped"

    @property
    def health(self) -> dict:
        return {
            "status": "ready" if self._ready else "not_ready",
            "worker_host_id": self.config.worker_host_id,
            "runtime": self.config.runtime_executable,
            "runtime_version": self._runtime_version,
            "image_digest": self.config.profile.image_digest,
            "isolation_profile_id": self.config.profile.profile_id,
            "last_error_code": self._last_error,
            "execution_lease_state": (self.execution_lease_store.health().get("state")
                                      if self.execution_lease_store is not None else "not_configured"),
        }

    def prepare_quarantined_recovery(self, *, evidence_ref: str):
        if self.recovery_coordinator is None:
            raise RuntimeError("recovery_execution_coordinator_not_configured")
        return self.recovery_coordinator.prepare(evidence_ref=evidence_ref)

    def approve_quarantined_recovery(self, *, prepared, actor_id: str, now=None) -> dict:
        if self.recovery_coordinator is None:
            raise RuntimeError("recovery_execution_coordinator_not_configured")
        return self.recovery_coordinator.approve_and_clear(
            prepared=prepared, actor_id=actor_id, now=now,
        )

    def reconcile_quarantined_execution(self, *, evidence_ref: str):
        """Stop and verify only the currently quarantined lease/run on this host."""
        if self.execution_lease_store is None or self.termination_supervisor is None:
            raise RuntimeError("recovery_termination_supervisor_not_configured")
        binding = self.execution_lease_store.quarantined_execution_identity_for_host_supervisor()
        if binding["worker_host_id"] != self.config.worker_host_id:
            raise RuntimeError("recovery_quarantined_worker_host_mismatch")
        receipt = self.termination_supervisor.terminate_and_attest(
            lease_token=binding["lease_token"], run_id=binding["run_id"],
            evidence_ref=evidence_ref,
        )
        return self.termination_supervisor.verify_receipt(
            receipt, lease_token=binding["lease_token"], run_id=binding["run_id"],
        )

    def create_command(self, *, timeout_seconds: int = 900, output_bytes: int = 1024 * 1024) -> SandboxedRecoveryCommand:
        if not self._ready:
            raise RuntimeError("recovery_sandbox_worker_not_ready")
        return self.config.build_launcher().create_command(
            timeout_seconds=timeout_seconds, output_bytes=output_bytes
        )

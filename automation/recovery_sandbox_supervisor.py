"""Host-only Docker/Podman supervisor for exact recovery-run termination.

This adapter never accepts arbitrary container IDs or commands. It selects only
containers carrying the dedicated Yuki worker, lease-digest and run labels.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import subprocess
from datetime import datetime, timezone
from typing import Callable

from automation.recovery_sandbox_termination import RecoverySandboxTerminationVerifier


class ContainerRuntimeRecoverySupervisor:
    LABEL_WORKER = "io.yuki.recovery.worker"
    LABEL_LEASE = "io.yuki.recovery.lease"
    LABEL_RUN = "io.yuki.recovery.run"

    def __init__(
        self, *, runtime_executable: str, allowed_runtime_executables: tuple[str, ...],
        worker_host_id: str, expected_image_reference: str,
        signing_key_id: str, signing_key: bytes,
        command_runner: Callable | None = None, process_checker: Callable | None = None,
        command_timeout_seconds: int = 30, stop_grace_seconds: int = 10,
    ):
        import os
        executable = os.path.realpath(runtime_executable)
        allowed = {os.path.realpath(item) for item in allowed_runtime_executables}
        if not os.path.isabs(runtime_executable) or executable not in allowed:
            raise ValueError("recovery_supervisor_runtime_not_allowlisted")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", worker_host_id):
            raise ValueError("recovery_supervisor_worker_id_invalid")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", signing_key_id):
            raise ValueError("recovery_supervisor_key_id_invalid")
        if not isinstance(signing_key, bytes) or len(signing_key) < 32:
            raise ValueError("recovery_supervisor_signing_key_too_short")
        if type(command_timeout_seconds) is not int or not 1 <= command_timeout_seconds <= 120:
            raise ValueError("recovery_supervisor_timeout_invalid")
        if type(stop_grace_seconds) is not int or not 1 <= stop_grace_seconds <= 60:
            raise ValueError("recovery_supervisor_stop_grace_invalid")
        self.runtime_executable = executable
        if not isinstance(expected_image_reference, str) or "@" not in expected_image_reference or not re.search(r"@sha256:[a-f0-9]{64}$", expected_image_reference):
            raise ValueError("recovery_supervisor_image_reference_not_digest_pinned")
        self.worker_host_id = worker_host_id
        self.expected_image_reference = expected_image_reference
        self.signing_key_id = signing_key_id
        self._key = signing_key
        if not callable(process_checker):
            raise TypeError("recovery_supervisor_process_checker_required")
        self._runner = command_runner or subprocess.run
        self._process_checker = process_checker
        self.timeout = command_timeout_seconds
        self.stop_grace = stop_grace_seconds

    @staticmethod
    def lease_digest(lease_token: str) -> str:
        if not isinstance(lease_token, str) or len(lease_token) < 32:
            raise ValueError("recovery_supervisor_lease_token_invalid")
        return hashlib.sha256(lease_token.encode()).hexdigest()

    def _run(self, *args: str, max_output_bytes: int = 262_144) -> str:
        if type(max_output_bytes) is not int or not 1 <= max_output_bytes <= 1_048_576:
            raise ValueError("recovery_supervisor_output_limit_invalid")
        result = self._runner(
            [self.runtime_executable, *args], capture_output=True, text=True,
            timeout=self.timeout, check=False,
        )
        if result.returncode != 0:
            raise RuntimeError("recovery_supervisor_runtime_command_failed")
        if not isinstance(result.stdout, str):
            raise RuntimeError("recovery_supervisor_runtime_output_invalid")
        try:
            output_size = len(result.stdout.encode("utf-8", errors="strict"))
        except UnicodeError:
            raise RuntimeError("recovery_supervisor_runtime_output_invalid") from None
        if output_size > max_output_bytes:
            raise RuntimeError("recovery_supervisor_runtime_output_exceeded_limit")
        return result.stdout

    def _matching_ids(self, lease_digest: str, run_id: str) -> list[str]:
        output = self._run(
            "ps", "-a", "-q", "--filter", "label=" + self.LABEL_WORKER + "=" + self.worker_host_id,
            "--filter", "label=" + self.LABEL_LEASE + "=" + lease_digest,
            "--filter", "label=" + self.LABEL_RUN + "=" + run_id,
        )
        ids = [line.strip() for line in output.splitlines() if line.strip()]
        if any(not re.fullmatch(r"[A-Fa-f0-9]{12,64}", item) for item in ids):
            raise RuntimeError("recovery_supervisor_container_id_invalid")
        return sorted(set(ids))

    def _inspect(self, container_ids: list[str], *, lease_digest: str, run_id: str) -> list[dict]:
        if not container_ids:
            return []
        output = self._run("inspect", *container_ids, max_output_bytes=262_144)

        def reject_duplicate_keys(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError("duplicate JSON object key")
                result[key] = value
            return result

        try:
            records = json.loads(output, object_pairs_hook=reject_duplicate_keys)
        except (TypeError, ValueError):
            raise RuntimeError("recovery_supervisor_inspect_invalid_json") from None
        if not isinstance(records, list) or len(records) != len(container_ids):
            raise RuntimeError("recovery_supervisor_inspect_count_mismatch")
        inspected_ids = []
        for record in records:
            if not isinstance(record, dict):
                raise RuntimeError("recovery_supervisor_inspect_record_invalid")
            config = record.get("Config") or {}
            labels = config.get("Labels") or {}
            state = record.get("State") or {}
            configured_image = config.get("Image")
            container_id = record.get("Id")
            if not isinstance(container_id, str) or not re.fullmatch(r"[A-Fa-f0-9]{12,64}", container_id):
                raise RuntimeError("recovery_supervisor_inspect_container_id_invalid")
            inspected_ids.append(container_id)
            if (labels.get(self.LABEL_WORKER) != self.worker_host_id
                    or labels.get(self.LABEL_LEASE) != lease_digest
                    or labels.get(self.LABEL_RUN) != run_id
                    or configured_image != self.expected_image_reference
                    or type(state.get("Running")) is not bool):
                raise RuntimeError("recovery_supervisor_container_identity_mismatch")
        if sorted(inspected_ids) != sorted(container_ids):
            raise RuntimeError("recovery_supervisor_inspect_identity_set_mismatch")
        return records

    def terminate_and_attest(self, *, lease_token: str, run_id: str, evidence_ref: str) -> dict:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", run_id):
            raise ValueError("recovery_supervisor_run_id_invalid")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/#-]{0,299}", evidence_ref):
            raise ValueError("recovery_supervisor_evidence_ref_invalid")
        digest = self.lease_digest(lease_token)
        ids = self._matching_ids(digest, run_id)
        records = self._inspect(ids, lease_digest=digest, run_id=run_id)
        running = [record["Id"] for record in records if record["State"]["Running"]]
        if running:
            # IDs come exclusively from the exact trusted label query and are
            # revalidated by inspect immediately before the stop request.
            self._run("stop", "--time", str(self.stop_grace), *running)
        # Re-query and inspect; never infer termination from stop's exit code.
        remaining_ids = self._matching_ids(digest, run_id)
        remaining = self._inspect(remaining_ids, lease_digest=digest, run_id=run_id)
        if any(record["State"]["Running"] for record in remaining):
            raise RuntimeError("recovery_supervisor_container_still_running")
        # The host process checker must independently confirm no process remains
        # for this exact worker/lease/run; container state alone is insufficient.
        if self._process_checker(self.worker_host_id, digest, run_id) is not True:
            raise RuntimeError("recovery_supervisor_matching_process_remains")
        # A second all-containers query detects a newly appearing or still-running
        # matching container, including containers that exited during stop.
        final_ids = self._matching_ids(digest, run_id)
        final_records = self._inspect(final_ids, lease_digest=digest, run_id=run_id)
        if any(record["State"]["Running"] for record in final_records):
            raise RuntimeError("recovery_supervisor_matching_container_remains")
        payload = {
            "version": 1, "algorithm": "HMAC-SHA256", "key_id": self.signing_key_id,
            "worker_host_id": self.worker_host_id, "lease_token_sha256": digest,
            "run_id": run_id, "evidence_ref": evidence_ref,
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "no_matching_processes": True,
            "no_matching_containers": True,
        }
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        signature = hmac.new(self._key, canonical.encode(), hashlib.sha256).hexdigest()
        return {"payload": payload, "signature": signature}

    def verify_receipt(self, receipt: dict, *, lease_token: str, run_id: str):
        return RecoverySandboxTerminationVerifier(
            worker_host_id=self.worker_host_id,
            signing_keys={self.signing_key_id: self._key},
        ).verify(receipt, lease_token=lease_token, expected_run_id=run_id)

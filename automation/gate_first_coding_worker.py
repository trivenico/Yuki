"""Trusted composition for one gate-first coding worker.

This is an integration primitive: production callers must supply operator-owned
spec/profile registries and an immutable evidence persistence implementation.
No model-controlled value is treated as authority.
"""
from __future__ import annotations

import hashlib
import re
import time
from typing import Callable, Mapping

from automation.agent_execution_spec import AgentExecutionSpec
from automation.task_lease_guard import TaskLeaseGuard
from automation.task_runtime import TaskRecord, TaskRuntime
from core.gate_first_sandbox_executor import GateFirstDockerSandboxExecutor
from core.sandbox_executor import SandboxExecutionResult, SandboxExecutionProfile


class ReviewEvidencePersister:
    """Persist bounded text output in the immutable owner-scoped evidence vault."""

    def __init__(self, evidence_store, *, media_type: str = "text/plain") -> None:
        if not callable(getattr(evidence_store, "register", None)):
            raise TypeError("evidence_store must provide register()")
        if media_type not in {"text/plain", "text/markdown"}:
            raise ValueError("coding execution evidence must be plain text or Markdown")
        self.evidence_store = evidence_store
        self.media_type = media_type

    def __call__(self, task: TaskRecord, result: SandboxExecutionResult) -> Mapping[str, str | int]:
        content = b"stdout:" + bytes([10]) + result.stdout + bytes([10]) + b"stderr:" + bytes([10]) + result.stderr
        return self.persist_content(task, content)

    def persist_content(self, task: TaskRecord, content: bytes) -> Mapping[str, str | int]:
        if not isinstance(content, bytes) or not content or len(content) > 2 * 1024 * 1024:
            raise ValueError("execution evidence content must be bounded non-empty bytes")
        evidence = self.evidence_store.register(
            actor_id=task.owner_id, source_task_id=task.task_id,
            content=content, media_type=self.media_type,
        )
        return {
            "reference": evidence.evidence_ref,
            "source_task_id": evidence.source_task_id,
            "sha256": evidence.sha256,
            "media_type": evidence.media_type,
            "size_bytes": evidence.size_bytes,
        }


class GateFirstCodingWorkerError(RuntimeError):
    """The worker could not safely complete an executable task."""


class ExecutionEvidenceRecovery:
    """Promote staged output for a succeeded task and attach its evidence event."""

    def __init__(self, *, runtime: TaskRuntime, actor_id: str,
                 evidence_stager, evidence_persister: ReviewEvidencePersister) -> None:
        if not isinstance(runtime, TaskRuntime):
            raise TypeError("runtime must be a TaskRuntime")
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200:
            raise ValueError("actor_id must be bounded non-empty text")
        if not callable(getattr(evidence_stager, "get_for_succeeded_task", None)):
            raise TypeError("evidence_stager must provide get_for_succeeded_task()")
        if not callable(getattr(evidence_persister, "persist_content", None)):
            raise TypeError("evidence_persister must provide persist_content()")
        self.runtime = runtime
        self.actor_id = actor_id.strip()
        self.evidence_stager = evidence_stager
        self.evidence_persister = evidence_persister

    @staticmethod
    def _matches_event(events, receipt: Mapping[str, str | int]) -> bool:
        return any(
            event.kind == "task.evidence.registered"
            and event.payload.get("reference") == receipt.get("reference")
            and event.payload.get("sha256") == receipt.get("sha256")
            and event.payload.get("media_type") == receipt.get("media_type")
            and event.payload.get("size_bytes") == receipt.get("size_bytes")
            for event in events
        )

    def recover(self, *, owner_id: str, task_id: str) -> TaskRecord:
        task = self.runtime.get(actor_id=self.actor_id, task_id=task_id)
        if task.state != "succeeded" or task.owner_id != owner_id:
            raise GateFirstCodingWorkerError("only the exact owner's succeeded task can be recovered")
        staged = self.evidence_stager.get_for_succeeded_task(
            actor_id=owner_id, task_id=task_id,
        )
        # Reject a conflicting attachment before writing another immutable
        # vault object. A matching digest/size/media type is eligible for
        # deterministic re-promotion and is checked against the full receipt
        # reference below.
        prior_events = self.runtime.events(actor_id=self.actor_id, task_id=task_id)
        prior_evidence = [
            event for event in prior_events
            if event.kind == "task.evidence.registered"
        ]
        if prior_evidence:
            expected_media_type = self.evidence_persister.media_type
            if any(
                event.payload.get("sha256") != staged.sha256
                or event.payload.get("size_bytes") != staged.size_bytes
                or event.payload.get("media_type") != expected_media_type
                for event in prior_evidence
            ):
                raise GateFirstCodingWorkerError(
                    "task already has a conflicting evidence attachment"
                )
        receipt = self.evidence_persister.persist_content(task, staged.content)
        reference = receipt.get("reference")
        digest = receipt.get("sha256")
        media_type = receipt.get("media_type")
        size_bytes = receipt.get("size_bytes")
        if (
            not isinstance(reference, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,64}", reference)
            or receipt.get("source_task_id") != task_id
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)
            or not isinstance(media_type, str)
            or type(size_bytes) is not int or not 1 <= size_bytes <= 2 * 1024 * 1024
            or digest != staged.sha256 or size_bytes != staged.size_bytes
        ):
            raise GateFirstCodingWorkerError("recovered evidence receipt failed task or digest binding")
        events = self.runtime.events(actor_id=self.actor_id, task_id=task_id)
        if any(event.kind == "task.evidence.registered" for event in events):
            if self._matches_event(events, receipt):
                return self.runtime.get(actor_id=self.actor_id, task_id=task_id)
            raise GateFirstCodingWorkerError("task already has a different evidence attachment")
        try:
            return self.runtime.record_completed_evidence(
                actor_id=self.actor_id, task_id=task_id,
                expected_version=task.version, reference=reference,
                sha256=digest, media_type=media_type, size_bytes=size_bytes,
            )
        except Exception:
            # A concurrent recovery may have committed the identical immutable
            # receipt. Accept only that exact journaled result.
            latest = self.runtime.get(actor_id=self.actor_id, task_id=task_id)
            latest_events = self.runtime.events(actor_id=self.actor_id, task_id=task_id)
            if self._matches_event(latest_events, receipt):
                return latest
            raise


class GateFirstCodingWorker:
    """Claim, execute, persist evidence, and finalize one approved coding task."""

    def __init__(
        self,
        *,
        runtime: TaskRuntime,
        actor_id: str,
        executor: GateFirstDockerSandboxExecutor,
        profile_resolver: Callable[[AgentExecutionSpec, str], SandboxExecutionProfile],
        evidence_persister: Callable[[TaskRecord, SandboxExecutionResult], Mapping[str, str]],
        evidence_stager,
        lease_seconds: int = 90,
        renew_before_seconds: int = 30,
    ) -> None:
        if not isinstance(runtime, TaskRuntime):
            raise TypeError("runtime must be a TaskRuntime")
        if not callable(getattr(executor, "execute", None)):
            raise TypeError("executor must provide a callable execute method")
        if not callable(profile_resolver) or not callable(evidence_persister):
            raise TypeError("trusted profile and evidence callbacks are required")
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200:
            raise ValueError("actor_id must be bounded non-empty text")
        if type(lease_seconds) is not int or not 30 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be between 30 and 3600")
        if type(renew_before_seconds) is not int or not 1 <= renew_before_seconds < lease_seconds:
            raise ValueError("renew_before_seconds must be less than lease_seconds")
        if runtime.execution_spec_resolver is None:
            raise ValueError("a trusted execution-spec resolver is required")
        self.runtime = runtime
        self.actor_id = actor_id.strip()
        self.executor = executor
        self.profile_resolver = profile_resolver
        self.evidence_persister = evidence_persister
        if (
            not callable(getattr(evidence_stager, "stage", None))
            or not callable(getattr(evidence_stager, "get_for_succeeded_task", None))
        ):
            raise TypeError("evidence_stager must provide stage() and get_for_succeeded_task()")
        self.evidence_stager = evidence_stager
        self.lease_seconds = lease_seconds
        self.renew_before_seconds = renew_before_seconds

    def run_once(self) -> TaskRecord | None:
        task = self.runtime.claim_next_executable(
            actor_id=self.actor_id,
            worker_id=self.actor_id,
            lease_seconds=self.lease_seconds,
        )
        if task is None:
            return None
        return self._run_claimed(task)

    def run_mission_once(
        self, *, missions, owner_id: str, mission_id: str,
        subtask_id: str, specialist_id: str, task_id: str,
    ) -> TaskRecord:
        """Execute the exact executable task atomically claimed for a mission."""
        task = self.runtime.claim_mission_executable_task(
            missions=missions, actor_id=self.actor_id, owner_id=owner_id,
            mission_id=mission_id, subtask_id=subtask_id,
            specialist_id=specialist_id, task_id=task_id,
            worker_id=self.actor_id, lease_seconds=self.lease_seconds,
        )
        return self._run_claimed(task)

    def _run_claimed(self, task: TaskRecord) -> TaskRecord:
        try:
            spec = self.runtime.execution_spec_resolver(task.agent_execution_spec_id)
            if not isinstance(spec, AgentExecutionSpec) or spec.spec_id != task.agent_execution_spec_id:
                raise GateFirstCodingWorkerError("trusted execution spec resolution failed")
            digest = hashlib.sha256(
                __import__("json").dumps(
                    spec.to_dict(), ensure_ascii=False, sort_keys=True,
                    separators=(",", ":"), allow_nan=False,
                ).encode("utf-8")
            ).hexdigest()
            if digest != task.agent_execution_spec_sha256:
                raise GateFirstCodingWorkerError("execution spec digest changed after claim")
            profile = self.profile_resolver(spec, digest)
            if not isinstance(profile, SandboxExecutionProfile) or profile.spec_id != spec.spec_id:
                raise GateFirstCodingWorkerError("trusted sandbox profile resolution failed")

            guard = TaskLeaseGuard(
                self.runtime, actor_id=self.actor_id, task_id=task.task_id,
                worker_id=self.actor_id, expected_owner_id=task.owner_id,
                lease_seconds=self.lease_seconds,
                renew_before_seconds=self.renew_before_seconds,
            )
            current = task
            started_at = time.monotonic()

            def lifecycle(kind: str, container_id: str, result: SandboxExecutionResult | None) -> None:
                nonlocal current
                elapsed = max(0.0, time.monotonic() - started_at)
                if kind == "task.sandbox.started":
                    payload = {"container_id": container_id}
                else:
                    cancelled = kind == "task.sandbox.cancelled" or (result is not None and result.cancelled)
                    payload = {
                        "container_id": container_id,
                        "duration_seconds": result.duration_seconds if result is not None else elapsed,
                        "exit_code": result.exit_code if result is not None else -1,
                        "timed_out": result.timed_out if result is not None else False,
                        "output_truncated": result.output_truncated if result is not None else False,
                        "cancelled": cancelled,
                    }
                    if result is not None:
                        payload["stdout_sha256"] = hashlib.sha256(result.stdout).hexdigest()
                        payload["stderr_sha256"] = hashlib.sha256(result.stderr).hexdigest()
                current = self.runtime.record_sandbox_lifecycle(
                    actor_id=self.actor_id, task_id=task.task_id,
                    worker_id=self.actor_id, expected_version=current.version,
                    kind=kind, payload=payload,
                )

            result = self.executor.execute(
                task=task, worker_id=self.actor_id, execution_spec=spec,
                profile=profile, cancellation_check=guard,
                lifecycle_callback=lifecycle,
            )
            # Preserve bounded output before the irreversible success transition.
            # If evidence registration or event attachment fails, an authorized
            # recovery can retrieve these immutable bytes without rerunning work.
            staged_content = (b"stdout:" + bytes([10]) + result.stdout
                              + bytes([10]) + b"stderr:" + bytes([10]) + result.stderr)
            self.evidence_stager.stage(
                owner_id=task.owner_id, task_id=task.task_id,
                content=staged_content,
            )
            completed = self.runtime.complete(
                actor_id=self.actor_id, task_id=task.task_id,
                expected_version=current.version, worker_id=self.actor_id,
                result={
                    "status": "succeeded",
                    "container_id": result.container_id,
                    "exit_code": result.exit_code,
                    "duration_seconds": result.duration_seconds,
                    "stdout_sha256": hashlib.sha256(result.stdout).hexdigest(),
                    "stderr_sha256": hashlib.sha256(result.stderr).hexdigest(),
                },
            )
            # ReviewEvidenceStore intentionally accepts only succeeded source
            # tasks. Persist after the terminal transition, then attach a
            # single immutable reference event to the completed task.
            evidence = self.evidence_persister(completed, result)
            if not isinstance(evidence, Mapping):
                raise GateFirstCodingWorkerError("evidence persister returned an invalid receipt")
            reference = evidence.get("reference")
            source_task_id = evidence.get("source_task_id")
            evidence_sha256 = evidence.get("sha256")
            media_type = evidence.get("media_type")
            size_bytes = evidence.get("size_bytes")
            if (
                not isinstance(reference, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,64}", reference)
                or source_task_id != task.task_id
                or not isinstance(evidence_sha256, str)
                or len(evidence_sha256) != 64
                or any(c not in "0123456789abcdef" for c in evidence_sha256)
                or not isinstance(media_type, str)
                or type(size_bytes) is not int or not 1 <= size_bytes <= 2 * 1024 * 1024
            ):
                raise GateFirstCodingWorkerError("evidence persister receipt is invalid")
            return self.runtime.record_completed_evidence(
                actor_id=self.actor_id, task_id=task.task_id,
                expected_version=completed.version, reference=reference,
                sha256=evidence_sha256, media_type=media_type, size_bytes=size_bytes,
            )
        except Exception as exc:
            try:
                latest = self.runtime.get(actor_id=self.actor_id, task_id=task.task_id)
                if latest.state == "running" and latest.lease_owner == self.actor_id:
                    self.runtime.fail(
                        actor_id=self.actor_id, task_id=task.task_id,
                        expected_version=latest.version, worker_id=self.actor_id,
                        error_code="gate_first_execution_failed",
                    )
            except Exception:
                # Lease loss or a failed journal write is left for the durable
                # recovery/reconciliation path; never claim a successful finish.
                pass
            if isinstance(exc, GateFirstCodingWorkerError):
                raise
            raise GateFirstCodingWorkerError("gate-first coding task failed") from exc

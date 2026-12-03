"""Tenant-scoped specialist worker using the owned workflow adapter.

This worker intentionally has no legacy/global queue fallback. It claims only
for one trusted TaskOwnerContext and completes through a task-bound runtime.
Handlers remain text-only and side-effect-free.
"""
from __future__ import annotations

import threading
from typing import Any, Callable, Mapping

from automation.specialist_result import SpecialistResult
from automation.specialist_worker import _AGENT_ID, _MAX_OUTPUT_CHARS, SpecialistTaskWorker
from automation.task_ownership import TaskOwnerContext
from automation.task_runtime import TaskRecord
from automation.tenant_task_runtime import TenantTaskRuntime
from automation.tenant_workflow_store import TenantWorkflowRunStore


class TenantSpecialistTaskWorker:
    """Execute one task from exactly one trusted tenant/principal queue."""

    def __init__(
        self,
        store: TenantWorkflowRunStore,
        *,
        owner: TaskOwnerContext,
        worker_id: str,
        service_actor_id: str,
        authorize: Callable[[str, str, str], bool],
        handlers: Mapping[str, Any],
        lease_seconds: int = 300,
    ) -> None:
        if not isinstance(store, TenantWorkflowRunStore):
            raise TypeError("store must be a TenantWorkflowRunStore.")
        if type(owner) is not TaskOwnerContext:
            raise TypeError("trusted TaskOwnerContext is required.")
        for value, name in ((worker_id, "worker_id"), (service_actor_id, "service_actor_id")):
            if not isinstance(value, str) or not value.strip() or len(value) > 200 or "\x00" in value:
                raise ValueError(f"{name} must be bounded non-empty text.")
        if not callable(authorize):
            raise TypeError("authorize must be callable.")
        if not isinstance(handlers, Mapping) or not handlers:
            raise ValueError("at least one explicit specialist handler is required.")
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600:
            raise ValueError("lease_seconds must be an integer from 1 to 3600.")
        validated = {}
        for agent_id, handler in handlers.items():
            if not isinstance(agent_id, str) or not _AGENT_ID.fullmatch(agent_id):
                raise ValueError("handler IDs must be bounded identifiers.")
            if not callable(handler) and not callable(getattr(handler, "run_task", None)):
                raise TypeError("each specialist handler must be callable or implement run_task(...).")
            validated[agent_id] = handler
        self.store = store
        self.owner = owner
        self.worker_id = worker_id.strip()
        self.service_actor_id = service_actor_id.strip()
        self.authorize = authorize
        self.handlers = validated
        self.lease_seconds = lease_seconds

    def run_once(self) -> TaskRecord | None:
        """Claim and execute at most one approved task in the bound owner scope."""
        claimed = self.store.claim_next(
            owner=self.owner, worker_id=self.worker_id,
            lease_seconds=self.lease_seconds,
        )
        if claimed is None:
            return None
        run = claimed.run
        runtime = TenantTaskRuntime(
            self.store, owner=self.owner, task_id=run.run_id,
            authorize=self.authorize, worker_id=self.worker_id,
        )
        agent_id = SpecialistTaskWorker._agent_id(run.workflow_name, self.handlers.keys())
        handler = self.handlers.get(agent_id)
        if handler is None:
            return runtime.fail(
                actor_id=self.service_actor_id, task_id=run.run_id,
                expected_version=run.version, worker_id=self.worker_id,
                error_code="unknown_specialist",
            )
        # Keep the lease alive while a provider-backed handler is running.
        # The heartbeat and final completion share a version lock so a renewal
        # cannot race the terminal compare-and-swap.
        stop_heartbeat = threading.Event()
        lease_lock = threading.Lock()
        lease_version = [run.version]
        heartbeat_errors: list[str] = []
        heartbeat_interval = max(0.1, self.lease_seconds / 3.0)

        def renew_while_running() -> None:
            while not stop_heartbeat.wait(heartbeat_interval):
                with lease_lock:
                    if stop_heartbeat.is_set():
                        return
                    try:
                        renewed = runtime.renew_lease(
                            actor_id=self.service_actor_id,
                            task_id=run.run_id,
                            worker_id=self.worker_id,
                            expected_version=lease_version[0],
                            lease_seconds=self.lease_seconds,
                        )
                    except Exception as exc:
                        # Keep only the exception type; never persist provider,
                        # authorization, or storage error details in task data.
                        heartbeat_errors.append(type(exc).__name__)
                        return
                    lease_version[0] = renewed.version

        heartbeat = threading.Thread(
            target=renew_while_running,
            name=f"yuki-tenant-lease-{run.run_id[:12]}",
            daemon=True,
        )
        heartbeat.start()
        try:
            if len(run.definition) != 1 or run.definition[0].get("action") != "emit":
                raise ValueError("unsupported specialist task definition.")
            argument = run.definition[0].get("argument", "")
            try:
                task_handler = getattr(handler, "run_task", None)
                if callable(task_handler):
                    authoritative_task = runtime.get(
                        actor_id=self.service_actor_id, task_id=run.run_id
                    )
                    output = task_handler(
                        task=authoritative_task,
                        runtime=runtime,
                        service_actor_id=self.service_actor_id,
                        worker_id=self.worker_id,
                    )
                else:
                    output = handler(argument)
            finally:
                stop_heartbeat.set()
                heartbeat.join()
            if heartbeat_errors:
                raise RuntimeError("task lease heartbeat was lost.")
            current = runtime.get(actor_id=self.service_actor_id, task_id=run.run_id)
            if current.state == "cancelled":
                return current
            if current.state != "running" or current.lease_owner != self.worker_id:
                raise RuntimeError("task is no longer owned by this worker.")
            if not isinstance(output, str) or not output.strip():
                raise ValueError("specialist returned an empty result.")
            envelope = SpecialistResult(
                specialist=agent_id, output=output[:_MAX_OUTPUT_CHARS]
            ).to_payload()
            return runtime.complete(
                actor_id=self.service_actor_id, task_id=run.run_id,
                expected_version=current.version, worker_id=self.worker_id,
                result=envelope,
            )
        except Exception:
            stop_heartbeat.set()
            heartbeat.join()
            # A lost heartbeat means lease authority is uncertain. Leave the
            # task for explicit expiry recovery; do not terminally mutate it.
            if heartbeat_errors:
                raise RuntimeError("task lease heartbeat was lost.")
            # Do not turn lease loss, cancellation, or owner isolation failures
            # into a global retry. Only fail while this exact lease remains live.
            current = runtime.get(actor_id=self.service_actor_id, task_id=run.run_id)
            if current.state == "cancelled":
                return current
            if current.state != "running" or current.lease_owner != self.worker_id:
                raise
            return runtime.fail(
                actor_id=self.service_actor_id, task_id=run.run_id,
                expected_version=current.version, worker_id=self.worker_id,
                error_code="specialist_handler_failed",
            )

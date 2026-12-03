"""Tenant-scoped specialist worker using the owned workflow adapter.

This worker intentionally has no legacy/global queue fallback. It claims only
for one trusted TaskOwnerContext and completes through a task-bound runtime.
Handlers remain text-only and side-effect-free.
"""
from __future__ import annotations

from typing import Callable, Mapping

from automation.specialist_result import SpecialistResult
from automation.specialist_worker import _AGENT_ID, _MAX_OUTPUT_CHARS, SpecialistTaskWorker
from automation.task_ownership import TaskOwnerContext
from automation.task_runtime import TaskRecord, TaskRuntime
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
        handlers: Mapping[str, Callable[[str], str]],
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
            if not callable(handler):
                raise TypeError("each specialist handler must be callable.")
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
        try:
            if len(run.definition) != 1 or run.definition[0].get("action") != "emit":
                raise ValueError("unsupported specialist task definition.")
            argument = run.definition[0].get("argument", "")
            output = handler(argument)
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
            # Do not turn lease loss, cancellation, or owner isolation failures
            # into a global retry. Only fail while this exact lease remains live.
            current = runtime.get(actor_id=self.service_actor_id, task_id=run.run_id)
            if current.state != "running" or current.lease_owner != self.worker_id:
                raise
            return runtime.fail(
                actor_id=self.service_actor_id, task_id=run.run_id,
                expected_version=current.version, worker_id=self.worker_id,
                error_code="specialist_handler_failed",
            )

"""Single composition root for durable task execution and recovery.

Construction is inert: it creates no background threads and performs no task
claims. Hosts explicitly call run_once() from their own supervised worker loop.
All task execution components are built around the exact same stores/protocol.
"""
from __future__ import annotations

from types import MappingProxyType
import threading
import weakref
import re
from typing import Any, Mapping, Sequence

from core.agent_execution_loop import AgentExecutionLoop
from core.agent_task_handler import AgentTaskHandler
from core.structured_tool_protocol import StructuredToolProtocol
from core.task_tool_approval_dispatcher import TaskToolApprovalDispatcher
from core.task_tool_audit import SQLiteTaskToolAuditLog
from core.task_tool_recovery import TaskToolRecoveryService
from core.task_orchestrator import TaskOrchestrator
from core.task_worker_coordinator import TaskWorkerCoordinator
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from core.working_memory import WorkingMemory
from yuki_agent_runtime import TaskStore


class TaskExecutionRuntime:
    """Own the object graph for one task worker; never starts it implicitly."""

    def __init__(
        self,
        *,
        task_store: TaskStore,
        execution_ledger: SQLiteToolExecutionLedger,
        audit_log: SQLiteTaskToolAuditLog,
        tool_protocol: StructuredToolProtocol,
        agent_loop: AgentExecutionLoop,
        tool_definitions: Sequence[dict[str, Any]],
        worker_id: str,
        agent_task_type: str = "agent",
        lease_seconds: int = 60,
        max_result_bytes: int = 64_000,
        working_memory: WorkingMemory | None = None,
        system_text: str = "You are Yuki. Propose tools only when needed.",
        task_plan_handlers: Mapping[str, Any] | None = None,
        task_plan_capabilities: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        if not isinstance(task_store, TaskStore):
            raise TypeError("task_store must be a TaskStore")
        if not isinstance(execution_ledger, SQLiteToolExecutionLedger):
            raise TypeError("execution_ledger must be a SQLiteToolExecutionLedger")
        if not isinstance(audit_log, SQLiteTaskToolAuditLog):
            raise TypeError("audit_log must be a SQLiteTaskToolAuditLog")
        if not isinstance(tool_protocol, StructuredToolProtocol):
            raise TypeError("tool_protocol must be a StructuredToolProtocol")
        if not isinstance(agent_loop, AgentExecutionLoop):
            raise TypeError("agent_loop must be an AgentExecutionLoop")
        if agent_loop.tool_protocol is not tool_protocol:
            raise ValueError("agent_loop must use the configured tool_protocol")
        if working_memory is not None and not isinstance(working_memory, WorkingMemory):
            raise TypeError("working_memory must be a WorkingMemory")
        if not isinstance(agent_task_type, str) or not agent_task_type.strip() or len(agent_task_type) > 120:
            raise ValueError("agent_task_type must be bounded non-empty text")

        dispatcher = TaskToolApprovalDispatcher(
            task_store=task_store,
            tool_protocol=tool_protocol,
            execution_ledger=execution_ledger,
            audit=audit_log,
        )
        if task_plan_handlers is not None and not isinstance(task_plan_handlers, Mapping):
            raise TypeError("task_plan_handlers must be a trusted handler mapping")
        if task_plan_capabilities is not None and not isinstance(task_plan_capabilities, Mapping):
            raise TypeError("task_plan_capabilities must be a trusted mapping")
        normalized_capabilities: dict[str, tuple[str, ...]] = {}
        if task_plan_capabilities is not None:
            if task_plan_handlers is None or set(task_plan_capabilities) != set(task_plan_handlers):
                raise ValueError("capability declarations must exactly match registered task-plan handlers")
            for step_id, capabilities in task_plan_capabilities.items():
                if (not isinstance(step_id, str) or not step_id.strip()
                        or not isinstance(capabilities, (list, tuple))
                        or not 1 <= len(capabilities) <= 8
                        or any(not isinstance(item, str)
                               or re.fullmatch(r"[a-z][a-z0-9_-]{0,63}", item) is None
                               for item in capabilities)
                        or len(set(capabilities)) != len(capabilities)):
                    raise ValueError("invalid trusted task-plan capability declaration")
                normalized_capabilities[step_id] = tuple(sorted(capabilities))
        task_orchestrator = (
            TaskOrchestrator(task_store=task_store, handlers=task_plan_handlers)
            if task_plan_handlers is not None else None
        )
        handler = AgentTaskHandler(
            task_store=task_store,
            agent_loop=agent_loop,
            tool_definitions=tool_definitions,
            dispatcher=dispatcher,
            working_memory=working_memory,
            task_orchestrator=task_orchestrator,
            task_plan_capabilities=normalized_capabilities,
            system_text=system_text,
        )
        worker = TaskWorkerCoordinator(
            task_store=task_store,
            worker_id=worker_id,
            handlers={agent_task_type: handler},
            lease_seconds=lease_seconds,
            max_result_bytes=max_result_bytes,
        )
        recovery = TaskToolRecoveryService(
            task_store=task_store,
            execution_ledger=execution_ledger,
            audit_log=audit_log,
        )

        # Keep the composed dependencies inspectable for health checks and
        # integration tests; do not allow alternate per-component stores.
        self.task_store = task_store
        self.execution_ledger = execution_ledger
        self.audit_log = audit_log
        self.tool_protocol = tool_protocol
        self.agent_loop = agent_loop
        self.working_memory = working_memory
        self.task_orchestrator = task_orchestrator
        self.task_plan_capabilities = MappingProxyType(normalized_capabilities)
        self.dispatcher = dispatcher
        self.agent_handler = handler
        self.worker = worker
        self.recovery = recovery
        self.worker_id = worker_id.strip()
        self.agent_task_type = agent_task_type
        self._closed = False
        self._deployment_lock = threading.RLock()
        self._worker_deployment_owner = None
        self._host_runtime_owner = None
        self._recovery_lock = threading.RLock()
        self._recovery_candidate_count: int | None = None
        self._task_plan_recovery_candidates: tuple[dict[str, Any], ...] | None = None
        self._task_plan_integrity_review_count: int | None = None

    def run_once(
        self, *, owner_id: str | None = None, session_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Process at most one task, optionally within an exact owner/session scope."""
        if self._closed:
            raise RuntimeError("task_execution_runtime_closed")
        if (owner_id is None) != (session_id is None):
            raise ValueError("owner_id and session_id must be provided together")
        return self.worker.run_once(owner_id=owner_id, session_id=session_id)

    def refresh_recovery(self) -> int:
        """Verify both recovery authorities and publish one serialized snapshot."""
        with self._recovery_lock:
            if self._closed:
                raise RuntimeError("task_execution_runtime_closed")
            # Invalidate the previous snapshot before reading either authority.
            # Readers share this lock, so they see either the previous complete
            # snapshot or the not-checked state after a failed refresh.
            self._recovery_candidate_count = None
            self._task_plan_recovery_candidates = None
            self._task_plan_integrity_review_count = None
            candidates = self.recovery.scan(limit=1000)
            plan_candidates = self.task_store.list_task_plan_recovery_candidates(limit=1000)
            sanitized_plan_candidates = tuple(dict(item) for item in plan_candidates)
            integrity_review_count = sum(
                item.get("integrity_status") == "invalid"
                for item in sanitized_plan_candidates
            )
            # Publish only after both authorities and sanitization succeed.
            self._recovery_candidate_count = len(candidates)
            self._task_plan_recovery_candidates = sanitized_plan_candidates
            self._task_plan_integrity_review_count = integrity_review_count
            return len(candidates) + len(sanitized_plan_candidates)

    def claim_task_plan_recovery(
        self, task_id: str, worker_id: str, *, expected_version: int,
        step_id: str, actor_id: str, lease_seconds: int = 300,
    ) -> dict[str, Any]:
        """Acquire a recovery lease for a task after trusted-host authorization."""
        if self._closed:
            raise RuntimeError("task_execution_runtime_closed")
        return self.task_store.claim_task_plan_recovery(
            task_id, worker_id, expected_version=expected_version,
            step_id=step_id, actor_id=actor_id, lease_seconds=lease_seconds,
        )

    def get_task_plan_recovery_candidates(self) -> list[dict[str, Any]]:
        """Return one complete recovery inventory snapshot to a trusted host."""
        with self._recovery_lock:
            if self._task_plan_recovery_candidates is None:
                raise RuntimeError("task_plan_recovery_inventory_not_refreshed")
            return [dict(item) for item in self._task_plan_recovery_candidates]

    @property
    def health(self) -> dict[str, Any]:
        """Return static, non-sensitive composition/lifecycle metadata."""
        with self._recovery_lock:
            plan_candidates = self._task_plan_recovery_candidates
            return {
                "status": "closed" if self._closed else "ready",
                "worker_mode": "host_supervised_run_once",
                "agent_task_type": self.agent_task_type,
                "task_plan": {
                    "status": "enabled" if self.task_orchestrator is not None else "disabled",
                    "registered_steps": sorted(self.task_orchestrator.registered_step_ids) if self.task_orchestrator is not None else [],
                    "capability_manifest_ids": sorted(self.task_plan_capabilities),
                },
                "recovery": {
                    "status": (
                        "not_checked" if (
                            self._recovery_candidate_count is None
                            or plan_candidates is None
                        )
                        else "review_required" if (
                            self._recovery_candidate_count or plan_candidates
                        ) else "clear"
                    ),
                    "candidate_count": self._recovery_candidate_count,
                    "task_plan_candidate_count": (
                        None if plan_candidates is None else len(plan_candidates)
                    ),
                    "integrity_review_count": self._task_plan_integrity_review_count,
                },
            }

    def close(self, *, owner: Any | None = None) -> None:
        """Stop accepting work after the host owner has stopped its worker."""
        with self._deployment_lock:
            host = self._host_runtime_owner
            if host is not None and owner is not host:
                raise RuntimeError("task_execution_runtime_close_requires_host_owner")
            deployment = self._worker_deployment_owner
            if deployment is not None and deployment.health.get("thread_alive"):
                raise RuntimeError("task_worker_must_stop_before_runtime_close")
            with self._recovery_lock:
                self._closed = True

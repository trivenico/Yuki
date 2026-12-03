"""Tenant-scoped coordinator for approval-gated adaptive delegation plans.

This coordinator materializes dependency-root tasks only. It never approves,
claims, or executes tasks. A later independent verifier must establish a
verified subtask state before any dependent work can be released.
"""
from __future__ import annotations

import hashlib
import re
from typing import Callable, Mapping

from automation.task_ownership import TaskOwnerContext
from automation.tenant_agent_plan_store import (
    TenantAgentPlan,
    TenantAgentPlanStore,
    TenantPlanSubtask,
)
from automation.tenant_workflow_store import TenantWorkflowRunStore
from automation.workflow_store import WorkflowConflict


class TenantAgentCoordinator:
    """Coordinate one trusted tenant/principal plan over tenant task storage."""

    def __init__(
        self,
        plan_store: TenantAgentPlanStore,
        task_store: TenantWorkflowRunStore,
        *,
        owner: TaskOwnerContext,
        service_actor_id: str,
        authorize: Callable[[str, str, str], bool],
        agent_by_capability: Mapping[str, str],
    ) -> None:
        if not isinstance(plan_store, TenantAgentPlanStore):
            raise TypeError("plan_store must be a TenantAgentPlanStore")
        if not isinstance(task_store, TenantWorkflowRunStore):
            raise TypeError("task_store must be a TenantWorkflowRunStore")
        if type(owner) is not TaskOwnerContext:
            raise TypeError("trusted TaskOwnerContext is required")
        if not isinstance(service_actor_id, str) or not service_actor_id.strip() or len(service_actor_id) > 200:
            raise ValueError("service_actor_id must be bounded non-empty text")
        if not callable(authorize):
            raise TypeError("trusted authorization callback is required")
        if not isinstance(agent_by_capability, Mapping) or not agent_by_capability:
            raise ValueError("agent_by_capability must be a non-empty mapping")
        routes = {}
        for capability, agent_id in agent_by_capability.items():
            if not isinstance(capability, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", capability):
                raise ValueError("capability IDs must be bounded identifiers")
            if not isinstance(agent_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", agent_id):
                raise ValueError("agent IDs must be bounded identifiers")
            routes[capability] = agent_id
        self.plan_store = plan_store
        self.task_store = task_store
        self.owner = owner
        self.service_actor_id = service_actor_id.strip()
        self.authorize = authorize
        self.agent_by_capability = routes

    def _allowed(self, action: str, resource: str) -> bool:
        try:
            return self.authorize(self.service_actor_id, action, resource) is True
        except Exception:
            return False

    def submit(
        self,
        *,
        idempotency_key: str,
        subtasks: tuple[dict, ...] | list[dict],
    ) -> TenantAgentPlan:
        """Persist a plan and materialize only dependency-free root tasks."""
        if not self._allowed("agent:plan", ""):
            raise PermissionError("tenant plan submission is not authorized")
        plan = self.plan_store.create(
            owner=self.owner,
            actor_id=self.service_actor_id,
            idempotency_key=idempotency_key,
            subtasks=subtasks,
        )
        return self.materialize_roots(plan_id=plan.plan_id)

    def _route(self, subtask: TenantPlanSubtask) -> str:
        routed = {self.agent_by_capability.get(cap) for cap in subtask.required_capabilities}
        if None in routed or len(routed) != 1:
            raise ValueError("no single registered specialist satisfies all required capabilities")
        return next(iter(routed))

    @staticmethod
    def _task_name(agent_id: str, plan_id: str, subtask_id: str) -> str:
        digest = hashlib.sha256(
            (plan_id + "\0" + subtask_id).encode("utf-8")
        ).hexdigest()[:24]
        return f"agent-{agent_id}-{digest}"

    @staticmethod
    def _task_key(plan_id: str, subtask_id: str) -> str:
        digest = hashlib.sha256(
            (plan_id + "\0" + subtask_id).encode("utf-8")
        ).hexdigest()
        return f"tenant-agent-plan:{digest}"

    def materialize_roots(self, *, plan_id: str) -> TenantAgentPlan:
        """Create idempotent, approval-gated tasks for dependency-free subtasks.

        Dependent subtasks are intentionally not materialized here. They need
        independent verification and a later explicit coordinator advancement.
        """
        if not self._allowed("agent:dispatch", plan_id):
            raise PermissionError("tenant plan materialization is not authorized")
        plan = self.plan_store.get(
            owner=self.owner, actor_id=self.service_actor_id, plan_id=plan_id
        )
        for subtask in plan.subtasks:
            if subtask.status != "pending" or subtask.task_id is not None or subtask.depends_on:
                continue
            agent_id = self._route(subtask)
            task = self.task_store.create(
                owner=self.owner,
                idempotency_key=self._task_key(plan.plan_id, subtask.subtask_id),
                workflow_name=self._task_name(agent_id, plan.plan_id, subtask.subtask_id),
                definition=[{
                    "name": "execute",
                    "action": "emit",
                    "argument": subtask.description,
                    "requires_approval": True,
                }],
            )
            # Idempotent task creation handles a crash between task creation
            # and plan binding. A plan version CAS prevents lost concurrent binds.
            current = self.plan_store.get(
                owner=self.owner, actor_id=self.service_actor_id, plan_id=plan_id
            )
            current_subtask = next(
                item for item in current.subtasks if item.subtask_id == subtask.subtask_id
            )
            if current_subtask.task_id is None:
                self.plan_store.set_task(
                    owner=self.owner, actor_id=self.service_actor_id,
                    plan_id=plan_id, subtask_id=subtask.subtask_id,
                    task_id=task.run.run_id, status="queued",
                    expected_version=current.version,
                )
            elif current_subtask.task_id != task.run.run_id:
                raise WorkflowConflict("plan subtask is bound to a different tenant task")
            plan = self.plan_store.get(
                owner=self.owner, actor_id=self.service_actor_id, plan_id=plan_id
            )
        return plan

    def approve_subtask(
        self,
        *,
        plan_id: str,
        subtask_id: str,
        actor_id: str,
        session_id: str,
        expected_task_version: int,
    ):
        """Authenticated owner approval for one exact task version; never auto-approves."""
        if actor_id != self.owner.owner_principal_id:
            raise PermissionError("only the authenticated plan owner may approve")
        try:
            authorized = self.authorize(actor_id, "agent:approve", plan_id) is True
        except Exception:
            authorized = False
        if not authorized:
            raise PermissionError("tenant plan approval is not authorized")
        plan = self.plan_store.get(
            owner=self.owner, actor_id=self.service_actor_id, plan_id=plan_id
        )
        subtask = next((item for item in plan.subtasks if item.subtask_id == subtask_id), None)
        if subtask is None or subtask.task_id is None:
            raise KeyError("materialized subtask not found")
        return self.task_store.approve(
            owner=self.owner,
            run_id=subtask.task_id,
            actor_id=actor_id,
            session_id=session_id,
            expected_version=expected_task_version,
        )

    def refresh_task_states(self, *, plan_id: str) -> TenantAgentPlan:
        """Mirror authoritative non-success terminal states and live queue state.

        A succeeded worker task remains 'running' in plan metadata until an
        independent evaluator records a verification decision. This prevents
        downstream dependency release based solely on worker self-report.
        """
        if not self._allowed("agent:reconcile", plan_id):
            raise PermissionError("tenant plan reconciliation is not authorized")
        plan = self.plan_store.get(
            owner=self.owner, actor_id=self.service_actor_id, plan_id=plan_id
        )
        for subtask in plan.subtasks:
            if subtask.task_id is None or subtask.status in {"verified", "failed", "cancelled", "blocked"}:
                continue
            owned = self.task_store.get(owner=self.owner, run_id=subtask.task_id)
            if owned is None:
                raise KeyError("bound tenant task not found")
            state = owned.run.state
            target = {
                "queued": "queued",
                "waiting_approval": "waiting_approval",
                "running": "running",
                "succeeded": "running",
                "failed": "failed",
                "cancelled": "cancelled",
                "interrupted": "failed",
            }.get(state)
            # succeeded is intentionally not promoted without verifier evidence.
            if target is None or target == subtask.status:
                continue
            current = self.plan_store.get(
                owner=self.owner, actor_id=self.service_actor_id, plan_id=plan_id
            )
            self.plan_store.update_status(
                owner=self.owner, actor_id=self.service_actor_id,
                plan_id=plan_id, subtask_id=subtask.subtask_id,
                status=target, expected_version=current.version,
            )
            plan = self.plan_store.get(
                owner=self.owner, actor_id=self.service_actor_id, plan_id=plan_id
            )
        return plan

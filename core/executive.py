"""Deterministic executive planning and approval-gated Brain task compilation.

This layer translates bounded goals into inspectable DAGs and discovers
non-authoritative catalog candidates. Explicit submission requires a trusted
host authorization callback and a configured TaskExecutionRuntime; TaskStore
then enforces a separate owner/session approval before worker execution.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from typing import Any

from automation.capability_catalog import search_capabilities
from core.planner import PlanTask, Planner


@dataclass(frozen=True)
class ExecutiveTaskProposal:
    task: PlanTask
    candidate_capabilities: tuple[dict[str, Any], ...]


@dataclass(frozen=True)
class ExecutiveProposal:
    request_digest: str
    proposal_digest: str
    goal: str
    tasks: tuple[ExecutiveTaskProposal, ...]
    dispatchable: bool = False
    activation_state: str = "proposal_only"


class ExecutivePlanner:
    """Build a bounded, read-only proposal using Yuki's existing planner/catalog."""

    def __init__(self, *, planner: Planner | None = None, max_candidates: int = 3):
        if type(max_candidates) is not int or not 1 <= max_candidates <= 5:
            raise ValueError("max_candidates must be between 1 and 5.")
        self.planner = planner or Planner(max_steps=5, max_goal_chars=2000)
        self.max_candidates = max_candidates

    @staticmethod
    def _proposal_digest(goal: str, tasks: tuple[ExecutiveTaskProposal, ...]) -> str:
        """Bind the exact executable task semantics, not catalog hints, to the goal."""
        payload = {
            "schema": "yuki.capability-plan-proposal.v1",
            "goal": goal,
            "tasks": [
                {
                    "task_id": item.task.task_id,
                    "description": item.task.description,
                    "required_capabilities": list(item.task.required_capabilities),
                    "depends_on": list(item.task.depends_on),
                    "requires_approval": item.task.requires_approval,
                }
                for item in tasks
            ],
        }
        encoded = json.dumps(
            payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    def propose(self, goal: str) -> ExecutiveProposal:
        if not isinstance(goal, str) or not goal.strip() or len(goal) > 2000:
            raise ValueError("goal must be non-empty bounded text.")
        normalized_goal = goal.strip()
        tasks = self.planner.decompose(normalized_goal)
        proposals = []
        for task in tasks:
            query = " ".join((task.description, *task.required_capabilities))
            matches = search_capabilities(query, limit=self.max_candidates)
            candidates = tuple({
                "capability_id": item.capability_id,
                "name": item.name,
                "domain": item.domain,
                "status": item.status,
                "execution_mode": item.execution_mode,
                "approval_required": item.approval_required,
                "dispatchable": False,
            } for item in matches)
            proposals.append(ExecutiveTaskProposal(task, candidates))
        proposal_tasks = tuple(proposals)
        digest = hashlib.sha256(normalized_goal.encode("utf-8")).hexdigest()
        return ExecutiveProposal(
            request_digest=digest,
            proposal_digest=self._proposal_digest(normalized_goal, proposal_tasks),
            goal=normalized_goal,
            tasks=proposal_tasks,
        )

    def submit_proposal(self, proposal: ExecutiveProposal, *, coordinator, actor_id: str, idempotency_key: str):
        """Persist a reviewed proposal as a coordinator plan; never dispatch it.

        The coordinator performs its own current authorization and capability
        routing. Catalog candidate metadata is deliberately ignored.
        """
        from automation.agent_coordinator import SpecialistAgentCoordinator, SubtaskSpec

        if not isinstance(coordinator, SpecialistAgentCoordinator):
            raise TypeError("coordinator must be a SpecialistAgentCoordinator.")
        if not isinstance(proposal, ExecutiveProposal):
            raise TypeError("proposal must be an ExecutiveProposal.")
        if (
            not isinstance(proposal.goal, str)
            or not proposal.goal.strip()
            or len(proposal.goal) > 2000
            or proposal.goal != proposal.goal.strip()
            or proposal.request_digest != hashlib.sha256(proposal.goal.encode("utf-8")).hexdigest()
            or not isinstance(proposal.proposal_digest, str)
            or len(proposal.proposal_digest) != 64
            or any(char not in "0123456789abcdef" for char in proposal.proposal_digest)
            or proposal.dispatchable is not False
            or proposal.activation_state != "proposal_only"
            or not isinstance(proposal.tasks, tuple)
        ):
            raise ValueError("executive proposal integrity check failed.")
        tasks = tuple(item.task for item in proposal.tasks if isinstance(item, ExecutiveTaskProposal))
        if len(tasks) != len(proposal.tasks):
            raise ValueError("executive proposal contains an invalid task.")
        tasks = Planner.validate_tasks(tasks, max_steps=self.planner.max_steps)
        if proposal.proposal_digest != self._proposal_digest(proposal.goal, proposal.tasks):
            raise ValueError("executive proposal task digest mismatch.")
        specs = tuple(
            SubtaskSpec(
                subtask_id=task.task_id,
                description=task.description,
                required_capabilities=task.required_capabilities,
                depends_on=task.depends_on,
                requires_approval=task.requires_approval,
            )
            for task in tasks
        )
        return coordinator.submit(
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            subtasks=specs,
        )

    def compile_task_plan(self, proposal: ExecutiveProposal, *, task_execution_runtime) -> dict[str, Any]:
        """Compile a proposal only against the runtime's trusted handler manifest."""
        from core.task_execution_runtime import TaskExecutionRuntime
        from core.task_plan import validate_task_plan

        if not isinstance(task_execution_runtime, TaskExecutionRuntime):
            raise TypeError("task_execution_runtime must be a TaskExecutionRuntime")
        if task_execution_runtime.task_orchestrator is None:
            raise ValueError("task-plan orchestration is not configured")
        self._validate_proposal(proposal, max_steps=self.planner.max_steps)
        handlers = task_execution_runtime.task_orchestrator.registered_step_ids
        declarations = task_execution_runtime.task_plan_capabilities
        steps = []
        for item in proposal.tasks:
            task = item.task
            if task.task_id not in handlers or task.task_id not in declarations:
                raise ValueError("proposal task has no trusted registered handler and capability manifest")
            if not set(task.required_capabilities) <= set(declarations[task.task_id]):
                raise PermissionError("trusted handler does not declare every required capability")
            if len(task.description.strip()) > 240:
                raise ValueError("task description exceeds the durable task-plan title limit")
            steps.append({
                "id": task.task_id,
                "title": task.description.strip(),
                "depends_on": list(task.depends_on),
            })
        return validate_task_plan({"schema_version": 1, "steps": steps})

    @staticmethod
    def _validate_proposal(proposal: ExecutiveProposal, *, max_steps: int = 10) -> tuple[PlanTask, ...]:
        if not isinstance(proposal, ExecutiveProposal):
            raise TypeError("proposal must be an ExecutiveProposal")
        if (
            not isinstance(proposal.goal, str)
            or not proposal.goal.strip()
            or len(proposal.goal) > 2000
            or proposal.goal != proposal.goal.strip()
            or proposal.request_digest != hashlib.sha256(proposal.goal.encode("utf-8")).hexdigest()
            or not isinstance(proposal.proposal_digest, str)
            or len(proposal.proposal_digest) != 64
            or any(char not in "0123456789abcdef" for char in proposal.proposal_digest)
            or proposal.dispatchable is not False
            or proposal.activation_state != "proposal_only"
            or not isinstance(proposal.tasks, tuple)
        ):
            raise ValueError("executive proposal integrity check failed")
        tasks = tuple(item.task for item in proposal.tasks if isinstance(item, ExecutiveTaskProposal))
        if len(tasks) != len(proposal.tasks):
            raise ValueError("executive proposal contains an invalid task")
        tasks = Planner.validate_tasks(tasks, max_steps=max_steps)
        if proposal.proposal_digest != ExecutivePlanner._proposal_digest(proposal.goal, proposal.tasks):
            raise ValueError("executive proposal task digest mismatch")
        return tasks

    def submit_proposal_for_approval(
        self, proposal: ExecutiveProposal, *, task_execution_runtime,
        actor_id: str, session_id: str, idempotency_key: str,
        authorize, task_context: dict[str, Any] | None = None,
        max_attempts: int = 3, deadline_seconds: int | None = None,
    ) -> dict[str, Any]:
        """Persist a compiled plan in the durable Brain queue, still approval-gated.

        The host authorization callback gates submission. TaskStore binds the
        queued task to the owner/session and requires a separate durable approval
        before any worker can claim it.
        """
        from core.task_execution_runtime import TaskExecutionRuntime

        if not isinstance(task_execution_runtime, TaskExecutionRuntime):
            raise TypeError("task_execution_runtime must be a TaskExecutionRuntime")
        if not callable(authorize):
            raise TypeError("a trusted authorization callback is required")
        self._validate_proposal(proposal, max_steps=self.planner.max_steps)
        try:
            authorized = authorize(actor_id, "agent:plan", proposal.proposal_digest) is True
        except Exception:
            authorized = False
        if not authorized:
            raise PermissionError("executive plan submission is not authorized")
        if not isinstance(actor_id, str) or not actor_id.strip() or len(actor_id) > 200:
            raise ValueError("actor_id must be bounded non-empty text")
        if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 256:
            raise ValueError("session_id must be bounded non-empty text")
        if not isinstance(idempotency_key, str) or not idempotency_key.strip() or len(idempotency_key) > 200:
            raise ValueError("idempotency_key must be bounded non-empty text")
        if task_context is None:
            task_context = {}
        if not isinstance(task_context, dict):
            raise TypeError("task_context must be a JSON object")
        plan = self.compile_task_plan(proposal, task_execution_runtime=task_execution_runtime)
        plan_digest = hashlib.sha256(json.dumps(
            plan, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()
        binding = {
            "schema_version": 1,
            "goal": proposal.goal,
            "request_digest": proposal.request_digest,
            "proposal_digest": proposal.proposal_digest,
            "task_plan_digest": plan_digest,
            "proposal_tasks": [
                {
                    "task_id": item.task.task_id,
                    "description": item.task.description,
                    "required_capabilities": list(item.task.required_capabilities),
                    "depends_on": list(item.task.depends_on),
                    "requires_approval": item.task.requires_approval,
                }
                for item in proposal.tasks
            ],
        }
        payload = {
            "task_plan": plan,
            "task_context": task_context,
            "executive_proposal_binding": binding,
        }
        try:
            payload_json = json.dumps(
                payload, ensure_ascii=False, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("executive task payload must contain finite JSON data") from exc
        if len(payload_json.encode("utf-8")) > 65_536:
            raise ValueError("executive task payload exceeds 65536 bytes")
        owner_session_digest = hashlib.sha256(
            (actor_id.strip() + "\\0" + session_id.strip()).encode("utf-8")
        ).hexdigest()
        client_key_digest = hashlib.sha256(idempotency_key.strip().encode("utf-8")).hexdigest()
        scoped_idempotency_key = "exec:" + owner_session_digest + ":" + client_key_digest
        return task_execution_runtime.task_store.submit(
            task_execution_runtime.agent_task_type,
            payload,
            idempotency_key=scoped_idempotency_key,
            max_attempts=max_attempts,
            deadline_seconds=deadline_seconds,
            approval_required=True,
            owner_id=actor_id.strip(),
            session_id=session_id.strip(),
        )

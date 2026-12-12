"""Shared application service for Yuki's companion clients.

CLI and desktop frontends should call this service rather than implement their own
conversation/memory policy. This layer owns the conversation session and the
session-scoped consent facade. Agent plans and task controls delegate to the
existing authorized coordinators; this layer never executes worker tools.
"""
from __future__ import annotations

import json
from typing import Any

from companion.conversation import ConversationError, ConversationReply, ConversationSession
from companion.memory_consent import CompanionMemory
from automation.agent_coordinator import AgentPlan, SpecialistAgentCoordinator, SubtaskSpec
from automation.task_runtime import TaskRecord, TaskRuntime, TaskSummary
from automation.workflow_store import WorkflowConflict
from companion.task_updates import CompanionTaskUpdate, CompanionTaskUpdates

_MAX_AGENT_PLAN_RESPONSE_BYTES = 24 * 1024


class CompanionApplicationService:
    """One companion session API shared by terminal and graphical clients."""

    def __init__(
        self, provider: Any, *, memory: CompanionMemory | None = None,
        session: ConversationSession | None = None,
        agent_coordinator: SpecialistAgentCoordinator | None = None,
        task_runtime: TaskRuntime | None = None,
    ) -> None:
        if memory is not None and not isinstance(memory, CompanionMemory):
            raise TypeError("memory must be a CompanionMemory instance.")
        if session is not None and not isinstance(session, ConversationSession):
            raise TypeError("session must be a ConversationSession instance.")
        if agent_coordinator is not None and not isinstance(agent_coordinator, SpecialistAgentCoordinator):
            raise TypeError("agent_coordinator must be a SpecialistAgentCoordinator instance.")
        if task_runtime is not None and not isinstance(task_runtime, TaskRuntime):
            raise TypeError("task_runtime must be a TaskRuntime instance.")
        if session is not None and session.provider is not provider:
            raise ValueError("session and application service must use the same provider.")
        if (
            agent_coordinator is not None and task_runtime is not None
            and agent_coordinator.runtime is not task_runtime
        ):
            raise ValueError("agent coordinator and companion service must share the same task runtime.")
        self.memory = memory or CompanionMemory()
        self.session = session or ConversationSession(provider)
        self.agent_coordinator = agent_coordinator
        self.task_runtime = task_runtime or (
            agent_coordinator.runtime if agent_coordinator is not None else None
        )
        self.task_updates = (
            CompanionTaskUpdates(self.task_runtime)
            if self.task_runtime is not None else None
        )

    def respond(self, message: str) -> ConversationReply:
        """Reject the legacy direct-provider path in favor of the verified Brain runtime.

        This compatibility service predates durable evidence validation and
        semantic-verification provenance. Returning its raw provider response
        would create a user-facing route that bypasses the Brain's safeguards.
        """
        raise ConversationError(
            "This legacy conversation path is disabled because it bypasses "
            "Yuki Brain evidence and verification checks. Use the durable "
            "conversation runtime instead."
        )

    def propose_agent_task(
        self, *, actor_id: str, idempotency_key: str, goal: str,
    ) -> AgentPlan:
        """Create a model-assisted proposal without enqueueing or executing tasks."""
        if self.agent_coordinator is None:
            raise ConversationError("Yuki's supervised agent coordinator is not configured.")
        if not isinstance(goal, str) or not goal.strip() or len(goal) > 4000:
            raise ValueError("goal must contain 1-4000 characters.")
        prompt = (
            "Create a bounded task decomposition for the user's goal. Return only JSON "
            "with a top-level tasks array. Each task must contain task_id, description, "
            "required_capabilities (array), and optional depends_on (array). Do not include "
            "permissions, executable code, commands, URLs, or tool arguments.\n"
            + json.dumps({"goal": goal.strip()}, ensure_ascii=False)
        )
        generate = getattr(self.session.provider, "generate_chat", None)
        if not callable(generate):
            raise ConversationError("The configured provider does not support structured planning.")
        raw = generate(
            "You are a planning-only component. Produce JSON task specifications; "
            "never claim tasks have been executed or approved.",
            [{"role": "user", "content": prompt}],
        )
        try:
            if not isinstance(raw, str) or len(raw.encode("utf-8")) > _MAX_AGENT_PLAN_RESPONSE_BYTES:
                raise ValueError("provider plan response exceeds the bounded JSON size.")
            payload = json.loads(raw)
            if not isinstance(payload, dict) or set(payload) != {"tasks"}:
                raise ValueError("plan response must contain only a tasks array.")
            tasks = payload["tasks"]
            if not isinstance(tasks, list) or not 1 <= len(tasks) <= 20:
                raise ValueError("tasks must contain 1-20 items.")
            subtasks = []
            for item in tasks:
                if not isinstance(item, dict):
                    raise ValueError("task entries must be objects.")
                allowed = {"task_id", "description", "required_capabilities", "depends_on"}
                if set(item) - allowed:
                    raise ValueError("task entry contains unsupported fields.")
                capabilities = item.get("required_capabilities")
                dependencies = item.get("depends_on", [])
                if not isinstance(capabilities, list) or not isinstance(dependencies, list):
                    raise ValueError("capabilities and dependencies must be arrays.")
                subtasks.append(SubtaskSpec(
                    subtask_id=item.get("task_id"),
                    description=item.get("description"),
                    required_capabilities=tuple(capabilities),
                    depends_on=tuple(dependencies),
                    requires_approval=True,
                ))
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ConversationError("Yuki could not validate the proposed task plan.") from exc
        return self.agent_coordinator.submit(
            actor_id=actor_id,
            idempotency_key=idempotency_key,
            subtasks=subtasks,
        )

    def dispatch_agent_plan(self, *, actor_id: str, plan_id: str) -> AgentPlan:
        """Queue ready subtasks after an explicit client dispatch action.

        Dispatch only creates durable workflow tasks. Subtask execution remains
        behind the workflow engine's own approval and worker authorization gates.
        """
        if self.agent_coordinator is None:
            raise ConversationError("Yuki's supervised agent coordinator is not configured.")
        return self.agent_coordinator.advance(actor_id=actor_id, plan_id=plan_id)

    def list_tasks(
        self, *, actor_id: str, state: str | None = None, limit: int = 50,
    ) -> list[TaskSummary]:
        """Return bounded, redacted task summaries for the companion activity view."""
        if self.task_runtime is None:
            raise ConversationError("Yuki's supervised task runtime is not configured.")
        try:
            return self.task_runtime.list_task_summaries(
                actor_id=actor_id, state=state, limit=limit,
            )
        except (PermissionError, ValueError):
            raise
        except Exception as exc:
            raise ConversationError("Yuki could not safely retrieve the task list.") from exc

    def list_specialists(self, *, actor_id: str) -> tuple[dict, ...]:
        """Return the coordinator's sanitized specialist catalog."""
        if self.agent_coordinator is None:
            raise ConversationError("Yuki's supervised agent coordinator is not configured.")
        try:
            return self.agent_coordinator.list_agents(actor_id=actor_id)
        except PermissionError:
            raise
        except Exception as exc:
            raise ConversationError("Yuki could not safely retrieve the specialist catalog.") from exc

    def get_agent_plan(self, *, actor_id: str, plan_id: str) -> AgentPlan:
        """Read a persisted agent plan for user review before dispatch."""
        if self.agent_coordinator is None:
            raise ConversationError("Yuki's supervised agent coordinator is not configured.")
        try:
            return self.agent_coordinator.get_plan(actor_id=actor_id, plan_id=plan_id)
        except (PermissionError, ValueError, KeyError):
            raise
        except Exception as exc:
            raise ConversationError("Yuki could not safely retrieve the agent plan.") from exc

    def get_task(self, *, actor_id: str, task_id: str) -> TaskRecord:
        """Return an authorized task definition for explicit human review."""
        if self.task_runtime is None:
            raise ConversationError("Yuki's supervised task runtime is not configured.")
        try:
            return self.task_runtime.get(actor_id=actor_id, task_id=task_id)
        except (PermissionError, ValueError, KeyError):
            raise
        except Exception as exc:
            raise ConversationError("Yuki could not safely retrieve this task definition.") from exc

    def task_progress(
        self, *, actor_id: str, task_id: str, after_sequence: int = 0,
        limit: int = 50,
    ) -> list[CompanionTaskUpdate]:
        """Read privacy-filtered incremental updates for an authorized task."""
        if self.task_updates is None:
            raise ConversationError("Yuki's supervised task runtime is not configured.")
        try:
            return self.task_updates.updates(
                actor_id=actor_id, task_id=task_id,
                after_sequence=after_sequence, limit=limit,
            )
        except PermissionError:
            raise
        except (ValueError, KeyError):
            raise
        except Exception as exc:
            raise ConversationError("Yuki could not safely retrieve task progress.") from exc

    def cancel_task(
        self, *, actor_id: str, task_id: str, expected_version: int,
    ) -> TaskRecord:
        """Request version-checked cancellation through the authorized task runtime."""
        if self.task_runtime is None:
            raise ConversationError("Yuki's supervised task runtime is not configured.")
        try:
            return self.task_runtime.cancel(
                actor_id=actor_id, task_id=task_id,
                expected_version=expected_version,
            )
        except (PermissionError, ValueError, KeyError):
            raise
        except Exception as exc:
            raise ConversationError("Yuki could not safely cancel this task.") from exc

    def approve_task(
        self, *, actor_id: str, task_id: str, session_id: str,
        expected_version: int,
    ) -> TaskRecord:
        """Approve the exact queued task definition for this authenticated session."""
        if self.task_runtime is None:
            raise ConversationError("Yuki's supervised task runtime is not configured.")
        try:
            return self.task_runtime.approve(
                actor_id=actor_id, task_id=task_id, session_id=session_id,
                expected_version=expected_version,
            )
        except (PermissionError, ValueError, KeyError, WorkflowConflict):
            raise
        except Exception as exc:
            raise ConversationError("Yuki could not safely approve this task.") from exc

    def retry_task(
        self, *, actor_id: str, task_id: str, expected_version: int,
    ) -> TaskRecord:
        """Create a fresh, approval-reset retry for failed/interrupted work."""
        if self.task_runtime is None:
            raise ConversationError("Yuki's supervised task runtime is not configured.")
        try:
            return self.task_runtime.retry_failed(
                actor_id=actor_id, task_id=task_id,
                expected_version=expected_version,
            )
        except (PermissionError, ValueError, KeyError, WorkflowConflict):
            raise
        except Exception as exc:
            raise ConversationError("Yuki could not safely retry this task.") from exc

    def cancel_agent_plan(self, *, actor_id: str, plan_id: str) -> AgentPlan:
        """Cancel pending and dispatched work through the authorized coordinator."""
        if self.agent_coordinator is None:
            raise ConversationError("Yuki's supervised agent coordinator is not configured.")
        try:
            return self.agent_coordinator.cancel_plan(
                actor_id=actor_id, plan_id=plan_id,
            )
        except (PermissionError, ValueError, KeyError):
            raise
        except Exception as exc:
            raise ConversationError("Yuki could not safely cancel this agent plan.") from exc

    def set_role(self, name: str) -> dict:
        return self.session.set_role(name)

    def current_role(self) -> dict:
        return self.session.current_role()

    def revoke_session_tasks(self, *, session_id: str) -> list[TaskRecord]:
        """Cancel durable work whose human approval belongs to this session."""
        if self.task_runtime is None:
            return []
        return self.task_runtime.revoke_session_approvals(session_id)

    def reset_conversation(self) -> None:
        self.session.reset()

    def memory_status(self) -> dict[str, bool]:
        return {
            "saving_enabled": self.memory.enabled,
            "context_enabled": self.memory.context_enabled,
        }

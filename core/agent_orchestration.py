"""Bounded, approval-gated orchestration for explicitly registered specialist agents.

Agents are trusted in-process handlers, not autonomous model instances. The
orchestrator executes a validated plan sequentially, respects dependencies,
and fails closed when an approval decision is unavailable or denied.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping
from uuid import uuid4

from core.agent_task_store import AgentTaskStore

from core.permissions import PermissionGate
from core.agent_results import validate_agent_result
from core.planner import PlanTask, Planner


@dataclass(frozen=True)
class Agent:
    name: str
    capabilities: tuple[str, ...]
    handler: Callable[[PlanTask, Mapping[str, object]], object]
    risk: str = "medium"


@dataclass(frozen=True)
class TaskExecution:
    task_id: str
    agent: str | None
    status: str
    result: object | None = None
    reason: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "task_id": self.task_id,
            "agent": self.agent,
            "status": self.status,
            "result": self.result,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class OrchestrationResult:
    executions: tuple[TaskExecution, ...]

    @property
    def completed(self) -> bool:
        return bool(self.executions) and all(
            item.status == "completed" for item in self.executions
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "completed": self.completed,
            "executions": [item.to_dict() for item in self.executions],
        }


class AgentRegistry:
    """Registry of explicitly trusted local handlers and their capabilities."""

    def __init__(
        self,
        agents: tuple[Agent, ...] = (),
        *,
        allowed_agents: tuple[str, ...] | list[str] | None = None,
    ) -> None:
        if allowed_agents is not None and (
            not isinstance(allowed_agents, (tuple, list))
            or len(allowed_agents) > 100
            or any(
                not isinstance(name, str)
                or not name
                or len(name) > 80
                or not name.replace("_", "").replace("-", "").isalnum()
                for name in allowed_agents
            )
            or len(set(allowed_agents)) != len(allowed_agents)
        ):
            raise ValueError("allowed_agents must contain at most 100 unique simple agent names.")
        self._allowed_agents = None if allowed_agents is None else frozenset(allowed_agents)
        self._agents: dict[str, Agent] = {}
        for agent in agents:
            self.register(agent)

    @classmethod
    def from_config(cls, agents: tuple[Agent, ...], config: Mapping[str, object]) -> "AgentRegistry":
        """Build a production registry from the explicit config allow-list."""
        allowed = config.get("agent_allowlist")
        if not isinstance(allowed, list) or any(not isinstance(name, str) for name in allowed):
            raise ValueError("Configuration must provide an agent_allowlist.")
        return cls(agents, allowed_agents=allowed)

    def register(self, agent: Agent) -> None:
        if not isinstance(agent, Agent):
            raise TypeError("agent must be an Agent.")
        if (
            not isinstance(agent.name, str)
            or not agent.name.strip()
            or len(agent.name) > 80
            or not agent.name.replace("_", "").replace("-", "").isalnum()
        ):
            raise ValueError("Agent name must be a bounded simple identifier.")
        if self._allowed_agents is not None and agent.name not in self._allowed_agents:
            raise ValueError("Agent is not present in the configured allow-list.")
        if agent.name in self._agents:
            raise ValueError(f"Duplicate agent name: {agent.name}")
        if (
            not isinstance(agent.capabilities, tuple)
            or not 1 <= len(agent.capabilities) <= 8
            or any(
                not isinstance(item, str)
                or not item
                or len(item) > 64
                or not item[0].islower()
                or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789_-" for char in item)
                for item in agent.capabilities
            )
            or len(set(agent.capabilities)) != len(agent.capabilities)
        ):
            raise ValueError("Agent capabilities must be 1-8 unique bounded identifiers.")
        if not callable(agent.handler):
            raise TypeError("Agent handler must be callable.")
        if not isinstance(agent.risk, str) or agent.risk not in {"low", "medium", "high"}:
            raise ValueError("Agent risk must be low, medium, or high.")
        self._agents[agent.name] = agent

    def resolve(self, capability: str) -> Agent | None:
        return self.resolve_all((capability,))

    def resolve_all(self, capabilities: tuple[str, ...]) -> Agent | None:
        """Resolve one specialist that owns every requested capability."""
        if (
            not isinstance(capabilities, tuple)
            or not capabilities
            or any(not isinstance(item, str) or not item for item in capabilities)
            or len(set(capabilities)) != len(capabilities)
        ):
            raise ValueError("capabilities must be a non-empty tuple of unique identifiers.")
        matches = [
            agent for agent in self._agents.values()
            if set(capabilities).issubset(agent.capabilities)
        ]
        if len(matches) > 1:
            raise ValueError("Requested capabilities have ambiguous agent ownership.")
        return matches[0] if matches else None

    def describe(self) -> tuple[dict[str, object], ...]:
        return tuple(
            {
                "name": agent.name,
                "capabilities": list(agent.capabilities),
                "risk": agent.risk,
            }
            for agent in sorted(self._agents.values(), key=lambda item: item.name)
        )


class AgentOrchestrator:
    """Execute at most ten planned tasks with explicit approval per task."""

    def __init__(
        self,
        registry: AgentRegistry,
        permission_gate: PermissionGate,
        *,
        max_tasks: int = 10,
        task_store: AgentTaskStore | None = None,
        max_tasks_per_agent: int = 5,
        security_audit_sink: Callable[[Mapping[str, object]], object] | None = None,
    ) -> None:
        if not isinstance(registry, AgentRegistry):
            raise TypeError("registry must be an AgentRegistry.")
        if not isinstance(permission_gate, PermissionGate):
            raise TypeError("permission_gate must be a PermissionGate.")
        if type(max_tasks) is not int or not 1 <= max_tasks <= 10:
            raise ValueError("max_tasks must be between 1 and 10.")
        self._registry = registry
        self._permission_gate = permission_gate
        if task_store is not None and not isinstance(task_store, AgentTaskStore):
            raise TypeError("task_store must be an AgentTaskStore or None.")
        if type(max_tasks_per_agent) is not int or not 1 <= max_tasks_per_agent <= max_tasks:
            raise ValueError("max_tasks_per_agent must be between 1 and max_tasks.")
        if security_audit_sink is not None and not callable(security_audit_sink):
            raise TypeError("security_audit_sink must be callable or None.")
        self._max_tasks = max_tasks
        self._task_store = task_store
        self._max_tasks_per_agent = max_tasks_per_agent
        self._security_audit_sink = security_audit_sink

    def execute(
        self, tasks: tuple[PlanTask, ...], *, execution_id: str | None = None,
        cancel_check: Callable[[], bool] | None = None, deadline: float | None = None,
    ) -> OrchestrationResult:
        validated = Planner.validate_tasks(tasks, max_steps=self._max_tasks)
        if cancel_check is not None and not callable(cancel_check):
            raise TypeError("cancel_check must be callable or None.")
        if deadline is not None and (type(deadline) not in (int, float) or deadline <= 0):
            raise ValueError("deadline must be a positive time.monotonic() deadline.")
        if self._task_store is not None:
            execution_id = execution_id or str(uuid4())
            if not self._task_store.create_execution(execution_id, validated):
                prior = self._task_store.get_execution(execution_id)
                return OrchestrationResult(tuple(TaskExecution(
                    item["task_id"], item["agent"], item["status"],
                    item["result"], item["reason"],
                ) for item in prior))
        elif execution_id is not None:
            raise ValueError("execution_id requires a configured task_store.")

        def persist(task_id: str, status: str, *, agent_name: str | None = None,
                    result: object = None, reason: str = "") -> None:
            if self._task_store is not None:
                if not self._task_store.transition(
                    execution_id, task_id, status, agent=agent_name, result=result, reason=reason
                ):
                    raise RuntimeError("Durable task state transition was rejected.")

        def stopped() -> str | None:
            if cancel_check is not None and cancel_check():
                return "Execution cancelled at a task boundary."
            if deadline is not None:
                import time
                if time.monotonic() >= deadline:
                    return "Execution deadline reached at a task boundary."
            return None
        completed: dict[str, object] = {}
        executions: list[TaskExecution] = []
        agent_task_counts: dict[str, int] = {}

        def security_event(event: str, task_id: str, agent_name: str | None, outcome: str) -> bool:
            if self._security_audit_sink is None:
                return True
            payload = {
                "event": event,
                "execution_id": execution_id,
                "task_id": task_id,
                "agent": agent_name,
                "outcome": outcome,
            }
            try:
                self._security_audit_sink(payload)
                return True
            except Exception:
                return False
        # Stable topological scheduling: preserve plan order whenever tasks are
        # independently runnable, without introducing background concurrency.
        pending = list(validated)
        while pending:
            progressed = False
            for task in tuple(pending):
                stop_reason = stopped()
                if stop_reason is not None:
                    persist(task.task_id, "cancelled", reason=stop_reason)
                    executions.append(TaskExecution(task.task_id, None, "cancelled", reason=stop_reason))
                    return OrchestrationResult(tuple(executions))
                if not all(dependency in completed for dependency in task.depends_on):
                    continue
                try:
                    agent = self._registry.resolve_all(task.required_capabilities)
                except ValueError as exc:
                    persist(task.task_id, "blocked", reason=str(exc))
                    executions.append(TaskExecution(task.task_id, None, "blocked", reason=str(exc)))
                    return OrchestrationResult(tuple(executions))
                if agent is None:
                    persist(task.task_id, "unavailable", reason="No single registered agent provides every required task capability.")
                    executions.append(TaskExecution(
                        task.task_id, None, "unavailable",
                        reason="No single registered agent provides every required task capability.",
                    ))
                    return OrchestrationResult(tuple(executions))
                if not set(task.required_capabilities).issubset(agent.capabilities):
                    persist(task.task_id, "blocked", agent_name=agent.name, reason="Runtime capability check failed.")
                    security_event("capability_denied", task.task_id, agent.name, "denied")
                    executions.append(TaskExecution(task.task_id, agent.name, "blocked", reason="Runtime capability check failed."))
                    return OrchestrationResult(tuple(executions))
                if agent_task_counts.get(agent.name, 0) >= self._max_tasks_per_agent:
                    persist(task.task_id, "blocked", agent_name=agent.name, reason="Per-agent task quota exceeded.")
                    security_event("quota_denied", task.task_id, agent.name, "denied")
                    executions.append(TaskExecution(task.task_id, agent.name, "blocked", reason="Per-agent task quota exceeded."))
                    return OrchestrationResult(tuple(executions))
                if task.requires_approval and not self._permission_gate.request(
                    f"agent:{agent.name}",
                    f"Approve task '{task.task_id}': {task.description}",
                    agent.risk,
                    task_id=task.task_id,
                    agent=agent.name,
                ):
                    persist(task.task_id, "denied", agent_name=agent.name, reason="Approval was not granted; no agent handler was invoked.")
                    executions.append(TaskExecution(
                        task.task_id, agent.name, "denied",
                        reason="Approval was not granted; no agent handler was invoked.",
                    ))
                    return OrchestrationResult(tuple(executions))
                dependency_results = {
                    dependency: completed[dependency] for dependency in task.depends_on
                }
                if not security_event("handler_authorized", task.task_id, agent.name, "allowed"):
                    persist(task.task_id, "denied", agent_name=agent.name, reason="Security audit unavailable; handler not invoked.")
                    executions.append(TaskExecution(task.task_id, agent.name, "denied", reason="Security audit unavailable; handler not invoked."))
                    return OrchestrationResult(tuple(executions))
                persist(task.task_id, "running", agent_name=agent.name)
                agent_task_counts[agent.name] = agent_task_counts.get(agent.name, 0) + 1
                try:
                    result = agent.handler(task, dependency_results)
                except Exception as exc:
                    persist(task.task_id, "failed", agent_name=agent.name, reason=f"Agent handler failed ({type(exc).__name__}).")
                    security_event("handler_finished", task.task_id, agent.name, "failed")
                    executions.append(TaskExecution(
                        task.task_id, agent.name, "failed",
                        reason=f"Agent handler failed ({type(exc).__name__}).",
                    ))
                    return OrchestrationResult(tuple(executions))
                try:
                    result = validate_agent_result(result)
                except ValueError:
                    persist(task.task_id, "failed", agent_name=agent.name, reason="Agent handler returned an invalid or oversized result.")
                    security_event("handler_finished", task.task_id, agent.name, "invalid_result")
                    executions.append(TaskExecution(
                        task.task_id, agent.name, "failed",
                        reason="Agent handler returned an invalid or oversized result.",
                    ))
                    return OrchestrationResult(tuple(executions))
                if not security_event("handler_finished", task.task_id, agent.name, "completed"):
                    persist(task.task_id, "failed", agent_name=agent.name, reason="Security audit unavailable after handler execution.")
                    executions.append(TaskExecution(task.task_id, agent.name, "failed", reason="Security audit unavailable after handler execution."))
                    return OrchestrationResult(tuple(executions))
                persist(task.task_id, "completed", agent_name=agent.name, result=result)
                completed[task.task_id] = result
                executions.append(TaskExecution(task.task_id, agent.name, "completed", result=result))
                pending.remove(task)
                progressed = True
            if not progressed:
                # Planner validation should make this unreachable, but keep the
                # executor fail-closed if plan validation changes in the future.
                blocked = pending[0]
                persist(blocked.task_id, "blocked", reason="Task dependencies could not be satisfied.")
                executions.append(TaskExecution(
                    blocked.task_id, None, "blocked",
                    reason="Task dependencies could not be satisfied.",
                ))
                break
        return OrchestrationResult(tuple(executions))

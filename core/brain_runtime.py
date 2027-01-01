"""Application service for Yuki Brain planning and durable specialist dispatch.

This layer coordinates the deterministic planner with the durable worker
runtime. It never executes specialist work; approval and execution remain
owned by the supervised worker runtime.
"""
from __future__ import annotations

from itertools import islice
from secrets import token_hex
from typing import Any

from automation.agent_coordinator import SubtaskSpec
from core.planner import PlanTask, Planner


class BrainRuntime:
    """Small composition service shared by interactive Brain commands."""

    def __init__(self, planner: Any, worker_runtime: Any) -> None:
        if not callable(getattr(planner, "decompose", None)):
            raise TypeError("planner must provide decompose().")
        coordinator = getattr(worker_runtime, "coordinator", None)
        actor_id = getattr(worker_runtime, "operator_actor_id", None)
        if not all(
            callable(getattr(coordinator, method, None))
            for method in ("submit", "advance", "get_plan")
        ):
            raise TypeError("worker_runtime must provide a complete specialist coordinator.")
        if not isinstance(actor_id, str) or not actor_id.strip():
            raise TypeError("worker_runtime must provide an operator actor identity.")
        self._planner = planner
        self._coordinator = coordinator
        self._actor_id = actor_id

    def create_plan(self, goal: str, *, idempotency_key: str | None = None):
        """Persist a bounded plan and expose dependency-ready tasks.

        Callers retrying the same user command may provide the same idempotency
        key. An omitted key represents a distinct explicit user command.
        """
        if not isinstance(goal, str) or not goal.strip() or len(goal) > 4000:
            raise ValueError("goal must be non-empty bounded text.")
        if idempotency_key is not None:
            if (
                not isinstance(idempotency_key, str)
                or not idempotency_key.strip()
                or len(idempotency_key) > 180
                or "\x00" in idempotency_key
            ):
                raise ValueError("idempotency_key must be non-empty bounded UTF-8 text.")
            try:
                encoded_key_size = len(idempotency_key.strip().encode("utf-8"))
            except UnicodeEncodeError as exc:
                raise ValueError("idempotency_key must be non-empty bounded UTF-8 text.") from exc
            if encoded_key_size > 180:
                raise ValueError("idempotency_key must be non-empty bounded UTF-8 text.")
            request_key = "brain:" + idempotency_key.strip()
        else:
            request_key = "brain:" + token_hex(16)
        raw_tasks = self._planner.decompose(goal.strip())
        # Bound consumption before conversion: injected planners are a trust
        # boundary too, and an unbounded iterable must not exhaust memory.
        try:
            tasks = tuple(islice(iter(raw_tasks), 11))
        except TypeError as exc:
            raise ValueError("planner must return an iterable of bounded tasks.") from exc
        if not 1 <= len(tasks) <= 10:
            raise ValueError("planner must return between 1 and 10 tasks.")
        # Revalidate at the application boundary. The injected planner may be
        # replaced by a plugin or test double; never assume it enforced the DAG
        # contract merely because the built-in Planner currently does so.
        try:
            normalized = tuple(
                PlanTask(
                    task_id=task.task_id,
                    description=task.description,
                    required_capabilities=task.required_capabilities,
                    depends_on=task.depends_on,
                    requires_approval=task.requires_approval,
                )
                for task in tasks
            )
        except AttributeError as exc:
            raise ValueError("planner tasks must provide the complete PlanTask contract.") from exc
        validated_tasks = Planner.validate_tasks(normalized, max_steps=10)
        subtasks = [
            SubtaskSpec(
                subtask_id=task.task_id,
                description=task.description,
                required_capabilities=task.required_capabilities,
                depends_on=task.depends_on,
                requires_approval=task.requires_approval,
            )
            for task in validated_tasks
        ]
        plan = self._coordinator.submit(
            actor_id=self._actor_id,
            idempotency_key=request_key,
            subtasks=subtasks,
        )
        return self._coordinator.advance(
            actor_id=self._actor_id,
            plan_id=plan.plan_id,
        )

    def get_plan(self, plan_id: str):
        """Read a persisted plan under the local operator authorization."""
        if not isinstance(plan_id, str) or not plan_id.strip() or len(plan_id) > 200:
            raise ValueError("plan_id must be non-empty bounded text.")
        return self._coordinator.get_plan(
            actor_id=self._actor_id,
            plan_id=plan_id.strip(),
        )

"""Validated, deterministic task-plan primitives for Yuki's task brain.

Plans are proposals/data, never authorization. This module validates bounded DAGs
and computes ready steps; execution and side effects remain in trusted handlers.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any


MAX_PLAN_STEPS = 32


def validate_task_plan(plan: Mapping[str, Any]) -> dict[str, Any]:
    """Return a canonical bounded plan or reject malformed/cyclic dependencies."""
    if not isinstance(plan, Mapping) or set(plan) != {"schema_version", "steps"}:
        raise ValueError("task plan must contain only schema_version and steps")
    if type(plan["schema_version"]) is not int or plan["schema_version"] != 1:
        raise ValueError("unsupported task plan schema_version")
    steps = plan["steps"]
    if not isinstance(steps, (list, tuple)) or not 1 <= len(steps) <= MAX_PLAN_STEPS:
        raise ValueError(f"task plan must contain between 1 and {MAX_PLAN_STEPS} steps")

    normalized: list[dict[str, Any]] = []
    by_id: dict[str, dict[str, Any]] = {}
    for step in steps:
        if not isinstance(step, Mapping) or set(step) != {"id", "title", "depends_on"}:
            raise ValueError("each task step must contain only id, title, and depends_on")
        step_id, title, dependencies = step["id"], step["title"], step["depends_on"]
        if (not isinstance(step_id, str) or not step_id.strip() or len(step_id) > 64
                or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-" for char in step_id)):
            raise ValueError("task step id must be a bounded identifier")
        if step_id in by_id:
            raise ValueError("task step ids must be unique")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 240:
            raise ValueError("task step title must be non-empty text of at most 240 characters")
        if not isinstance(dependencies, (list, tuple)) or len(dependencies) > MAX_PLAN_STEPS:
            raise ValueError("depends_on must be a bounded list")
        if any(not isinstance(dep, str) or not dep.strip() or len(dep) > 64 for dep in dependencies):
            raise ValueError("dependency ids must be bounded non-empty strings")
        if len(set(dependencies)) != len(dependencies):
            raise ValueError("dependency ids must be unique")
        if step_id in dependencies:
            raise ValueError("a task step cannot depend on itself")
        item = {"id": step_id, "title": title.strip(), "depends_on": list(dependencies)}
        by_id[step_id] = item
        normalized.append(item)

    for item in normalized:
        if any(dep not in by_id for dep in item["depends_on"]):
            raise ValueError(f"task step {item['id']} references an unknown dependency")

    # Kahn's algorithm validates acyclicity without relying on caller order.
    completed: set[str] = set()
    while len(completed) < len(normalized):
        ready = [
            item["id"] for item in normalized
            if item["id"] not in completed
            and all(dep in completed for dep in item["depends_on"])
        ]
        if not ready:
            raise ValueError("task plan dependencies contain a cycle")
        completed.update(ready)

    return {"schema_version": 1, "steps": normalized}


def ready_task_steps(
    plan: Mapping[str, Any], completed_step_ids: list[str] | tuple[str, ...],
) -> list[dict[str, Any]]:
    """Return not-yet-completed steps whose dependencies are all complete."""
    canonical = validate_task_plan(plan)
    if not isinstance(completed_step_ids, (list, tuple)):
        raise TypeError("completed_step_ids must be a list or tuple")
    if any(not isinstance(item, str) for item in completed_step_ids):
        raise ValueError("completed_step_ids must contain only strings")
    if len(set(completed_step_ids)) != len(completed_step_ids):
        raise ValueError("completed_step_ids must be unique")
    known = {step["id"] for step in canonical["steps"]}
    if any(item not in known for item in completed_step_ids):
        raise ValueError("completed_step_ids contains an unknown step")
    completed = set(completed_step_ids)
    return [
        {"id": step["id"], "title": step["title"], "depends_on": list(step["depends_on"])}
        for step in canonical["steps"]
        if step["id"] not in completed
        and all(dep in completed for dep in step["depends_on"])
    ]


def complete_task_step(
    plan: Mapping[str, Any],
    completed_step_ids: list[str] | tuple[str, ...],
    step_id: str,
) -> list[str]:
    """Advance progress only for a currently dependency-ready step."""
    ready = ready_task_steps(plan, completed_step_ids)
    if not any(item["id"] == step_id for item in ready):
        raise ValueError("task step is not currently ready to complete")
    return [*completed_step_ids, step_id]

def advance_task_plan_checkpoint(
    plan: Mapping[str, Any],
    checkpoint: Mapping[str, Any],
    step_id: str,
) -> dict[str, Any]:
    """Return a checkpoint with one dependency-ready plan step durably represented.

    This is a pure transition helper: callers must invoke it only after an
    authoritative executor confirms the step's outcome. It does not execute
    work, authorize tools, or infer completion from model prose.
    """
    required = {"schema_version", "completed_step_ids", "pending_step_id", "working_state"}
    if not isinstance(checkpoint, Mapping) or set(checkpoint) != required:
        raise ValueError("checkpoint schema is invalid")
    if type(checkpoint["schema_version"]) is not int or checkpoint["schema_version"] != 1:
        raise ValueError("unsupported checkpoint schema_version")
    state = checkpoint["working_state"]
    if not isinstance(state, Mapping):
        raise ValueError("checkpoint working_state must be an object")
    completed = state.get("task_plan_completed_step_ids", [])
    if not isinstance(completed, list):
        raise ValueError("task-plan progress must be a list")
    next_completed = complete_task_step(plan, completed, step_id)
    next_state = dict(state)
    next_state["task_plan_completed_step_ids"] = next_completed
    next_state["task_plan_schema_version"] = 1
    next_pending = checkpoint["pending_step_id"]
    if next_pending == step_id:
        next_pending = None
    return {
        "schema_version": 1,
        "completed_step_ids": list(next_completed),
        "pending_step_id": next_pending,
        "working_state": next_state,
    }

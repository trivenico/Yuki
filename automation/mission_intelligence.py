"""Trust boundary for model-proposed mission drafts.

This module validates structure only. It does not call a model, infer trusted
permissions, attach evidence contracts, authorize side effects, or execute work.
All proposed subtasks default to explicit approval regardless of model output.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from automation.agent_coordinator import AgentPlanError, SubtaskSpec, SpecialistAgentCoordinator


@dataclass(frozen=True, slots=True)
class MissionDraft:
    objective: str
    summary: str
    subtasks: tuple[SubtaskSpec, ...]


def parse_untrusted_mission_draft(payload: Any) -> MissionDraft:
    """Parse a strict, bounded model/user draft into conservative typed subtasks."""
    if not isinstance(payload, dict) or set(payload) != {"objective", "summary", "subtasks"}:
        raise ValueError("mission draft has an invalid top-level schema")
    objective = payload["objective"]
    summary = payload["summary"]
    if not isinstance(objective, str) or not objective.strip() or len(objective) > 4000 or "\\x00" in objective:
        raise ValueError("objective must be bounded text")
    if not isinstance(summary, str) or not summary.strip() or len(summary) > 2000 or "\\x00" in summary:
        raise ValueError("summary must be bounded text")
    raw_tasks = payload["subtasks"]
    if not isinstance(raw_tasks, list) or not 1 <= len(raw_tasks) <= 20:
        raise ValueError("subtasks must contain 1 to 20 items")

    parsed = []
    required = {
        "subtask_id", "description", "required_capabilities",
        "required_permissions", "depends_on", "requires_approval",
    }
    for item in raw_tasks:
        if not isinstance(item, dict) or set(item) != required:
            raise ValueError("subtask has an invalid schema")
        for field in ("required_capabilities", "required_permissions", "depends_on"):
            if not isinstance(item[field], list) or len(item[field]) > 20:
                raise ValueError("subtask collections must be bounded arrays")
            if any(not isinstance(value, str) for value in item[field]):
                raise ValueError("subtask collection values must be text")
        if type(item["requires_approval"]) is not bool:
            raise ValueError("requires_approval must be boolean")
        parsed.append(SubtaskSpec(
            subtask_id=item["subtask_id"],
            description=item["description"],
            required_capabilities=tuple(item["required_capabilities"]),
            required_permissions=tuple(item["required_permissions"]),
            depends_on=tuple(item["depends_on"]),
            # Untrusted planning output can never lower the approval boundary.
            requires_approval=True,
        ))
    validated = SpecialistAgentCoordinator._validate_subtasks(tuple(parsed), 20)
    return MissionDraft(objective=objective.strip(), summary=summary.strip(), subtasks=validated)

"""Small, reviewed first cohort for Yuki's bounded text-only specialist worker.

These definitions are executable registrations, unlike the 100-item planning
catalog. They grant no filesystem, shell, browser, or write permissions.
"""
from __future__ import annotations

from automation.agent_coordinator import SpecialistAgent


_INITIAL_SPECIALISTS: tuple[tuple[str, str, str, str], ...] = (
    ("research-analyst", "Research Analyst", "research-analyst", "research"),
    ("code-reviewer", "Code Reviewer", "code-reviewer", "coding"),
    ("test-engineer", "Test Engineer", "test-engineer", "testing"),
    ("security-architect", "Security Architect", "security-architect", "security"),
)


def build_initial_specialist_cohort() -> tuple[tuple[SpecialistAgent, ...], dict[str, str]]:
    """Return the reviewed read-only cohort and its provider role mapping."""
    agents = tuple(
        SpecialistAgent(
            agent_id=agent_id,
            name=name,
            capabilities=frozenset({capability_id}),
            action="emit",
            permissions=frozenset(),
            enabled=True,
        )
        for agent_id, name, capability_id, _role in _INITIAL_SPECIALISTS
    )
    roles = {agent_id: role for agent_id, _name, _capability, role in _INITIAL_SPECIALISTS}
    return agents, roles

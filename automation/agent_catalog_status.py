"""Read-only projection of catalog roles onto the trusted specialist registry.

The coordinator remains the source of truth for registrations. This module
never registers, enables, activates, dispatches, or executes an agent.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from automation.capability_catalog import CAPABILITIES, catalog_summary


def build_agent_catalog_status(
    registered_agents: Iterable[Mapping[str, Any]],
    handler_ids: Iterable[str] = (),
) -> dict[str, Any]:
    """Join catalog capability IDs to sanitized coordinator registrations."""
    handlers = frozenset(handler_ids)
    registrations = tuple(registered_agents)
    by_capability: dict[str, list[dict[str, Any]]] = {}
    for agent in registrations:
        if not isinstance(agent, Mapping):
            raise TypeError("registered agent entries must be mappings")
        agent_id = agent.get("agent_id")
        capabilities = agent.get("capabilities", ())
        if not isinstance(agent_id, str) or not agent_id:
            raise ValueError("registered agent ID is invalid")
        if not isinstance(capabilities, (tuple, list)) or any(
            not isinstance(value, str) for value in capabilities
        ):
            raise ValueError("registered agent capabilities are invalid")
        for capability_id in set(capabilities):
            by_capability.setdefault(capability_id, []).append({
                "agent_id": agent_id,
                "enabled": agent.get("enabled") is True,
                "handler_registered": agent_id in handlers,
            })

    entries = []
    for capability in CAPABILITIES:
        matches = sorted(by_capability.get(capability.capability_id, ()),
                         key=lambda item: item["agent_id"])
        enabled = [item for item in matches if item["enabled"]]
        backed = [item for item in enabled if item["handler_registered"]]
        status = (
            "handler_registered" if backed else
            "registered_without_handler" if enabled else
            "registered_disabled" if matches else
            "planned"
        )
        entries.append({
            "capability_id": capability.capability_id,
            "name": capability.name,
            "domain": capability.domain,
            "description": capability.description,
            "status": status,
            "registrations": matches,
        })

    summary = catalog_summary()
    counts = {key: 0 for key in (
        "planned", "registered_disabled", "registered_without_handler",
        "handler_registered",
    )}
    for entry in entries:
        counts[entry["status"]] += 1
    return {
        "total": summary["total"],
        "domains": summary["domains"],
        "statuses": counts,
        "entries": entries,
        "execution_enabled": False,
        "semantics": (
            "Registry projection only. A handler registration is not proof of "
            "provider health, task approval, successful execution, or agent readiness."
        ),
    }

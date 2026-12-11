"""Read-only inventory of integrations composed by the main CLI runtime."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from automation.capability_catalog import catalog_summary


def build_integration_report(
    components: Mapping[str, Any],
    config: Mapping[str, Any],
    *,
    registered_skill_count: int = 0,
) -> dict[str, Any]:
    """Describe composition and opt-in state; never probe or execute integrations."""
    if not isinstance(components, Mapping) or not isinstance(config, Mapping):
        raise TypeError("components and config must be mappings")

    definitions = (
        ("provider", "AI provider", True, None, "Configured provider adapter; inference and credentials are not verified."),
        ("conversation_runtime", "Persistent Brain conversation", True, None, "Durable conversation service composition."),
        ("task_runtime", "Durable task execution", True, None, "Durable task runtime composition; handlers and workers are separately gated."),
        ("specialist_runtime", "Specialist workers", False, None, "Local specialist runtime composition; no worker is started by this report."),
        ("memory", "Owner-scoped conversation memory", False, None, "Optional memory provider composition."),
        ("searchable_memory", "Searchable local memory", False, None, "Local retrieval adapter composition."),
        ("planner", "Executive planner", True, None, "Proposal generation; planning does not imply dispatch."),
        ("knowledge_indexer", "Knowledge indexing", False, None, "Workspace knowledge indexer composition."),
        ("recovery_engine", "Approval-gated recovery", False, None, "Recovery handlers require their own approval path."),
        ("stt", "Speech recognition", False, "voice_enabled", "Voice is opt-in; microphone access is not probed."),
        ("tts", "Speech synthesis", False, "voice_enabled", "TTS is opt-in; automatic conversation playback is not wired."),
        ("wakeword", "Wake-word detector", False, "wakeword_enabled", "Manual detector composition only; no background listener starts."),
        ("recon", "Network reconnaissance", False, "security_lab_enabled", "Requires security-lab configuration and per-operation approval."),
        ("sandbox", "Docker sandbox", False, "sandbox_enabled", "Requires sandbox configuration, Docker, and per-operation approval."),
        ("firewall", "Firewall management", False, "firewall_enabled", "Requires firewall configuration; dry-run and approval policy still apply."),
        ("sniffer", "Packet capture", False, "security_lab_enabled", "Requires security-lab configuration; no capture starts from this inventory."),
        ("exploit_runner", "Exploit runner", False, None, "Object is composed, but exploit execution is not implemented."),
        ("skill_agent", "Guarded skill registry", True, None, "Registered skill descriptors are available; each action remains permission-gated."),
        ("task_agent", "Approval-gated task agent", True, None, "Bounded task agent composition; tool execution remains restricted."),
    )
    rows = []
    for key, label, required, flag, detail in definitions:
        present = components.get(key) is not None
        enabled = bool(config.get(flag, False)) if flag else None
        if flag and not enabled:
            status = "disabled"
            rendered_detail = "Disabled by configuration; no integration is activated."
        elif present:
            status = "composed"
            rendered_detail = detail
        else:
            status = "unavailable" if required or (flag and enabled) else "not_configured"
            rendered_detail = "Required component was not composed." if required else "Optional component is not configured."
        rows.append({
            "key": key,
            "name": label,
            "status": status,
            "detail": rendered_detail,
            "required": required,
        })
    rows.append({
        "key": "registered_skills",
        "name": "Registered skill count",
        "status": "inventory_only",
        "detail": f"{max(0, int(registered_skill_count))} skill descriptors; count does not prove end-to-end readiness.",
        "required": False,
    })
    catalog = catalog_summary()
    return {
        "status": "degraded" if any(row["status"] == "unavailable" for row in rows) else "composed",
        "semantics": "Composition and configuration only; no network, model, device, or tool execution probes were performed.",
        "integrations": rows,
        "agent_catalog": {
            "total": catalog["total"],
            "domains": catalog["domains"],
            "statuses": catalog["statuses"],
            "execution_enabled": False,
            "detail": "Catalog entries are specialist role specifications, not running agents or executable handlers.",
        },
    }

"""Structured status reporting for the composed local Yuki Brain runtime."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_COMPONENTS = (
    ("provider", "Provider adapter", True),
    ("skill_agent", "Guarded skill agent", True),
    ("task_agent", "Bounded task agent", True),
    ("conversation_runtime", "Durable conversation service", True),
    ("task_runtime", "Durable task execution runtime", True),
    ("specialist_runtime", "Local specialist runtime", False),
    ("memory", "Opt-in owner-scoped memory", False),
    ("searchable_memory", "Searchable memory", False),
    ("planner", "Executive planner", True),
    ("knowledge_indexer", "Knowledge indexer", False),
    ("recovery_engine", "Approval-gated recovery engine", False),
)


def build_brain_status(
    components: Mapping[str, Any],
    *,
    voice_enabled: bool = False,
    wakeword_configured: bool = False,
    network_features_enabled: bool = False,
) -> dict[str, Any]:
    """Describe composed capabilities without starting workers or probing networks.

    Presence means the composition root supplied an object; it does not claim
    that remote providers, external services, or model inference were tested.
    """
    if not isinstance(components, Mapping):
        raise TypeError("components must be a mapping")
    rows: list[dict[str, str]] = []
    for key, label, required in _COMPONENTS:
        present = components.get(key) is not None
        status = "composed" if present else ("unavailable" if required else "not_configured")
        rows.append({
            "key": key,
            "name": label,
            "status": status,
            "detail": (
                "Composed; runtime availability is not probed."
                if present else
                ("Required Brain service was not composed." if required else "Optional capability is not configured.")
            ),
        })

    task_runtime = components.get("task_runtime")
    task_plan_ready = task_runtime is not None and getattr(task_runtime, "task_orchestrator", None) is not None
    rows.append({
        "key": "task_plan_handlers",
        "name": "Trusted local task-plan handlers",
        "status": "composed" if task_plan_ready else "not_configured",
        "detail": "Supplied-evidence research/reporting only." if task_plan_ready else "No trusted task-plan handler registry is configured.",
    })
    rows.append({
        "key": "voice",
        "name": "Voice STT/TTS",
        "status": (
            "disabled" if not voice_enabled else
            "configured" if components.get("stt") is not None and components.get("tts") is not None else
            "unavailable"
        ),
        "detail": (
            "Voice is opt-in and currently disabled." if not voice_enabled else
            "Configured; microphone and speech synthesis are not probed."
            if components.get("stt") is not None and components.get("tts") is not None else
            "Voice is enabled but STT or TTS was not composed."
        ),
    })
    rows.append({
        "key": "wakeword",
        "name": "Wake-word listener",
        "status": (
            "disabled" if not wakeword_configured else
            "manual" if components.get("wakeword") is not None else
            "unavailable"
        ),
        "detail": (
            "No wake-word model configured." if not wakeword_configured else
            "Configured for manual activation; no background listener is started."
            if components.get("wakeword") is not None else
            "A wake-word model is configured but its detector was not composed."
        ),
    })
    rows.append({
        "key": "network_security",
        "name": "Network recon / sandbox / firewall",
        "status": "configured" if network_features_enabled else "disabled",
        "detail": "Feature flags enable selected integrations; operations remain approval-gated." if network_features_enabled else "Disabled by configuration.",
    })

    # Memory is explicitly opt-in; its absence must not degrade the essential
    # conversation/task runtime. The planner and durable execution surfaces are
    # required for the current Brain composition contract.
    required_unavailable = any(
        row["status"] == "unavailable"
        for row in rows if row["key"] in {
            "provider", "skill_agent", "task_agent",
            "conversation_runtime", "task_runtime", "planner",
        }
    )
    return {
        "status": "degraded" if required_unavailable else "composed",
        "components": rows,
        "tool_execution": "deny_all",
        "tool_execution_detail": "Durable chat and durable task tools remain deny-all until a reviewed, owner-scoped registry is integrated.",
        "runtime_probe": "not_performed",
    }

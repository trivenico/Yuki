"""Read-only intelligence status assembled from local, non-secret metadata.

The report never initializes a provider, probes a network endpoint, executes a
tool, or treats component presence as production acceptance.
"""
from __future__ import annotations

import os
import platform
import re
from collections.abc import Mapping
from typing import Any, Callable

from providers.catalog import build_provider_catalog

_PROVIDER_ID = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_CAPABILITY_ID = re.compile(r"^[a-z][a-z0-9_.:-]{0,63}$")
_STATUS_ID = re.compile(r"^[a-z0-9_]{1,64}$")


def _safe_text(value: Any, *, limit: int = 96) -> str:
    if not isinstance(value, str):
        return "unknown"
    value = value.strip()
    if not value or len(value) > limit or any(ord(char) < 32 for char in value):
        return "unknown"
    return value


def _safe_provider(item: Any) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    name = item.get("name")
    if not isinstance(name, str) or not _PROVIDER_ID.fullmatch(name):
        return None
    capabilities = item.get("capabilities", [])
    safe_capabilities = []
    if isinstance(capabilities, (list, tuple)):
        for capability in capabilities[:16]:
            if isinstance(capability, str) and _CAPABILITY_ID.fullmatch(capability):
                safe_capabilities.append(capability)
    status = item.get("status")
    return {
        "name": name,
        "label": _safe_text(item.get("label")),
        "implemented": item.get("implemented") is True,
        "catalog_ready": item.get("ready") is True,
        "selected": item.get("selected") is True,
        "privacy": _safe_text(item.get("privacy"), limit=64),
        "capabilities": safe_capabilities,
        "status": status if isinstance(status, str) and _STATUS_ID.fullmatch(status) else "unknown",
    }


def build_intelligence_status(
    config: dict[str, Any],
    *,
    environ: Mapping[str, str] | None = None,
    provider_catalog_builder: Callable[..., list[dict[str, Any]]] = build_provider_catalog,
) -> dict[str, Any]:
    """Return bounded local runtime/provider metadata without network or model I/O."""
    if not isinstance(config, dict):
        raise TypeError("config must be a dictionary")
    if not callable(provider_catalog_builder):
        raise TypeError("provider_catalog_builder must be callable")
    environment = os.environ if environ is None else environ
    catalog = provider_catalog_builder(config=config, environ=environment)
    if not isinstance(catalog, list) or len(catalog) > 64:
        raise TypeError("provider catalog must be a bounded list")
    providers = [safe for item in catalog if (safe := _safe_provider(item)) is not None]

    raw_selected = config.get("provider", "unconfigured")
    selected = raw_selected.strip().lower() if isinstance(raw_selected, str) else "unconfigured"
    if not _PROVIDER_ID.fullmatch(selected):
        selected = "unconfigured"
    selected_provider = next((item for item in providers if item["name"] == selected), None)
    if selected_provider is None:
        selected_provider = {
            "name": selected, "label": "unknown", "implemented": False,
            "catalog_ready": False, "selected": True, "privacy": "unknown",
            "capabilities": [], "status": "not_in_provider_catalog",
        }

    return {
        "schema_version": 1,
        "read_only": True,
        "network_requests_performed": False,
        "provider_initialized": False,
        "tool_execution_enabled": False,
        "intelligence_maturity": "foundations_in_development",
        "foundations_note": "Repository component presence is not evidence of end-to-end production acceptance.",
        "agi_claim": False,
        "asi_claim": False,
        "agi_assessment": {
            "status": "not_assessed",
            "reason": "No validated cross-domain benchmark suite has been run against a declared reference standard.",
            "axes": {"performance": "not_assessed", "generality": "not_assessed", "autonomy": "policy_ceiling_only"},
        },
        "runtime": {
            "python": _safe_text(platform.python_version(), limit=32),
            "implementation": _safe_text(platform.python_implementation(), limit=32),
            "system": _safe_text(platform.system(), limit=32),
            "machine": _safe_text(platform.machine(), limit=64),
        },
        "model_independent_foundations": [
            {"capability": "durable_task_orchestration", "status": "component_present_not_end_to_end_verified"},
            {"capability": "approval_and_permission_boundaries", "status": "component_present_not_end_to_end_verified"},
            {"capability": "provider_independent_application_runtime", "status": "component_present_not_end_to_end_verified"},
            {"capability": "consent_gated_owner_memory", "status": "component_present_not_end_to_end_verified"},
            {"capability": "specialist_catalog", "status": "component_present_not_end_to_end_verified"},
        ],
        "selected_provider": selected_provider,
        "providers": providers,
        "routing_policy": {
            "implicit_cloud_fallback": False,
            "cloud_requires_explicit_task_authorization": True,
            "privacy_policy_overrides_model_preference": True,
        },
    }


__all__ = ["build_intelligence_status"]

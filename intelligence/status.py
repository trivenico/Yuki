"""Read-only, model-independent intelligence status for Yuki.

This module reports verified architecture foundations separately from model
availability. It never probes providers, selects a model, executes tools, or
labels Yuki as AGI/ASI.
"""
from __future__ import annotations

import os
import re
from collections.abc import Mapping
from typing import Any, Callable

from core.resource_profile import build_resource_profile
from providers.catalog import build_provider_catalog

_PROVIDER_ID = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_CAPABILITY_ID = re.compile(r"^[a-z][a-z0-9_.:-]{0,63}$")
_PROFILE_NAMES = {"unknown", "micro", "lite", "standard", "workstation"}
_PROFILE_INTEGER_BOUNDS = {
    "total_memory_bytes": (1, 1 << 60),
    "recommended_model_memory_bytes": (0, 1 << 60),
    "max_context_tokens": (1, 10_000_000),
    "max_concurrent_tasks": (1, 1024),
}


def _safe_profile(profile: Any) -> dict[str, Any]:
    """Project resource data onto a small, typed, bounded public schema."""
    to_dict = getattr(profile, "to_dict", None)
    raw = to_dict() if callable(to_dict) else profile
    if not isinstance(raw, Mapping):
        raise TypeError("resource profile must expose a mapping or to_dict()")

    name = raw.get("name")
    if not isinstance(name, str) or name not in _PROFILE_NAMES:
        name = "unknown"
    safe: dict[str, Any] = {"name": name}
    for key, (minimum, maximum) in _PROFILE_INTEGER_BOUNDS.items():
        value = raw.get(key)
        safe[key] = value if type(value) is int and minimum <= value <= maximum else None
    for key in ("model_loading_allowed", "voice_recommended"):
        value = raw.get(key)
        safe[key] = value if type(value) is bool else False
    detection = raw.get("detection")
    if isinstance(detection, str) and len(detection) <= 160 and not any(ord(c) < 32 for c in detection):
        safe["detection"] = detection
    else:
        safe["detection"] = "unavailable"
    return safe


def _safe_provider_text(value: Any, *, limit: int = 96) -> str:
    if not isinstance(value, str):
        return "unknown"
    value = value.strip()
    if not value or len(value) > limit or any(ord(char) < 32 for char in value):
        return "unknown"
    return value


def _safe_provider(item: dict[str, Any]) -> dict[str, Any] | None:
    name = item.get("name")
    if not isinstance(name, str) or not _PROVIDER_ID.fullmatch(name):
        return None
    raw_capabilities = item.get("capabilities", [])
    capabilities = []
    if isinstance(raw_capabilities, (list, tuple)):
        for capability in raw_capabilities[:16]:
            if isinstance(capability, str) and _CAPABILITY_ID.fullmatch(capability):
                capabilities.append(capability)
    raw_status = item.get("status")
    safe_status = raw_status if isinstance(raw_status, str) and re.fullmatch(r"[a-z0-9_]{1,64}", raw_status) else "unknown"
    return {
        "name": name,
        "label": _safe_provider_text(item.get("label")),
        "implemented": item.get("implemented") is True,
        "catalog_ready": item.get("ready") is True,
        "selected": item.get("selected") is True,
        "privacy": _safe_provider_text(item.get("privacy"), limit=64),
        "capabilities": capabilities,
        "status": safe_status,
    }


def build_intelligence_status(
    config: dict[str, Any],
    *,
    environ: Mapping[str, str] | None = None,
    resource_profile_builder: Callable[[], Any] | None = None,
    provider_catalog_builder: Callable[..., list[dict[str, Any]]] = build_provider_catalog,
) -> dict[str, Any]:
    """Return a bounded, secret-free status snapshot without model/network I/O."""
    if not isinstance(config, dict):
        raise TypeError("config must be a dictionary")
    if resource_profile_builder is not None and not callable(resource_profile_builder):
        raise TypeError("resource_profile_builder must be callable or None")
    if not callable(provider_catalog_builder):
        raise TypeError("provider_catalog_builder must be callable")

    environment = os.environ if environ is None else environ
    # Use the same host-side resource profile as provider admission and doctor.
    # The profile is read-only hardware metadata, not a guarantee that a model
    # fits; an explicit builder remains injectable for deterministic tests.
    profile_builder = (
        build_resource_profile
        if resource_profile_builder is None
        else resource_profile_builder
    )
    try:
        raw_profile = profile_builder()
    except Exception:
        # Host resource discovery is advisory. A broken OS probe must not make
        # the read-only intelligence status command unavailable or leak an
        # exception message that may contain host paths or implementation data.
        profile_dict = _safe_profile({})
    else:
        profile_dict = _safe_profile(raw_profile)

    catalog = provider_catalog_builder(config=config, environ=environment)
    if not isinstance(catalog, list) or len(catalog) > 64:
        raise TypeError("provider catalog must be a bounded list")

    safe_providers = []
    for item in catalog:
        if isinstance(item, dict):
            safe_item = _safe_provider(item)
            if safe_item is not None:
                safe_providers.append(safe_item)

    raw_selected = config.get("provider", "unconfigured")
    selected = raw_selected.strip().lower() if isinstance(raw_selected, str) else "unconfigured"
    if not _PROVIDER_ID.fullmatch(selected):
        selected = "unconfigured"
    selected_entry = next((item for item in safe_providers if item["name"] == selected), None)
    if selected_entry is None:
        selected_entry = {
            "name": selected,
            "label": "unknown",
            "implemented": False,
            "catalog_ready": False,
            "selected": True,
            "privacy": "unknown",
            "capabilities": [],
            "status": "not_in_provider_catalog",
        }

    return {
        "schema_version": 1,
        "read_only": True,
        "network_requests_performed": False,
        "tool_execution_enabled": False,
        "intelligence_maturity": "foundations_in_development",
        "agi_claim": False,
        "asi_claim": False,
        "agi_assessment": {
            "status": "not_assessed",
            "reason": "No validated cross-domain benchmark suite has been run against a declared reference standard.",
            "axes": {
                "performance": "not_assessed",
                "generality": "not_assessed",
                "autonomy": "policy_ceiling_only",
            },
        },
        "model_independent_foundations": [
            {"capability": "deterministic_planning", "status": "repository_foundation"},
            {"capability": "durable_task_orchestration", "status": "repository_foundation"},
            {"capability": "approval_and_permission_boundaries", "status": "repository_foundation"},
            {"capability": "provider_independent_application_runtime", "status": "repository_foundation"},
            {"capability": "consent_gated_owner_memory", "status": "repository_foundation"},
        ],
        "resource_profile": profile_dict,
        "selected_provider": selected_entry,
        "providers": safe_providers,
        "routing_policy": {
            "default": "explicitly_selected_provider",
            "implicit_cloud_fallback": False,
            "cloud_requires_explicit_task_allowlist": True,
            "classified_routing_api": "HybridProvider.generate_classified",
            "cloud_requires_public_data_and_explicit_task_consent": True,
            "internal_confidential_restricted_and_unspecified_data": "local_only",
            "privacy_policy_overrides_model_preference": True,
            "capability_matching": "caller_supplied_verified_capability_sets",
        },
    }


__all__ = ["build_intelligence_status"]

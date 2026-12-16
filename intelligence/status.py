"""Read-only, model-independent intelligence status for Yuki.

This module reports verified architecture foundations separately from model
availability. It never probes providers, selects a model, executes tools, or
labels Yuki as AGI/ASI.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any, Callable

from core.resource_profile import build_resource_profile
from providers.catalog import build_provider_catalog


def build_intelligence_status(
    config: dict[str, Any],
    *,
    environ: Mapping[str, str] | None = None,
    resource_profile_builder: Callable[[], Any] = build_resource_profile,
    provider_catalog_builder: Callable[..., list[dict[str, Any]]] = build_provider_catalog,
) -> dict[str, Any]:
    """Return a bounded, secret-free status snapshot without model/network I/O."""
    if not isinstance(config, dict):
        raise TypeError("config must be a dictionary")
    if not callable(resource_profile_builder) or not callable(provider_catalog_builder):
        raise TypeError("status builders must be callable")

    environment = os.environ if environ is None else environ
    profile = resource_profile_builder()
    profile_dict = profile.to_dict() if callable(getattr(profile, "to_dict", None)) else None
    if not isinstance(profile_dict, dict):
        raise TypeError("resource profile must expose to_dict()")

    catalog = provider_catalog_builder(config=config, environ=environment)
    if not isinstance(catalog, list):
        raise TypeError("provider catalog must be a list")

    safe_providers = []
    for item in catalog:
        if not isinstance(item, dict):
            continue
        safe_providers.append({
            "name": item.get("name"),
            "label": item.get("label"),
            "implemented": item.get("implemented") is True,
            "catalog_ready": item.get("ready") is True,
            "selected": item.get("selected") is True,
            "privacy": item.get("privacy", "unknown"),
            "capabilities": list(item.get("capabilities", []))
            if isinstance(item.get("capabilities", []), (list, tuple)) else [],
            "status": item.get("status", "unknown"),
        })

    selected = str(config.get("provider", "unconfigured")).strip().lower()
    selected_entry = next((item for item in safe_providers if item["name"] == selected), None)
    if selected_entry is None:
        selected_entry = {
            "name": selected,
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

"""Deterministic, privacy-aware routing decisions for model providers.

The policy chooses a provider only from caller-supplied, verified capabilities.
It does not inspect prompts, perform network I/O, construct providers, or execute
tools. Callers remain responsible for obtaining consent and classifying data.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import FrozenSet, Iterable

_DATA_CLASSES = frozenset({"public", "internal", "confidential", "restricted", "unspecified"})


@dataclass(frozen=True)
class RouteDecision:
    provider: str
    reason: str
    allowed: bool
    required_capabilities: tuple[str, ...]
    data_classification: str


def decide_provider_route(
    *,
    task: str,
    data_classification: str,
    cloud_task_allowlist: Iterable[str],
    cloud_consent: bool,
    local_available: bool,
    cloud_available: bool,
    required_capabilities: Iterable[str] = (),
    local_capabilities: Iterable[str] = ("text",),
    cloud_capabilities: Iterable[str] = ("text",),
) -> RouteDecision:
    """Choose local/cloud deterministically, with privacy taking precedence.

    Cloud routing is permitted only for public data, a task explicitly listed in
    the cloud allowlist, explicit per-task consent, and a ready cloud provider.
    Confidential, restricted, internal and unclassified data remain local.
    """
    if not isinstance(task, str) or not task.strip():
        raise ValueError("task must be a non-empty string")
    classification = str(data_classification).strip().lower()
    if classification not in _DATA_CLASSES:
        raise ValueError("unsupported data classification")
    if not isinstance(cloud_consent, bool):
        raise TypeError("cloud_consent must be a boolean")

    allowlist = set()
    for item in cloud_task_allowlist:
        if not isinstance(item, str) or not item.strip():
            raise ValueError("cloud task allowlist entries must be non-empty strings")
        allowlist.add(item.strip().lower())

    required = tuple(sorted({str(x).strip().lower() for x in required_capabilities if str(x).strip()}))
    local = frozenset(str(x).strip().lower() for x in local_capabilities)
    cloud = frozenset(str(x).strip().lower() for x in cloud_capabilities)
    task_key = task.strip().lower()

    local_qualified = local_available and set(required).issubset(local)
    cloud_qualified = cloud_available and set(required).issubset(cloud)
    cloud_authorized = (
        classification == "public"
        and task_key in allowlist
        and cloud_consent
    )

    if cloud_authorized and cloud_qualified:
        return RouteDecision("cloud", "public_data_and_explicit_task_consent", True, required, classification)
    if local_qualified:
        reason = (
            "privacy_policy_requires_local"
            if classification != "public"
            else "cloud_not_authorized_or_not_capable"
        )
        return RouteDecision("local", reason, True, required, classification)
    if not local_available and cloud_authorized and cloud_qualified:
        return RouteDecision("cloud", "authorized_public_task_local_unavailable", True, required, classification)
    return RouteDecision(
        "none",
        "no_authorized_capable_provider; implicit_cloud_fallback_disabled",
        False,
        required,
        classification,
    )

"""Deterministic, privacy-aware routing decisions for model providers.

The policy chooses a provider only from caller-supplied, verified capabilities.
It does not inspect prompts, perform network I/O, construct providers, or execute
tools. Callers remain responsible for obtaining consent and classifying data.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

_DATA_CLASSES = frozenset({"public", "internal", "confidential", "restricted", "unspecified"})


@dataclass(frozen=True)
class RouteDecision:
    provider: str
    reason: str
    allowed: bool
    required_capabilities: tuple[str, ...]
    data_classification: str


def _normalize_names(values: Iterable[str], label: str) -> frozenset[str]:
    if isinstance(values, (str, bytes)):
        raise TypeError(f"{label} must be an iterable of names, not a string")
    try:
        items = tuple(values)
    except TypeError as exc:
        raise TypeError(f"{label} must be iterable") from exc
    normalized = set()
    for item in items:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{label} entries must be non-empty strings")
        normalized.add(item.strip().lower())
    return frozenset(normalized)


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
    if not isinstance(data_classification, str):
        raise TypeError("data_classification must be a string")
    classification = data_classification.strip().lower()
    if classification not in _DATA_CLASSES:
        raise ValueError("unsupported data classification")
    if type(cloud_consent) is not bool:
        raise TypeError("cloud_consent must be a boolean")
    if type(local_available) is not bool or type(cloud_available) is not bool:
        raise TypeError("provider availability values must be booleans")

    allowlist = _normalize_names(cloud_task_allowlist, "cloud_task_allowlist")
    required = _normalize_names(required_capabilities, "required_capabilities")
    local = _normalize_names(local_capabilities, "local_capabilities")
    cloud = _normalize_names(cloud_capabilities, "cloud_capabilities")
    required_tuple = tuple(sorted(required))
    task_key = task.strip().lower()

    local_qualified = local_available and required.issubset(local)
    cloud_qualified = cloud_available and required.issubset(cloud)
    cloud_authorized = (
        classification == "public"
        and task_key in allowlist
        and cloud_consent
    )

    if cloud_authorized and cloud_qualified:
        return RouteDecision("cloud", "public_data_and_explicit_task_consent", True, required_tuple, classification)
    if local_qualified:
        reason = (
            "privacy_policy_requires_local"
            if classification != "public"
            else "cloud_not_authorized_or_not_capable"
        )
        return RouteDecision("local", reason, True, required_tuple, classification)
    if not local_available and cloud_authorized and cloud_qualified:
        return RouteDecision("cloud", "authorized_public_task_local_unavailable", True, required_tuple, classification)
    return RouteDecision(
        "none",
        "no_authorized_capable_provider; implicit_cloud_fallback_disabled",
        False,
        required_tuple,
        classification,
    )

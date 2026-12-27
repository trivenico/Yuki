"""Deterministic, bounded and privacy-aware provider routing decisions.

This pure policy layer never inspects prompts, constructs providers, performs
network I/O, authorizes cloud export, or executes tools. Trusted host code must
supply classification, consent, verified capabilities and authorization.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Iterator

_DATA_CLASSES = frozenset({
    "public", "internal", "confidential", "restricted", "unspecified",
})
_MAX_NAMES = 64
_MAX_NAME_LENGTH = 128
_MAX_TASK_LENGTH = 128


@dataclass(frozen=True)
class RouteDecision:
    provider: str
    reason: str
    allowed: bool
    required_capabilities: tuple[str, ...]
    data_classification: str


def _normalize_names(values: Iterable[str], label: str) -> frozenset[str]:
    """Normalize a bounded iterable without materializing unbounded generators."""
    if isinstance(values, (str, bytes)):
        raise TypeError(f"{label} must be an iterable of names, not a string")
    try:
        iterator: Iterator[str] = iter(values)
    except TypeError as exc:
        raise TypeError(f"{label} must be iterable") from exc

    normalized: set[str] = set()
    for index, item in enumerate(iterator):
        if index >= _MAX_NAMES:
            raise ValueError(f"{label} exceeds the {_MAX_NAMES}-item limit")
        if not isinstance(item, str) or not item.strip():
            raise ValueError(f"{label} entries must be non-empty strings")
        value = item.strip().lower()
        if len(value) > _MAX_NAME_LENGTH:
            raise ValueError(f"{label} entries exceed {_MAX_NAME_LENGTH} characters")
        normalized.add(value)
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
    """Choose a capable provider while keeping private data local.

    Cloud is eligible only for public data, an explicitly allowlisted task,
    explicit per-task consent, a ready cloud provider and complete capability
    coverage. A local provider is preferred whenever cloud is not eligible.
    There is never an implicit cloud fallback.
    """
    if not isinstance(task, str) or not task.strip() or len(task) > _MAX_TASK_LENGTH:
        raise ValueError("task must be non-empty text of at most 128 characters")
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
        return RouteDecision(
            "cloud", "public_data_and_explicit_task_consent", True,
            required_tuple, classification,
        )
    if local_qualified:
        reason = (
            "privacy_policy_requires_local"
            if classification != "public"
            else "cloud_not_authorized_or_not_capable"
        )
        return RouteDecision("local", reason, True, required_tuple, classification)
    return RouteDecision(
        "none",
        "no_authorized_capable_provider; implicit_cloud_fallback_disabled",
        False,
        required_tuple,
        classification,
    )

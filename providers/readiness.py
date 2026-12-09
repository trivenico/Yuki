"""Safe, explicit provider capability and readiness diagnostics.

Capability inspection is metadata-only. Availability probes are opt-in because
some providers perform network or subprocess checks. A successful probe is
scoped by the provider's own availability_scope and is not an inference test.
"""
from __future__ import annotations

from typing import Any


def describe_provider(provider: Any) -> dict[str, Any]:
    """Describe provider capabilities without network calls or secret exposure."""
    if provider is None:
        raise TypeError("provider is required")
    name = type(provider).__name__
    scope = getattr(provider, "availability_scope", "provider_defined")
    if not isinstance(scope, str) or not scope.strip() or len(scope) > 80:
        scope = "provider_defined"
    capabilities = {
        "text_generation": callable(getattr(provider, "generate", None)),
        "chat": callable(getattr(provider, "generate_chat", None)),
        "tool_proposals": callable(getattr(provider, "generate_chat", None)),
        "native_streaming": callable(getattr(provider, "generate_chat_stream", None)),
        "embeddings": callable(getattr(provider, "generate_embeddings", None)),
        "lifecycle_close": callable(getattr(provider, "close", None)),
    }
    return {
        "provider": name,
        "availability_scope": scope,
        "availability": "not_checked",
        "capabilities": capabilities,
    }


def probe_provider_availability(provider: Any) -> dict[str, Any]:
    """Run the provider's bounded availability check and return sanitized status.

    This is deliberately not called by describe_provider: Ollama may make a
    network request and Gemini may inspect the local executable. Provider
    availability does not prove successful inference, authentication, streaming,
    tool-call correctness, or embedding quality.
    """
    report = describe_provider(provider)
    check = getattr(provider, "is_available", None)
    if not callable(check):
        report["availability"] = "unsupported"
        return report
    try:
        available = check()
    except Exception:
        report["availability"] = "probe_error"
        return report
    report["availability"] = "available" if available is True else "unavailable"
    return report


def probe_and_record_provider_health(
    provider: Any, *, provider_id: str, health_store: Any
) -> dict[str, Any]:
    """Explicitly probe a provider and persist only its boolean availability.

    The caller chooses when to probe; this function never runs in a request
    constructor or background thread. Probe exceptions are represented as
    unavailable and never persisted as raw diagnostics. Persistence failures
    propagate so callers cannot mistake an unrecorded probe for durable health.
    """
    record_probe = getattr(health_store, "record_probe", None)
    if not callable(record_probe):
        raise TypeError("health_store must provide record_probe().")
    report = probe_provider_availability(provider)
    available = report["availability"] == "available"
    record_probe(provider_id=provider_id, available=available)
    return report

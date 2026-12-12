"""Local CLI composition for durable, owner-scoped assistant conversations.

The CLI deliberately starts with an empty guarded tool registry. Persistent chat
uses the shared conversation application runtime used by the API, but does not
grant the terminal an implicit ability to execute tools.
"""
from __future__ import annotations

import os
from typing import Any, Callable

from core.agent_execution_loop import AgentExecutionLoop
from core.conversation_application_runtime import (
    ConversationApplicationRuntime,
    build_conversation_application_runtime,
)
from core.guarded_tool_runtime import GuardedToolRuntime
from core.local_owner_identity import load_or_create_local_owner_id
from companion.owner_memory_factory import OwnerMemoryFactory
from core.structured_tool_protocol import StructuredToolProtocol
from providers.agent_adapter import ProviderAgentAdapter
from core.token_usage import TokenUsageTracker
from providers.factory import create_provider
from providers.semantic_verifier import IndependentSemanticVerifier


class _DenyAllLocalTools:
    """No CLI tool can run until an explicit, separately reviewed registry exists."""

    def authorize_tool(self, name: str) -> bool:
        return False


# Preserve the established import name while sharing the actual runtime type.
LocalConversationRuntime = ConversationApplicationRuntime


def build_local_conversation_runtime(
    config: dict[str, Any],
    *,
    provider_factory: Callable[..., Any] = create_provider,
    store_factory: Callable[[dict[str, Any]], Any] | None = None,
    owner_id_factory: Callable[[], str] | None = None,
    memory_for_owner: Callable[[str], Any] | None = None,
    token_usage_tracker: TokenUsageTracker | None = None,
    semantic_verifier: Callable[..., Any] | None = None,
) -> LocalConversationRuntime:
    """Build the installed CLI's persistent chat service with fail-closed tools."""
    if not isinstance(config, dict):
        raise TypeError("config must be a dictionary.")
    if memory_for_owner is not None and not callable(memory_for_owner):
        raise TypeError("memory_for_owner must be callable.")
    if token_usage_tracker is not None and not isinstance(token_usage_tracker, TokenUsageTracker):
        raise TypeError("token_usage_tracker must be a TokenUsageTracker.")
    if semantic_verifier is not None and not callable(semantic_verifier):
        raise TypeError("semantic_verifier must be callable.")
    required_raw = os.environ.get("YUKI_REQUIRE_SEMANTIC_VERIFIER", "false").strip().lower()
    if required_raw not in {"true", "false"}:
        raise RuntimeError("YUKI_REQUIRE_SEMANTIC_VERIFIER must be exactly 'true' or 'false'.")
    require_semantic_verifier = required_raw == "true"
    if require_semantic_verifier and not isinstance(semantic_verifier, IndependentSemanticVerifier):
        raise RuntimeError(
            "YUKI_REQUIRE_SEMANTIC_VERIFIER=true but no independent semantic verifier "
            "was supplied; refusing to compose the local Brain runtime."
        )
    # Validate all caller-controlled runtime settings before constructing a
    # provider or touching persistent identity/storage resources.
    max_turns = config.get("max_agent_steps", 8)
    if type(max_turns) is not int or not 1 <= max_turns <= 100:
        raise ValueError("max_agent_steps must be an integer from 1 to 100.")
    owner_id = (
        owner_id_factory() if owner_id_factory is not None
        else load_or_create_local_owner_id(config.get("workspace"))
    )
    if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128:
        raise ValueError("local owner identity is invalid.")

    try:
        provider = provider_factory(config)
    except Exception:
        close = getattr(semantic_verifier, "close", None)
        if callable(close):
            try:
                close()
            except Exception:
                pass
        raise
    try:
        if require_semantic_verifier:
            verifier_provider = semantic_verifier.provider
            if (
                verifier_provider is provider
                or semantic_verifier.identity != IndependentSemanticVerifier.provider_identity(verifier_provider)
                or semantic_verifier.identity == IndependentSemanticVerifier.provider_identity(provider)
            ):
                raise RuntimeError(
                    "YUKI_REQUIRE_SEMANTIC_VERIFIER=true but verifier identity is not independent; "
                    "refusing to compose the local Brain runtime."
                )
        if memory_for_owner is None and config.get("memory_enabled", False):
            memory_for_owner = OwnerMemoryFactory(
                config,
                embedding_provider=provider,
            )
        model = ProviderAgentAdapter(provider, usage_tracker=token_usage_tracker)
        tool_runtime = GuardedToolRuntime({}, _DenyAllLocalTools())
        protocol = StructuredToolProtocol(tool_runtime)
        agent_loop = AgentExecutionLoop(
            model,
            protocol,
            stream_model=(
                model.stream_model
                if callable(getattr(provider, "generate_chat_stream", None)) else None
            ),
            max_model_turns=max_turns,
        )
        return build_conversation_application_runtime(
            config, agent_loop=agent_loop, owner_id=owner_id,
            **({"store_factory": store_factory} if store_factory is not None else {}),
            memory_for_owner=memory_for_owner,
            semantic_verifier=semantic_verifier,
            provider_resource=provider,
        )
    except Exception as composition_error:
        # This factory owns the answer provider from the moment it is acquired.
        # The shared runtime builder owns its own store/memory/verifier rollback;
        # this outer boundary additionally releases the provider on every failure.
        cleanup_failures = list(getattr(composition_error, "yuki_cleanup_failures", ()))
        seen = set()
        for resource in (semantic_verifier, provider):
            if resource is None or id(resource) in seen:
                continue
            seen.add(id(resource))
            close = getattr(resource, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    cleanup_failures.append(resource)
        if cleanup_failures:
            composition_error.yuki_cleanup_failures = tuple(cleanup_failures)
        raise

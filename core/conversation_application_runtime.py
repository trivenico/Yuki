"""Shared composition and lifecycle for Yuki conversation surfaces.

The API and installed CLI use this runtime so persistence, conversation-service
construction, owner scoping and shutdown semantics do not diverge.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Callable

from core.agent_execution_loop import AgentExecutionLoop
from core.conversation_service import ConversationService
from core.conversation_store_factory import create_conversation_store
from core.approval_recovery import ApprovalRecoveryScanner, ApprovalRecoveryCandidate
from providers.semantic_verifier import IndependentSemanticVerifier


@dataclass
class ConversationApplicationRuntime:
    """Own one conversation service, its store, and its optional local owner scope."""

    conversations: ConversationService
    store: Any
    owner_id: str | None = None
    memory_provider: Any = None
    semantic_verifier: Any = None
    provider_resource: Any = None
    owns_provider_resource: bool = True
    owner_loop_lifecycle: Any = None
    owns_memory_provider: bool = True
    owns_semantic_verifier: bool = True
    owns_owner_loop_lifecycle: bool = True
    approval_recovery_scanner: ApprovalRecoveryScanner | None = None
    mcp_recovery_scanner: ApprovalRecoveryScanner | None = None
    recovery_candidates: tuple[ApprovalRecoveryCandidate, ...] = ()
    mcp_recovery_candidates: tuple[ApprovalRecoveryCandidate, ...] = ()
    _closed: bool = False
    _conversations_closed: bool = False
    _memory_closed: bool = False
    _semantic_verifier_closed: bool = False
    _provider_resource_closed: bool = False
    _owner_loop_closed: bool = False
    _store_closed: bool = False

    @property
    def closed(self) -> bool:
        """Expose lifecycle state without allowing callers to mutate it."""
        return self._closed

    def refresh_approval_recovery(self) -> tuple[ApprovalRecoveryCandidate, ...]:
        """Refresh restart-time recovery candidates without replaying work."""
        if self._closed:
            raise RuntimeError("conversation application runtime is closed")
        if self.approval_recovery_scanner is None:
            self.recovery_candidates = ()
        else:
            self.recovery_candidates = self.approval_recovery_scanner.scan()
        if self.mcp_recovery_scanner is None:
            self.mcp_recovery_candidates = ()
        else:
            self.mcp_recovery_candidates = self.mcp_recovery_scanner.scan()
        return self.recovery_candidates

    def close(self) -> None:
        """Close each owned resource once, retrying only resources that failed."""
        if self._closed:
            return
        errors: list[Exception] = []
        provider_dependencies_closed = True
        # A partial shutdown must not re-close resources that already succeeded.
        resources = (
            ("conversations", self.conversations, "_conversations_closed"),
            ("memory_provider", self.memory_provider if self.owns_memory_provider else None, "_memory_closed"),
            ("semantic_verifier", self.semantic_verifier if self.owns_semantic_verifier else None, "_semantic_verifier_closed"),
            ("owner_loop_lifecycle", self.owner_loop_lifecycle if self.owns_owner_loop_lifecycle else None, "_owner_loop_closed"),
            ("provider_resource", self.provider_resource if self.owns_provider_resource else None, "_provider_resource_closed"),
            ("store", self.store, "_store_closed"),
        )
        for _name, resource, flag in resources:
            if _name == "provider_resource" and not provider_dependencies_closed:
                continue
            if getattr(self, flag):
                continue
            close = getattr(resource, "close", None)
            if not callable(close):
                setattr(self, flag, True)
                continue
            try:
                close()
            except Exception as exc:
                errors.append(exc)
                if _name in {"memory_provider", "semantic_verifier", "owner_loop_lifecycle"}:
                    provider_dependencies_closed = False
                if _name == "conversations":
                    # The conversation service is the admission barrier for all
                    # downstream resources. If it cannot close (for example,
                    # because a reply is still active), keep its dependencies
                    # alive and retry the whole dependent shutdown later.
                    break
            else:
                setattr(self, flag, True)
        if errors:
            raise RuntimeError("Conversation application shutdown was incomplete.") from errors[0]
        self._closed = True


def build_conversation_application_runtime(
    config: dict[str, Any],
    *,
    agent_loop: AgentExecutionLoop,
    owner_id: str | None = None,
    store_factory: Callable[[dict[str, Any]], Any] = create_conversation_store,
    agent_loop_for_owner: Callable[[str], AgentExecutionLoop] | None = None,
    memory_for_owner: Callable[[str], Any] | None = None,
    task_result_context_for_owner: Callable[[str], Any] | None = None,
    owner_loop_lifecycle: Any = None,
    owns_memory_provider: bool = True,
    owns_semantic_verifier: bool = True,
    provider_resource: Any = None,
    owns_provider_resource: bool = True,
    owns_owner_loop_lifecycle: bool = True,
    approval_recovery_scanner: ApprovalRecoveryScanner | None = None,
    mcp_recovery_scanner: ApprovalRecoveryScanner | None = None,
    tool_execution_ledger: Any = None,
    semantic_verifier: Callable[..., Any] | None = None,
) -> ConversationApplicationRuntime:
    """Compose the common durable conversation core for API, CLI and companion.

    Authentication remains a surface responsibility: API owners are resolved
    from authenticated sessions, while a local CLI may supply its local owner
    scope. This function never authenticates a network caller or grants tools.
    """
    if not isinstance(config, dict):
        raise TypeError("config must be a dictionary.")
    for name, value in (
        ("owns_memory_provider", owns_memory_provider),
        ("owns_semantic_verifier", owns_semantic_verifier),
        ("owns_provider_resource", owns_provider_resource),
        ("owns_owner_loop_lifecycle", owns_owner_loop_lifecycle),
    ):
        if type(value) is not bool:
            raise TypeError(f"{name} must be a boolean.")
    if not isinstance(agent_loop, AgentExecutionLoop):
        raise TypeError("agent_loop must be an AgentExecutionLoop.")
    if not callable(store_factory):
        raise TypeError("store_factory must be callable.")
    if memory_for_owner is not None and not callable(memory_for_owner):
        raise TypeError("memory_for_owner must be callable.")
    if semantic_verifier is not None and not callable(semantic_verifier):
        raise TypeError("semantic_verifier must be callable.")
    required_raw = os.environ.get("YUKI_REQUIRE_SEMANTIC_VERIFIER", "false").strip().lower()
    if required_raw not in {"true", "false"}:
        raise RuntimeError("YUKI_REQUIRE_SEMANTIC_VERIFIER must be exactly 'true' or 'false'.")
    if required_raw == "true":
        answer_provider = getattr(agent_loop.model, "provider", None)
        if not isinstance(semantic_verifier, IndependentSemanticVerifier):
            raise RuntimeError(
                "YUKI_REQUIRE_SEMANTIC_VERIFIER=true but no independent semantic verifier "
                "was supplied; refusing to compose the conversation runtime."
            )
        verifier_provider = semantic_verifier.provider
        if (
            answer_provider is None
            or verifier_provider is answer_provider
            or semantic_verifier.identity != IndependentSemanticVerifier.provider_identity(verifier_provider)
            or semantic_verifier.identity == IndependentSemanticVerifier.provider_identity(answer_provider)
        ):
            if owns_semantic_verifier:
                close = getattr(semantic_verifier, "close", None)
                if callable(close):
                    close()
            raise RuntimeError(
                "YUKI_REQUIRE_SEMANTIC_VERIFIER=true but verifier identity is not independent; "
                "refusing to compose the conversation runtime."
            )
    if task_result_context_for_owner is not None and not callable(task_result_context_for_owner):
        raise TypeError("task_result_context_for_owner must be callable.")
    if approval_recovery_scanner is not None and not isinstance(approval_recovery_scanner, ApprovalRecoveryScanner):
        raise TypeError("approval_recovery_scanner must be an ApprovalRecoveryScanner.")
    if mcp_recovery_scanner is not None and not isinstance(mcp_recovery_scanner, ApprovalRecoveryScanner):
        raise TypeError("mcp_recovery_scanner must be an ApprovalRecoveryScanner.")
    if mcp_recovery_scanner is not None and (
        tool_execution_ledger is None
        or mcp_recovery_scanner.execution_ledger is not tool_execution_ledger
    ):
        raise ValueError("MCP recovery scanner must share the configured execution ledger.")
    if owner_loop_lifecycle is not None and not callable(getattr(owner_loop_lifecycle, "close", None)):
        raise TypeError("owner_loop_lifecycle must provide close().")
    if owner_id is not None and (
        not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128
    ):
        raise ValueError("owner_id must be non-empty text of at most 128 characters.")
    store = None
    try:
        # Store construction is part of composition, not a precondition outside
        # its cleanup boundary: factories may fail after other owned resources
        # (memory/verifier/owner loop) have already been supplied.
        store = store_factory(config)
        conversations = ConversationService(
            store, agent_loop, agent_loop_for_owner=agent_loop_for_owner,
            memory_for_owner=memory_for_owner,
            task_result_context_for_owner=task_result_context_for_owner,
            tool_execution_ledger=tool_execution_ledger,
            semantic_verifier=semantic_verifier,
        )
        return ConversationApplicationRuntime(
            conversations=conversations, store=store, owner_id=owner_id,
            memory_provider=memory_for_owner, semantic_verifier=semantic_verifier,
            provider_resource=provider_resource,
            owns_provider_resource=owns_provider_resource,
            owner_loop_lifecycle=owner_loop_lifecycle,
            owns_memory_provider=owns_memory_provider,
            owns_semantic_verifier=owns_semantic_verifier,
            owns_owner_loop_lifecycle=owns_owner_loop_lifecycle,
            approval_recovery_scanner=approval_recovery_scanner,
            mcp_recovery_scanner=mcp_recovery_scanner,
        )
    except Exception as composition_error:
        # Composition owns every closeable dependency passed into the runtime,
        # even when a store factory fails before returning a store. Close the
        # store first, retain failed handles, and preserve the original error.
        closed_ids = set()
        cleanup_failures = list(getattr(composition_error, "yuki_cleanup_failures", ()))
        rollback_resources = [store]
        if owns_owner_loop_lifecycle:
            rollback_resources.append(owner_loop_lifecycle)
        if owns_semantic_verifier:
            rollback_resources.append(semantic_verifier)
        if owns_memory_provider:
            rollback_resources.append(memory_for_owner)
        if owns_provider_resource:
            rollback_resources.append(provider_resource)
        for resource in rollback_resources:
            if resource is None or id(resource) in closed_ids:
                continue
            closed_ids.add(id(resource))
            close = getattr(resource, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    cleanup_failures.append(resource)
        if cleanup_failures:
            composition_error.yuki_cleanup_failures = tuple(cleanup_failures)
        raise

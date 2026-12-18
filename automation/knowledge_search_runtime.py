"""Unified owner-scoped Knowledge Core runtime and schema composition.

The API's schema callback and ConversationService's owner-loop factory are
created together. Each owner loop derives its advertised tool names from the
same host capability decision used to construct its guarded policy, and
validates handler/schema parity before it can execute.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Mapping

from core.agent_execution_loop import AgentExecutionLoop
from knowledge.sqlite_generation_repository import KnowledgeGenerationRepository
from automation.knowledge_search_tool_adapter import (
    build_knowledge_search_protocol,
    build_user_tool_schema_resolver,
)


@dataclass(frozen=True)
class KnowledgeSearchRuntimeFactories:
    """Factories intended for build_conversation_runtime(...)."""

    agent_loop_for_owner: Callable[[str], AgentExecutionLoop]
    tools_for_user: Callable[[Any], list[dict[str, Any]]]


class _CapabilityBoundPolicy:
    """Retain the host policy while independently gating Knowledge Search."""

    def __init__(self, policy: Any, *, knowledge_search_allowed: bool) -> None:
        if not callable(getattr(policy, "authorize_tool", None)):
            raise TypeError("owner policy must provide authorize_tool(name)")
        self._policy = policy
        self._knowledge_search_allowed = knowledge_search_allowed

    def authorize_tool(self, name: str) -> bool:
        if name == "knowledge.search" and not self._knowledge_search_allowed:
            return False
        result = self._policy.authorize_tool(name)
        return result is True


def build_owner_knowledge_search_runtime(
    *,
    auth_service: Any,
    repository: KnowledgeGenerationRepository,
    base_schemas_for_user: Callable[[Any], list[dict[str, Any]]],
    can_use_knowledge_search: Callable[[Any], bool],
    principal_for_owner: Callable[[str], Any],
    handlers_for_owner: Callable[[str], Mapping[str, Callable[[str], str]]],
    policy_for_owner: Callable[[str], Any],
    model_for_owner: Callable[[str], Callable[..., Mapping[str, Any]]],
    workspace_resolver: Callable[[Any], str],
    context_required_tools_for_owner: Callable[[str], set[str] | frozenset[str]],
    legacy_tools_for_owner: Callable[[str], set[str] | frozenset[str]],
    audit_for_owner: Callable[[str], Callable[[str, str], None] | None] | None = None,
) -> KnowledgeSearchRuntimeFactories:
    """Build paired API factories with owner-bound schema/handler parity.

    The principal resolver is trusted host code; model arguments never select
    an owner or workspace. Search remains context-required even when the
    capability is denied, and the guarded policy blocks denied invocations.
    """
    callbacks = (
        base_schemas_for_user, can_use_knowledge_search, principal_for_owner,
        handlers_for_owner, policy_for_owner, model_for_owner,
        workspace_resolver, context_required_tools_for_owner,
        legacy_tools_for_owner,
    )
    if any(not callable(callback) for callback in callbacks):
        raise TypeError("all owner runtime resolvers must be callable")
    if audit_for_owner is not None and not callable(audit_for_owner):
        raise TypeError("audit_for_owner must be callable when provided")
    if not isinstance(repository, KnowledgeGenerationRepository):
        raise TypeError("repository must be a KnowledgeGenerationRepository")
    if not callable(getattr(auth_service, "resolve_session", None)):
        raise TypeError("auth_service must provide resolve_session(token)")

    tools_for_user = build_user_tool_schema_resolver(
        base_schemas_for_user, can_use_knowledge_search
    )

    def agent_loop_for_owner(owner_id: str) -> AgentExecutionLoop:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 200:
            raise ValueError("owner_id is invalid")
        principal = principal_for_owner(owner_id)
        if principal is None or getattr(principal, "user_id", None) != owner_id:
            raise PermissionError("owner principal could not be resolved")

        schemas = tools_for_user(principal)
        schema_names = {
            schema["function"]["name"] for schema in schemas
        }
        handlers = handlers_for_owner(owner_id)
        if not isinstance(handlers, Mapping):
            raise TypeError("owner handlers must be a mapping")
        handler_names = set(handlers)
        allowed = "knowledge.search" in schema_names
        expected_names = handler_names | ({"knowledge.search"} if allowed else set())
        if schema_names != expected_names:
            raise ValueError("owner tool schema and handler registrations do not match")
        if "knowledge.search" in handler_names:
            raise ValueError("knowledge.search handler is owned by this composition")

        policy = _CapabilityBoundPolicy(
            policy_for_owner(owner_id), knowledge_search_allowed=allowed
        )
        audit = audit_for_owner(owner_id) if audit_for_owner is not None else None
        protocol, _schema = build_knowledge_search_protocol(
            dict(handlers),
            policy,
            auth_service,
            repository,
            workspace_resolver=workspace_resolver,
            context_required_tools=context_required_tools_for_owner(owner_id),
            legacy_tools=legacy_tools_for_owner(owner_id),
            audit=audit,
        )
        model = model_for_owner(owner_id)
        if not callable(model):
            raise TypeError("owner model resolver must return a callable")
        return AgentExecutionLoop(model, protocol)

    return KnowledgeSearchRuntimeFactories(
        agent_loop_for_owner=agent_loop_for_owner,
        tools_for_user=tools_for_user,
    )

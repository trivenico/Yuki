"""Context-bound Knowledge Core search tool.

Workspace scope is resolved from the authenticated principal by trusted host
code. Model arguments contain only the search query and result limit.
"""
from __future__ import annotations

import copy
import json
import math
from dataclasses import dataclass
from typing import Any, Callable

from core.tool_execution_context import ToolExecutionContext
from knowledge.sqlite_generation_repository import KnowledgeGenerationRepository

_MAX_ARGUMENT_CHARS = 4_096
_MAX_RESULT_BYTES = 24_000


class KnowledgeSearchTool:
    """Protected search handler for GuardedToolRuntime context-required tools."""

    def __init__(
        self,
        auth_service: Any,
        repository: KnowledgeGenerationRepository,
        *,
        workspace_resolver: Callable[[Any], str],
    ) -> None:
        if not callable(getattr(auth_service, "resolve_session", None)):
            raise TypeError("auth_service must provide resolve_session(token)")
        if not isinstance(repository, KnowledgeGenerationRepository):
            raise TypeError("repository must be a KnowledgeGenerationRepository")
        if not callable(workspace_resolver):
            raise TypeError("workspace_resolver must be callable")
        self._auth = auth_service
        self._repository = repository
        self._workspace_resolver = workspace_resolver

    def __call__(self, argument: str) -> str:
        raise PermissionError("knowledge.search requires authenticated execution context")

    def invoke_with_context(self, argument: str, context: ToolExecutionContext) -> str:
        if not isinstance(context, ToolExecutionContext):
            return "Knowledge search denied."
        if (not isinstance(argument, str) or not argument.strip()
                or len(argument) > _MAX_ARGUMENT_CHARS or "\x00" in argument):
            return "Knowledge search denied."
        def reject_duplicate_keys(pairs):
            parsed = {}
            for key, value in pairs:
                if key in parsed:
                    raise ValueError("duplicate JSON object key")
                parsed[key] = value
            return parsed

        def reject_nonstandard_constant(value):
            raise ValueError("non-standard JSON constant")

        def reject_non_finite_float(value):
            parsed = float(value)
            if not math.isfinite(parsed):
                raise ValueError("non-finite JSON number")
            return parsed

        try:
            payload = json.loads(
                argument,
                object_pairs_hook=reject_duplicate_keys,
                parse_constant=reject_nonstandard_constant,
                parse_float=reject_non_finite_float,
            )
        except (json.JSONDecodeError, TypeError, ValueError, RecursionError):
            return "Knowledge search denied."
        if not isinstance(payload, dict) or set(payload) - {"query", "limit"}:
            return "Knowledge search denied."
        query = payload.get("query")
        limit = payload.get("limit", 10)
        if (not isinstance(query, str) or not query.strip()
                or len(query) > 2_000 or "\x00" in query
                or isinstance(limit, bool) or not isinstance(limit, int)
                or not 1 <= limit <= 20):
            return "Knowledge search denied."

        try:
            principal = self._auth.resolve_session(context.session_token)
            if principal is None or getattr(principal, "user_id", None) != context.actor_id:
                return "Knowledge search denied."
            # Some auth backends expose a monotonic authorization version.
            # Others (including the built-in SQLite auth service) enforce
            # revocation by re-resolving the live session and current grants.
            auth_version = getattr(principal, "authorization_version", None)
            if auth_version is not None and (type(auth_version) is not int or auth_version < 1):
                return "Knowledge search denied."
            workspace_id = self._workspace_resolver(principal)
            if (not isinstance(workspace_id, str) or not workspace_id.strip()
                    or len(workspace_id) > 200 or "\x00" in workspace_id):
                return "Knowledge search denied."
            results = self._repository.search_published(
                session_token=context.session_token,
                workspace_id=workspace_id,
                query=query,
                limit=limit,
            )
            serialized = json.dumps(
                results, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            )
            if len(serialized.encode("utf-8")) > _MAX_RESULT_BYTES:
                return "Knowledge search denied."
        except Exception:
            return "Knowledge search denied."

        try:
            current = self._auth.resolve_session(context.session_token)
            if (
                current is None
                or getattr(current, "user_id", None) != context.actor_id
                or (
                    auth_version is not None
                    and getattr(current, "authorization_version", None) != auth_version
                )
            ):
                return "Knowledge search denied."
        except Exception:
            return "Knowledge search denied."
        return serialized


KNOWLEDGE_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "knowledge.search",
        "description": "Search published, currently authorized Knowledge Core sources in the caller's trusted workspace scope.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "minLength": 1, "maxLength": 2000},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
}



@dataclass(frozen=True, init=False)
class KnowledgeSearchCapability:
    """Immutable binding of protocol registration and schema exposure."""

    protocol: Any
    _policy: Any
    _enabled_for_user: Callable[[Any], bool]

    def __init__(self, protocol, policy, *, enabled_for_user: Callable[[Any], bool]):
        registered_names = getattr(protocol, "registered_tool_names", None)
        if not isinstance(registered_names, frozenset) or "knowledge.search" not in registered_names:
            raise ValueError("protocol must register the Knowledge Search handler")
        if not callable(getattr(protocol, "dispatch", None)):
            raise TypeError("protocol must provide dispatch()")
        if not callable(getattr(policy, "authorize_tool", None)):
            raise TypeError("policy must provide authorize_tool(name)")
        if not callable(enabled_for_user):
            raise TypeError("enabled_for_user must be callable")
        object.__setattr__(self, "protocol", protocol)
        object.__setattr__(self, "_policy", policy)
        object.__setattr__(self, "_enabled_for_user", enabled_for_user)

    def tools_for_user(self, user: Any) -> list[dict[str, Any]]:
        """Return an isolated schema copy only when both host gates allow it."""
        try:
            if self._enabled_for_user(user) is not True:
                return []
            if self._policy.authorize_tool("knowledge.search") is not True:
                return []
        except Exception:
            return []
        return [copy.deepcopy(KNOWLEDGE_SEARCH_TOOL)]


def build_knowledge_search_capability(
    tools: dict[str, Any],
    policy: Any,
    auth_service: Any,
    repository: KnowledgeGenerationRepository,
    *,
    workspace_resolver: Callable[[Any], str],
    context_required_tools: set[str] | frozenset[str],
    legacy_tools: set[str] | frozenset[str],
    enabled_for_user: Callable[[Any], bool],
    audit: Callable[[str, str], None] | None = None,
) -> KnowledgeSearchCapability:
    """Build the executable protocol and matching per-user schema gate.

    Use capability.protocol in AgentExecutionLoop and pass
    capability.tools_for_user directly to YukiConversationAPI.
    """
    protocol, _schema = build_knowledge_search_protocol(
        tools,
        policy,
        auth_service,
        repository,
        workspace_resolver=workspace_resolver,
        context_required_tools=context_required_tools,
        legacy_tools=legacy_tools,
        audit=audit,
    )
    return KnowledgeSearchCapability(
        protocol, policy, enabled_for_user=enabled_for_user
    )


def build_knowledge_search_protocol(
    tools: dict[str, Any],
    policy: Any,
    auth_service: Any,
    repository: KnowledgeGenerationRepository,
    *,
    workspace_resolver: Callable[[Any], str],
    context_required_tools: set[str] | frozenset[str],
    legacy_tools: set[str] | frozenset[str],
    audit: Callable[[str, str], None] | None = None,
):
    """Compose Knowledge Search into the application's guarded tool protocol.

    The caller must explicitly classify every pre-existing tool. This helper
    never silently downgrades a protected handler to legacy execution.
    The returned schema must be added to the same request's advertised schemas
    only when the host's policy permits the capability.
    """
    from core.guarded_tool_runtime import GuardedToolRuntime
    from core.structured_tool_protocol import StructuredToolProtocol

    if not isinstance(tools, dict):
        raise TypeError("tools must be a dictionary")
    if "knowledge.search" in tools:
        raise ValueError("knowledge.search is already registered")
    if not isinstance(context_required_tools, (set, frozenset)):
        raise TypeError("context_required_tools must be a set or frozenset")
    if not isinstance(legacy_tools, (set, frozenset)):
        raise TypeError("legacy_tools must be a set or frozenset")
    handlers = dict(tools)
    handlers["knowledge.search"] = KnowledgeSearchTool(
        auth_service, repository, workspace_resolver=workspace_resolver
    )
    protected = set(context_required_tools)
    protected.add("knowledge.search")
    runtime = GuardedToolRuntime(
        handlers,
        policy,
        audit=audit,
        context_required_tools=protected,
        legacy_tools=set(legacy_tools),
    )
    return StructuredToolProtocol(runtime), KNOWLEDGE_SEARCH_TOOL

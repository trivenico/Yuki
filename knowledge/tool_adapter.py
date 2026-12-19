"""Request-scoped, read-only Knowledge Core tool adapter.

The host owns repository construction and workspace resolution. This handler
never accepts identity or workspace selectors from model arguments.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Callable

from core.authorization import AuthorizationRequest, Principal
from core.production_security import ProductionSecurityContext
from core.guarded_tool_runtime import GuardedToolRuntime
from core.tool_execution_context import ToolExecutionContext
from knowledge.citations import build_knowledge_citation_context


class KnowledgeSearchToolHandler:
    """Expose bounded published-generation search through a trusted request context.

    repository_for_workspace must return a request-safe repository whose
    connection lifecycle is owned by the host. Callers must not share a SQLite
    connection concurrently across request threads.

    Supplying production_security enables the mandatory central authorization
    path. The legacy non-production adapter remains usable by isolated tests and
    local development, but must not be used in a strict production composition.
    """

    def __init__(
        self,
        auth_service: Any,
        *,
        workspace_resolver: Callable[[Any], str | None],
        repository_for_workspace: Callable[[str], Any],
        production_security: ProductionSecurityContext | None = None,
        max_output_chars: int = 3500,
    ):
        if not callable(getattr(auth_service, "resolve_session", None)):
            raise TypeError("auth_service must provide resolve_session(token)")
        if not callable(workspace_resolver):
            raise TypeError("workspace_resolver must be callable")
        if not callable(repository_for_workspace):
            raise TypeError("repository_for_workspace must be callable")
        if production_security is not None and not isinstance(
            production_security, ProductionSecurityContext
        ):
            raise TypeError("production_security must be a ProductionSecurityContext")
        if type(max_output_chars) is not int or not 512 <= max_output_chars <= 3500:
            raise ValueError("max_output_chars must be an integer from 512 to 3500")
        self._auth = auth_service
        self._workspace_resolver = workspace_resolver
        self._repository_for_workspace = repository_for_workspace
        self._production_security = production_security
        self._max_output_chars = max_output_chars

    def __call__(self, argument: str) -> str:
        raise PermissionError("knowledge search requires authenticated execution context")

    @staticmethod
    def _live_principal(auth_service: Any, context: ToolExecutionContext):
        principal = auth_service.resolve_session(context.session_token)
        if principal is None or getattr(principal, "user_id", None) != context.actor_id:
            return None
        version = getattr(principal, "authorization_version", None)
        if type(version) is not int or version < 1:
            return None
        return principal

    @staticmethod
    def _parse_arguments(argument: str) -> tuple[str, int]:
        if not isinstance(argument, str) or not argument or len(argument) > 4000:
            raise ValueError("invalid_knowledge_search_arguments")

        def unique_object(pairs):
            value = {}
            for key, item in pairs:
                if key in value:
                    raise ValueError("duplicate_knowledge_search_argument")
                value[key] = item
            return value

        payload = json.loads(argument, object_pairs_hook=unique_object)
        if not isinstance(payload, dict) or set(payload) - {"query", "limit"}:
            raise ValueError("invalid_knowledge_search_arguments")
        query = payload.get("query")
        limit = payload.get("limit", 5)
        if (not isinstance(query, str) or not query.strip() or len(query) > 2000
                or "\x00" in query):
            raise ValueError("invalid_knowledge_search_query")
        if type(limit) is not int or not 1 <= limit <= 5:
            raise ValueError("invalid_knowledge_search_limit")
        return query, limit

    def _authorize_workspace(
        self, context: ToolExecutionContext, workspace_id: str,
    ) -> tuple[Principal, str] | None:
        security = self._production_security
        if security is None:
            return None
        principal = security.require_actor(context.actor_id)
        if principal.kind != "human" or principal.principal_id != context.actor_id:
            raise PermissionError("knowledge principal is not an authenticated human")
        policy_revision = security.policy_revision
        if not isinstance(policy_revision, str) or not policy_revision.strip():
            raise PermissionError("knowledge policy revision is unavailable")
        workspace_fingerprint = hashlib.sha256(workspace_id.encode("utf-8")).hexdigest()
        security.authorization_gateway.require(AuthorizationRequest(
            principal=principal,
            action="knowledge:search",
            resource="knowledge-workspace:sha256:" + workspace_fingerprint,
            risk="medium",
            expected_policy_revision=policy_revision,
        ))
        return principal, policy_revision

    def invoke_with_context(self, argument: str, context: ToolExecutionContext) -> str:
        if not isinstance(context, ToolExecutionContext):
            return "Protected Knowledge access denied."
        try:
            query, limit = self._parse_arguments(argument)
            principal = self._live_principal(self._auth, context)
            if principal is None:
                return "Protected Knowledge access denied."
            workspace_id = self._workspace_resolver(principal)
            if (not isinstance(workspace_id, str) or not workspace_id.strip()
                    or len(workspace_id) > 256 or "\x00" in workspace_id):
                return "Protected Knowledge access denied."
            security_authorization = self._authorize_workspace(context, workspace_id)
            repository = self._repository_for_workspace(workspace_id)
            if not callable(getattr(repository, "search_published", None)):
                return "Protected Knowledge access denied."
            results = repository.search_published(
                session_token=context.session_token,
                workspace_id=workspace_id,
                query=query,
                limit=limit,
            )
            if not isinstance(results, list) or len(results) > limit:
                return "Protected Knowledge access denied."
            current = self._live_principal(self._auth, context)
            if (current is None
                    or getattr(current, "authorization_version", None)
                    != getattr(principal, "authorization_version", None)):
                return "Protected Knowledge access denied."
            if security_authorization is not None:
                security_principal, authorized_policy_revision = security_authorization
                current_security_principal = self._production_security.require_actor(context.actor_id)
                if (
                    current_security_principal != security_principal
                    or self._production_security.policy_revision != authorized_policy_revision
                ):
                    return "Protected Knowledge access denied."

            released_results = []
            excerpt_budget = 2200
            used_excerpt_chars = 0
            for item in results:
                if not isinstance(item, dict) or not isinstance(item.get("text"), str):
                    return "Protected Knowledge access denied."
                text_value = item["text"]
                if not text_value:
                    continue
                available = excerpt_budget - used_excerpt_chars
                if available <= 0:
                    break
                released_results.append(item)
                used_excerpt_chars += min(600, available, len(text_value))
                if used_excerpt_chars >= excerpt_budget or len(released_results) >= limit:
                    break

            # An empty search is a successful, structured result. Keep the
            # response contract stable instead of treating zero citations as
            # an exhausted response budget.
            if not released_results:
                payload = {
                    "trust": "untrusted_retrieval_evidence",
                    "results": [],
                    "citation_context": build_knowledge_citation_context([], limit=limit),
                }
                encoded = json.dumps(
                    payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False,
                )
                if len(encoded) <= self._max_output_chars:
                    return encoded
                return "Knowledge results exceeded the safe response budget."

            # Citation metadata has a non-trivial size (three SHA-256 values
            # plus provenance per result). Allocate excerpt characters against
            # the final serialized budget rather than building a 2,200-char
            # payload and rejecting it after citations have been attached.
            while released_results:
                citation_context = build_knowledge_citation_context(
                    released_results, limit=limit
                )
                maximums = [
                    min(600, len(item["text"])) for item in released_results
                ]
                target_budget = min(excerpt_budget, sum(maximums))
                best_encoded = None
                low = len(released_results)
                high = target_budget
                while low <= high:
                    target = (low + high) // 2
                    remaining = target
                    lengths = []
                    for index, maximum in enumerate(maximums):
                        slots = len(maximums) - index
                        share = min(maximum, (remaining + slots - 1) // slots)
                        lengths.append(share)
                        remaining -= share
                    excerpts = [
                        {
                            "text": item["text"][:length],
                            "excerpt_truncated": length < len(item["text"]),
                            "citation_id": item.get("citation_id"),
                        }
                        for item, length in zip(released_results, lengths)
                    ]
                    payload = {
                        "trust": "untrusted_retrieval_evidence",
                        "results": excerpts,
                        "citation_context": citation_context,
                    }
                    encoded = json.dumps(
                        payload, ensure_ascii=False, separators=(",", ":"),
                        allow_nan=False,
                    )
                    if len(encoded) <= self._max_output_chars:
                        best_encoded = encoded
                        low = target + 1
                    else:
                        high = target - 1
                if best_encoded is not None:
                    return best_encoded
                # If citation metadata alone cannot fit, omit the last result
                # and recompute both the citations and excerpt allocation.
                released_results.pop()
            return "Knowledge results exceeded the safe response budget."
        except Exception:
            return "Protected Knowledge access denied."


def build_production_knowledge_tool_runtime(
    *,
    actor_id: str,
    auth_service: Any,
    production_security: ProductionSecurityContext,
    workspace_resolver: Callable[[Any], str | None],
    repository_for_workspace: Callable[[str], Any],
    audit: Callable[[str, str], None] | None = None,
    max_argument_chars: int = 4000,
    max_result_chars: int = 3500,
) -> GuardedToolRuntime:
    """Build one owner-bound strict runtime for the protected Knowledge tool.

    Call once per authenticated human owner from the host's trusted
    ``agent_loop_for_owner`` composition. Never share this runtime between
    owners: GuardedToolRuntime binds a concrete principal and policy revision.
    The tool itself re-resolves the live session and checks the central gateway
    immediately around repository access.
    """
    if not isinstance(production_security, ProductionSecurityContext):
        raise TypeError("production_security must be a ProductionSecurityContext")
    principal = production_security.require_actor(actor_id)
    if principal.kind != "human":
        raise PermissionError("protected Knowledge runtime requires a human owner")
    if principal.principal_id != actor_id:
        raise PermissionError("protected Knowledge owner identity mismatch")
    handler = KnowledgeSearchToolHandler(
        auth_service,
        workspace_resolver=workspace_resolver,
        repository_for_workspace=repository_for_workspace,
        production_security=production_security,
        max_output_chars=max_result_chars,
    )
    return GuardedToolRuntime(
        {"knowledge_search": handler},
        production_security.authorization_gateway,
        audit=audit,
        max_argument_chars=max_argument_chars,
        max_result_chars=max_result_chars,
        context_required_tools=frozenset({"knowledge_search"}),
        legacy_tools=frozenset(),
        principal=principal,
        policy_revision=production_security.policy_revision,
    )

from types import SimpleNamespace

import pytest

from automation.knowledge_search_runtime import build_owner_knowledge_search_runtime
from core.agent_execution_loop import AgentExecutionError, AgentExecutionLoop
from knowledge.sqlite_generation_repository import KnowledgeGenerationRepository


class Auth:
    def resolve_session(self, token):
        return None


class Policy:
    def authorize_tool(self, name):
        return True


def build(*, permitted=True, handlers=None, schemas=None, principal=None):
    repository = object.__new__(KnowledgeGenerationRepository)
    base_handlers = {"public.echo": lambda argument: argument}
    if handlers is not None:
        base_handlers = handlers
    base_schemas = [{
        "type": "function",
        "function": {"name": "public.echo", "parameters": {"type": "object"}},
    }] if schemas is None else schemas

    return build_owner_knowledge_search_runtime(
        auth_service=Auth(),
        repository=repository,
        base_schemas_for_user=lambda user: base_schemas,
        can_use_knowledge_search=lambda user: permitted,
        principal_for_owner=lambda owner_id: (
            principal if principal is not None else SimpleNamespace(user_id=owner_id)
        ),
        handlers_for_owner=lambda owner_id: base_handlers,
        policy_for_owner=lambda owner_id: Policy(),
        model_for_owner=lambda owner_id: (lambda **kwargs: {
            "text": "ready", "tool_calls": {"tool_calls": []},
        }),
        workspace_resolver=lambda user: "trusted-workspace",
        context_required_tools_for_owner=lambda owner_id: set(),
        legacy_tools_for_owner=lambda owner_id: set(base_handlers),
    )


def names(schemas):
    return {item["function"]["name"] for item in schemas}


def test_owner_factories_pair_knowledge_schema_and_registered_handler():
    factories = build()
    user = SimpleNamespace(user_id="owner-1")
    assert names(factories.tools_for_user(user)) == {
        "public.echo", "knowledge.search",
    }
    loop = factories.agent_loop_for_owner("owner-1")
    assert isinstance(loop, AgentExecutionLoop)
    assert loop.tool_protocol is not None


def test_denied_capability_hides_schema_and_blocks_model_invented_search_call():
    from core.tool_execution_context import ToolExecutionContext

    factories = build(permitted=False)
    user = SimpleNamespace(user_id="owner-1")
    assert names(factories.tools_for_user(user)) == {"public.echo"}
    loop = factories.agent_loop_for_owner("owner-1")
    assert isinstance(loop, AgentExecutionLoop)
    result = loop.tool_protocol._runtime.invoke(
        "knowledge.search",
        '{"query":"private roadmap"}',
        execution_context=ToolExecutionContext(
            actor_id="owner-1", session_token="session", request_id="request-1"
        ),
    )
    assert "blocked" in result.lower()
    loop.model = lambda **kwargs: {
        "text": "",
        "tool_calls": {"tool_calls": [{
            "id": "invented-1",
            "name": "knowledge.search",
            "arguments": {"query": "private roadmap"},
        }]},
    }
    with pytest.raises(AgentExecutionError, match="not exposed"):
        loop.run("search my private notes", tools=factories.tools_for_user(user))


def test_owner_loop_rejects_schema_handler_name_mismatch():
    factories = build(
        handlers={"different.handler": lambda argument: argument},
    )
    with pytest.raises(ValueError, match="schema and handler"):
        factories.agent_loop_for_owner("owner-1")


def test_owner_loop_rejects_principal_for_another_owner():
    factories = build(principal=SimpleNamespace(user_id="other-owner"))
    with pytest.raises(PermissionError, match="principal"):
        factories.agent_loop_for_owner("owner-1")


def test_capability_resolver_must_return_literal_boolean():
    repository = object.__new__(KnowledgeGenerationRepository)
    factories = build()
    # Rebuild with an ambiguous decision; the schema resolver must fail closed.
    from automation.knowledge_search_runtime import build_owner_knowledge_search_runtime
    ambiguous = build_owner_knowledge_search_runtime(
        auth_service=Auth(),
        repository=repository,
        base_schemas_for_user=lambda user: [],
        can_use_knowledge_search=lambda user: 1,
        principal_for_owner=lambda owner_id: SimpleNamespace(user_id=owner_id),
        handlers_for_owner=lambda owner_id: {},
        policy_for_owner=lambda owner_id: Policy(),
        model_for_owner=lambda owner_id: (lambda **kwargs: {
            "text": "ready", "tool_calls": {"tool_calls": []},
        }),
        workspace_resolver=lambda user: "trusted-workspace",
        context_required_tools_for_owner=lambda owner_id: set(),
        legacy_tools_for_owner=lambda owner_id: set(),
    )
    with pytest.raises(TypeError, match="explicit boolean"):
        ambiguous.tools_for_user(SimpleNamespace(user_id="owner-1"))


def test_knowledge_search_schema_cannot_be_supplied_by_base_schema_factory():
    from automation.knowledge_search_tool_adapter import KNOWLEDGE_SEARCH_TOOL
    factories = build(schemas=[KNOWLEDGE_SEARCH_TOOL])
    with pytest.raises(ValueError, match="owned by this resolver"):
        factories.tools_for_user(SimpleNamespace(user_id="owner-1"))

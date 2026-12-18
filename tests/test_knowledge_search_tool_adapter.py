from dataclasses import dataclass
import json

import pytest

from automation.knowledge_search_tool_adapter import (
    KNOWLEDGE_SEARCH_TOOL,
    KnowledgeSearchTool,
)
from core.tool_execution_context import ToolExecutionContext
from knowledge.sqlite_generation_repository import KnowledgeGenerationRepository


@dataclass
class Principal:
    user_id: str = "user-1"
    authorization_version: int = 1


class Auth:
    def __init__(self):
        self.calls = 0
        self.principal = Principal()

    def resolve_session(self, token):
        assert token == "session-secret"
        self.calls += 1
        return self.principal


class Repository(KnowledgeGenerationRepository):
    def __init__(self, results=None):
        self.calls = []
        self.results = results if results is not None else [{"text": "approved"}]

    def search_published(self, **kwargs):
        self.calls.append(kwargs)
        return self.results


def context():
    return ToolExecutionContext(
        actor_id="user-1", session_token="session-secret", request_id="req-1"
    )


def build(auth=None, repository=None, workspace="workspace-trusted"):
    auth = auth or Auth()
    repository = repository or Repository()
    tool = KnowledgeSearchTool(
        auth, repository, workspace_resolver=lambda principal: workspace
    )
    return tool, auth, repository


def test_search_uses_trusted_workspace_and_out_of_band_session():
    tool, auth, repository = build()
    result = tool.invoke_with_context(json.dumps({"query": "roadmap"}), context())
    assert json.loads(result) == [{"text": "approved"}]
    assert len(repository.calls) == 1
    assert repository.calls[0] == {
        "session_token": "session-secret",
        "workspace_id": "workspace-trusted",
        "query": "roadmap",
        "limit": 10,
    }
    assert auth.calls == 2


@pytest.mark.parametrize("payload", [
    {"query": "x", "workspace_id": "attacker-workspace"},
    {"query": "x", "actor_id": "attacker"},
    {"query": "x", "session_token": "attacker-token"},
    {"query": "x", "limit": True},
    {"query": "x", "limit": 21},
    {"query": ""},
])
def test_rejects_identity_scope_and_invalid_argument_overrides(payload):
    tool, auth, repository = build()
    assert tool.invoke_with_context(json.dumps(payload), context()) == "Knowledge search denied."
    assert repository.calls == []
    assert auth.calls == 0



@pytest.mark.parametrize("argument", [
    '{"query":"safe","query":"ambiguous"}',
    '{"query":"safe","limit":2,"limit":20}',
    '{"query":"safe","limit":NaN}',
    '{"query":"safe","limit":Infinity}',
    '{"query":"safe","metadata":{"scope":"one","scope":"two"}}',
])
def test_rejects_ambiguous_or_non_finite_json_before_authorization(argument):
    tool, auth, repository = build()
    assert tool.invoke_with_context(argument, context()) == "Knowledge search denied."
    assert auth.calls == 0
    assert repository.calls == []



def test_rejects_missing_or_mismatched_context_before_repository_access():
    tool, auth, repository = build()
    assert tool.invoke_with_context('{"query":"x"}', None) == "Knowledge search denied."
    bad_context = ToolExecutionContext(
        actor_id="different-user", session_token="session-secret", request_id="req-2"
    )
    assert tool.invoke_with_context('{"query":"x"}', bad_context) == "Knowledge search denied."
    assert repository.calls == []


def test_rejects_revoked_session_before_search():
    auth = Auth()
    auth.principal = None
    tool, _, repository = build(auth=auth)
    assert tool.invoke_with_context('{"query":"x"}', context()) == "Knowledge search denied."
    assert repository.calls == []


def test_rejects_authorization_version_change_after_search():
    auth = Auth()
    repository = Repository()

    class ChangingRepository(Repository):
        def search_published(self, **kwargs):
            auth.principal.authorization_version = 2
            return [{"text": "must not escape"}]

    tool, _, _ = build(auth=auth, repository=ChangingRepository())
    assert tool.invoke_with_context('{"query":"x"}', context()) == "Knowledge search denied."


def test_fails_closed_when_workspace_resolver_or_repository_fails():
    auth = Auth()
    repository = Repository()
    tool = KnowledgeSearchTool(
        auth, repository, workspace_resolver=lambda principal: None
    )
    assert tool.invoke_with_context('{"query":"x"}', context()) == "Knowledge search denied."
    assert repository.calls == []


def test_tool_schema_is_strict_and_does_not_expose_workspace():
    properties = KNOWLEDGE_SEARCH_TOOL["function"]["parameters"]["properties"]
    assert set(properties) == {"query", "limit"}
    assert KNOWLEDGE_SEARCH_TOOL["function"]["parameters"]["additionalProperties"] is False


class AllowPolicy:
    def authorize_tool(self, name):
        return name == "knowledge.search"


def test_guarded_runtime_requires_context_and_rejects_workspace_spoofing():
    from core.guarded_tool_runtime import GuardedToolRuntime

    handler, _, repository = build()
    runtime = GuardedToolRuntime(
        {"knowledge.search": handler},
        AllowPolicy(),
        context_required_tools={"knowledge.search"},
    )
    assert "context" in runtime.invoke(
        "knowledge.search", '{"query":"roadmap"}'
    ).lower()
    assert "scope" in runtime.invoke(
        "knowledge.search",
        '{"query":"roadmap","workspace_id":"attacker"}',
        execution_context=context(),
    ).lower()
    assert repository.calls == []
    result = runtime.invoke(
        "knowledge.search", '{"query":"roadmap"}', execution_context=context()
    )
    assert json.loads(result) == [{"text": "approved"}]


def test_rejects_session_revocation_during_search():
    auth = Auth()
    repository = Repository()

    class RevokingRepository(Repository):
        def search_published(self, **kwargs):
            auth.principal = None
            return [{"text": "must not escape"}]

    tool, _, _ = build(auth=auth, repository=RevokingRepository())
    assert tool.invoke_with_context('{"query":"x"}', context()) == "Knowledge search denied."


def test_application_composition_registers_knowledge_search_as_context_required():
    from automation.knowledge_search_tool_adapter import build_knowledge_search_protocol

    class Policy:
        def authorize_tool(self, name):
            return name == "knowledge.search"

    protocol, schema = build_knowledge_search_protocol(
        {},
        Policy(),
        Auth(),
        Repository(),
        workspace_resolver=lambda principal: "workspace-trusted",
        context_required_tools=set(),
        legacy_tools=set(),
    )
    assert schema is KNOWLEDGE_SEARCH_TOOL
    results = protocol.dispatch(
        json.dumps({"tool_calls": [{
            "id": "call-1",
            "name": "knowledge.search",
            "arguments": {"query": "roadmap"},
        }]}),
        execution_context=context(),
    )
    assert json.loads(results[0].output) == [{"text": "approved"}]


def test_application_composition_requires_explicit_classification_of_existing_tools():
    from automation.knowledge_search_tool_adapter import build_knowledge_search_protocol

    class Policy:
        def authorize_tool(self, name):
            return True

    with pytest.raises(ValueError, match="classified"):
        build_knowledge_search_protocol(
            {"existing.tool": lambda argument: argument},
            Policy(),
            Auth(),
            Repository(),
            workspace_resolver=lambda principal: "workspace-trusted",
            context_required_tools=set(),
            legacy_tools=set(),
        )


def test_application_composition_does_not_allow_knowledge_search_as_legacy():
    from automation.knowledge_search_tool_adapter import build_knowledge_search_protocol

    class Policy:
        def authorize_tool(self, name):
            return True

    with pytest.raises(ValueError, match="both context-required and legacy"):
        build_knowledge_search_protocol(
            {},
            Policy(),
            Auth(),
            Repository(),
            workspace_resolver=lambda principal: "workspace-trusted",
            context_required_tools=set(),
            legacy_tools={"knowledge.search"},
        )


def test_fails_closed_when_initial_live_session_lookup_raises():
    class UnavailableAuth(Auth):
        def resolve_session(self, token):
            raise RuntimeError("auth database unavailable")

    tool, _, repository = build(auth=UnavailableAuth())
    assert tool.invoke_with_context('{"query":"x"}', context()) == "Knowledge search denied."
    assert repository.calls == []


def test_fails_closed_when_final_live_session_lookup_raises():
    class FailingSecondLookup(Auth):
        def resolve_session(self, token):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("auth database unavailable")
            return self.principal

    auth = FailingSecondLookup()
    tool, _, repository = build(auth=auth)
    assert tool.invoke_with_context('{"query":"x"}', context()) == "Knowledge search denied."
    assert len(repository.calls) == 1



def test_user_schema_resolver_exposes_knowledge_search_only_with_explicit_capability():
    from automation.knowledge_search_tool_adapter import build_user_tool_schema_resolver

    base = [{"type": "function", "function": {
        "name": "public.echo", "description": "Echo", "parameters": {"type": "object"}
    }}]
    allowed = build_user_tool_schema_resolver(
        lambda user: base,
        lambda user: user == "owner",
    )
    denied = build_user_tool_schema_resolver(
        lambda user: base,
        lambda user: False,
    )
    owner_tools = allowed("owner")
    other_tools = denied("other")
    assert [item["function"]["name"] for item in owner_tools] == [
        "public.echo", "knowledge.search"
    ]
    assert [item["function"]["name"] for item in other_tools] == ["public.echo"]
    assert "knowledge.search" not in [item["function"]["name"] for item in base]
    owner_tools[-1]["function"]["parameters"]["properties"]["query"]["maxLength"] = 1
    assert KNOWLEDGE_SEARCH_TOOL["function"]["parameters"]["properties"]["query"]["maxLength"] == 2000


def test_user_schema_resolver_fails_closed_on_ambiguous_capability_or_duplicate_schema():
    from automation.knowledge_search_tool_adapter import build_user_tool_schema_resolver

    ambiguous = build_user_tool_schema_resolver(lambda user: [], lambda user: 1)
    with pytest.raises(TypeError, match="explicit boolean"):
        ambiguous("owner")

    duplicate = build_user_tool_schema_resolver(
        lambda user: [
            {"function": {"name": "same"}},
            {"function": {"name": "same"}},
        ],
        lambda user: True,
    )
    with pytest.raises(ValueError, match="unique"):
        duplicate("owner")


def test_user_schema_resolver_rejects_pre_registered_knowledge_schema():
    from automation.knowledge_search_tool_adapter import build_user_tool_schema_resolver

    resolver = build_user_tool_schema_resolver(
        lambda user: [KNOWLEDGE_SEARCH_TOOL],
        lambda user: True,
    )
    with pytest.raises(ValueError, match="owned by this resolver"):
        resolver("owner")

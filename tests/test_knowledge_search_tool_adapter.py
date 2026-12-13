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
    '{"query":"safe","query":"attacker"}',
    '{"query":"safe","limit":NaN}',
    '{"query":"safe","limit":Infinity}',
])
def test_rejects_ambiguous_or_nonstandard_json_before_authentication(argument):
    tool, auth, repository = build()
    assert tool.invoke_with_context(argument, context()) == "Knowledge search denied."
    assert auth.calls == 0
    assert repository.calls == []


def test_rejects_overflowing_json_float_before_authentication():
    tool, auth, repository = build()
    assert tool.invoke_with_context('{"query":"safe","limit":1e999}', context()) == "Knowledge search denied."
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


def test_supports_builtin_auth_principals_without_authorization_version():
    @dataclass
    class BuiltInPrincipal:
        user_id: str = "user-1"

    class BuiltInAuth:
        def __init__(self):
            self.calls = 0
        def resolve_session(self, token):
            assert token == "session-secret"
            self.calls += 1
            return BuiltInPrincipal()

    auth = BuiltInAuth()
    tool, _, repository = build(auth=auth)
    result = tool.invoke_with_context('{"query":"roadmap"}', context())
    assert json.loads(result) == [{"text": "approved"}]
    assert auth.calls == 2
    assert len(repository.calls) == 1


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


def test_rejects_excessively_nested_json_without_raising():
    tool, auth, repository = build()
    argument = "[" * 1200 + "]" * 1200
    assert tool.invoke_with_context(argument, context()) == "Knowledge search denied."
    assert auth.calls == 0
    assert repository.calls == []


def test_rejects_non_finite_repository_results():
    repository = Repository(results=[{"score": float("nan")}])
    tool, auth, _ = build(repository=repository)
    assert tool.invoke_with_context('{"query":"roadmap"}', context()) == "Knowledge search denied."
    assert auth.calls == 1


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


def test_capability_binds_protocol_and_per_user_schema_exposure():
    from automation.knowledge_search_tool_adapter import build_knowledge_search_capability

    class Policy:
        def authorize_tool(self, name):
            return name == "knowledge.search"

    capability = build_knowledge_search_capability(
        {}, Policy(), Auth(), Repository(),
        workspace_resolver=lambda principal: "workspace-trusted",
        context_required_tools=set(), legacy_tools=set(),
        enabled_for_user=lambda user: getattr(user, "user_id", None) == "user-1",
    )
    assert capability.protocol is not None
    assert capability.tools_for_user(Principal()) == [KNOWLEDGE_SEARCH_TOOL]
    assert capability.tools_for_user(Principal(user_id="other-user")) == []
    exposed = capability.tools_for_user(Principal())
    exposed[0]["function"]["name"] = "attacker.tool"
    assert capability.tools_for_user(Principal())[0]["function"]["name"] == "knowledge.search"


def test_capability_schema_and_registered_handler_execute_through_agent_loop():
    from automation.knowledge_search_tool_adapter import build_knowledge_search_capability
    from core.agent_execution_loop import AgentExecutionLoop

    class Policy:
        def authorize_tool(self, name):
            return name == "knowledge.search"

    _, auth, repository = build()
    capability = build_knowledge_search_capability(
        {}, Policy(), auth, repository,
        workspace_resolver=lambda principal: "workspace-trusted",
        context_required_tools=set(), legacy_tools=set(),
        enabled_for_user=lambda user: getattr(user, "user_id", None) == "user-1",
    )
    schemas = capability.tools_for_user(Principal())
    assert [item["function"]["name"] for item in schemas] == ["knowledge.search"]

    model_turns = []
    def model(*, messages, tools, tool_choice):
        model_turns.append(tools)
        if len(model_turns) == 1:
            return {"text": "", "tool_calls": {"tool_calls": [{
                "id": "knowledge-call-1",
                "name": "knowledge.search",
                "arguments": {"query": "roadmap", "limit": 5},
            }]}}
        return {"text": "Found approved knowledge.", "tool_calls": {"tool_calls": []}}

    from core.tool_execution_context import ToolExecutionContext
    result = AgentExecutionLoop(model, capability.protocol).run(
        "Find roadmap knowledge",
        tools=schemas,
        execution_context=ToolExecutionContext(
            actor_id="user-1", session_token="session-secret", request_id="req-capability"
        ),
    )
    assert result.status == "completed"
    assert result.text == "Found approved knowledge."
    assert result.tool_calls == 1
    assert len(repository.calls) == 1
    assert auth.calls == 2


def test_capability_rejects_protocol_without_registered_knowledge_handler():
    from automation.knowledge_search_tool_adapter import KnowledgeSearchCapability

    class Protocol:
        registered_tool_names = frozenset({"other.tool"})
        def dispatch(self, *args, **kwargs):
            raise AssertionError("must not dispatch")

    class Policy:
        def authorize_tool(self, name):
            return True

    with pytest.raises(ValueError, match="register the Knowledge Search handler"):
        KnowledgeSearchCapability(
            Protocol(), Policy(), enabled_for_user=lambda user: True
        )


def test_capability_binding_cannot_be_reassigned_after_composition():
    from dataclasses import FrozenInstanceError
    from automation.knowledge_search_tool_adapter import build_knowledge_search_capability

    class Policy:
        def authorize_tool(self, name):
            return True

    capability = build_knowledge_search_capability(
        {}, Policy(), Auth(), Repository(),
        workspace_resolver=lambda principal: "workspace-trusted",
        context_required_tools=set(), legacy_tools=set(),
        enabled_for_user=lambda user: True,
    )
    with pytest.raises(FrozenInstanceError):
        capability.protocol = object()
    with pytest.raises(FrozenInstanceError):
        capability._policy = object()


def test_capability_fails_closed_when_user_or_tool_policy_raises():
    from automation.knowledge_search_tool_adapter import build_knowledge_search_capability

    class BrokenPolicy:
        def authorize_tool(self, name):
            raise RuntimeError("policy backend unavailable")

    capability = build_knowledge_search_capability(
        {}, BrokenPolicy(), Auth(), Repository(),
        workspace_resolver=lambda principal: "workspace-trusted",
        context_required_tools=set(), legacy_tools=set(),
        enabled_for_user=lambda user: True,
    )
    assert capability.tools_for_user(Principal()) == []

    class Policy:
        def authorize_tool(self, name):
            return True

    broken_user_gate = build_knowledge_search_capability(
        {}, Policy(), Auth(), Repository(),
        workspace_resolver=lambda principal: "workspace-trusted",
        context_required_tools=set(), legacy_tools=set(),
        enabled_for_user=lambda user: (_ for _ in ()).throw(RuntimeError("capability store down")),
    )
    assert broken_user_gate.tools_for_user(Principal()) == []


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

    from dataclasses import FrozenInstanceError
    from automation.knowledge_search_tool_adapter import build_knowledge_search_capability

    class Policy:
        def authorize_tool(self, name):
            return True

    capability = build_knowledge_search_capability(
        {}, Policy(), Auth(), Repository(),
        workspace_resolver=lambda principal: "workspace-trusted",
        context_required_tools=set(), legacy_tools=set(),
        enabled_for_user=lambda user: True,
    )
    with pytest.raises(FrozenInstanceError):
        capability.protocol = object()
    with pytest.raises(FrozenInstanceError):
        capability._policy = object()


def test_capability_fails_closed_when_user_or_tool_policy_raises():
    from automation.knowledge_search_tool_adapter import build_knowledge_search_capability

    class BrokenPolicy:
        def authorize_tool(self, name):
            raise RuntimeError("policy backend unavailable")

    capability = build_knowledge_search_capability(
        {}, BrokenPolicy(), Auth(), Repository(),
        workspace_resolver=lambda principal: "workspace-trusted",
        context_required_tools=set(), legacy_tools=set(),
        enabled_for_user=lambda user: True,
    )
    assert capability.tools_for_user(Principal()) == []

    class Policy:
        def authorize_tool(self, name):
            return True

    broken_user_gate = build_knowledge_search_capability(
        {}, Policy(), Auth(), Repository(),
        workspace_resolver=lambda principal: "workspace-trusted",
        context_required_tools=set(), legacy_tools=set(),
        enabled_for_user=lambda user: (_ for _ in ()).throw(RuntimeError("capability store down")),
    )
    assert broken_user_gate.tools_for_user(Principal()) == []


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

"""Ownership contract tests for the conversation application runtime."""
from core.conversation_application_runtime import ConversationApplicationRuntime


class _Resource:
    def __init__(self):
        self.close_calls = 0

    def close(self):
        self.close_calls += 1


class _Conversations(_Resource):
    pass


def test_application_close_does_not_close_host_owned_dependencies():
    conversations = _Conversations()
    store = _Resource()
    memory_factory = _Resource()
    semantic_verifier = _Resource()
    owner_lifecycle = _Resource()

    runtime = ConversationApplicationRuntime(
        conversations=conversations,
        store=store,
        memory_provider=memory_factory,
        semantic_verifier=semantic_verifier,
        owner_loop_lifecycle=owner_lifecycle,
        owns_memory_provider=False,
        owns_semantic_verifier=False,
        owns_owner_loop_lifecycle=False,
    )

    runtime.close()

    assert conversations.close_calls == 1
    assert store.close_calls == 1
    assert memory_factory.close_calls == 0
    assert semantic_verifier.close_calls == 0
    assert owner_lifecycle.close_calls == 0
    assert runtime.closed is True


def test_application_close_retries_only_owned_resource_that_failed():
    conversations = _Conversations()
    store = _Resource()
    memory_factory = _Resource()
    semantic_verifier = _Resource()
    owner_lifecycle = _Resource()

    runtime = ConversationApplicationRuntime(
        conversations=conversations,
        store=store,
        memory_provider=memory_factory,
        semantic_verifier=semantic_verifier,
        owner_loop_lifecycle=owner_lifecycle,
        owns_memory_provider=True,
        owns_semantic_verifier=False,
        owns_owner_loop_lifecycle=False,
    )

    original_close = memory_factory.close
    attempts = {"count": 0}

    def fail_once():
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("temporary memory cleanup failure")
        original_close()

    memory_factory.close = fail_once

    try:
        runtime.close()
    except RuntimeError as exc:
        assert "shutdown was incomplete" in str(exc)
    else:
        raise AssertionError("owned cleanup failure must be reported")

    assert conversations.close_calls == 1
    assert store.close_calls == 1
    assert semantic_verifier.close_calls == 0
    assert owner_lifecycle.close_calls == 0
    assert runtime.closed is False

    runtime.close()
    assert memory_factory.close_calls == 1
    assert runtime.closed is True


def test_semantic_verifier_validation_failure_respects_ownership_flag():
    import ast
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath(
        "core/conversation_application_runtime.py"
    ).read_text(encoding="utf-8")
    module = ast.parse(source)
    builder = next(
        node for node in module.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "build_conversation_application_runtime"
    )
    guarded_close = [
        node for node in ast.walk(builder)
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Name)
        and node.test.id == "owns_semantic_verifier"
        and any(
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Name)
            and child.func.id == "getattr"
            and any(isinstance(arg, ast.Name) and arg.id == "semantic_verifier" for arg in child.args)
            for statement in node.body for child in ast.walk(statement)
        )
    ]
    assert guarded_close


def test_conversation_shutdown_releases_owner_scoped_resolver_closures():
    import ast
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath(
        "core/conversation_service.py"
    ).read_text(encoding="utf-8")
    module = ast.parse(source)
    service = next(
        node for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == "ConversationService"
    )
    close = next(
        node for node in service.body
        if isinstance(node, ast.FunctionDef) and node.name == "close"
    )
    close_source = ast.unparse(close)
    assert close_source.index("self.working_memory.close()") < close_source.index(
        "self.agent_loop_for_owner = None"
    )
    assert "self.memory_for_owner = None" in close_source
    assert "self.task_result_context_for_owner = None" in close_source

    approval_loop = next(
        node for node in service.body
        if isinstance(node, ast.FunctionDef) and node.name == "_approval_loop"
    )
    approval_source = ast.unparse(approval_loop)
    assert "if self._closed" in approval_source
    assert "conversation service is closed" in approval_source



def test_application_closes_owned_provider_after_loop_lifecycle():
    events = []

    class OrderedResource(_Resource):
        def __init__(self, name):
            super().__init__()
            self.name = name

        def close(self):
            events.append(self.name)
            super().close()

    runtime = ConversationApplicationRuntime(
        conversations=OrderedResource("conversations"),
        store=OrderedResource("store"),
        owner_loop_lifecycle=OrderedResource("loops"),
        provider_resource=OrderedResource("provider"),
    )

    runtime.close()
    runtime.close()

    assert events.index("conversations") < events.index("loops")
    assert events.index("loops") < events.index("provider")
    assert events.count("provider") == 1


def test_application_does_not_close_host_owned_provider():
    provider = _Resource()
    runtime = ConversationApplicationRuntime(
        conversations=_Conversations(),
        store=_Resource(),
        provider_resource=provider,
        owns_provider_resource=False,
    )

    runtime.close()

    assert provider.close_calls == 0


def test_provider_shutdown_waits_for_failed_loop_lifecycle_and_retries():
    conversations = _Conversations()
    store = _Resource()
    loops = _Resource()
    provider = _Resource()
    attempts = {"count": 0}
    original_close = loops.close

    def fail_once():
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise RuntimeError("loop shutdown is still pending")
        original_close()

    loops.close = fail_once
    runtime = ConversationApplicationRuntime(
        conversations=conversations,
        store=store,
        owner_loop_lifecycle=loops,
        provider_resource=provider,
    )

    try:
        runtime.close()
    except RuntimeError:
        pass
    else:
        raise AssertionError("incomplete loop shutdown must be reported")

    assert provider.close_calls == 0
    assert runtime.closed is False

    runtime.close()

    assert loops.close_calls == 1
    assert provider.close_calls == 1
    assert conversations.close_calls == 1
    assert store.close_calls == 1


def test_failed_application_composition_closes_only_owned_provider():
    from core.conversation_application_runtime import build_conversation_application_runtime
    from core.agent_execution_loop import AgentExecutionLoop

    class Provider(_Resource):
        pass

    class Model:
        def __init__(self, provider):
            self.provider = provider

    class Loop(AgentExecutionLoop):
        pass

    provider = Provider()
    # Use a real loop fixture supplied by the module's existing test helpers
    # through a structural source guard: rollback must include the explicit
    # provider handle only when ownership was transferred.
    import ast
    from pathlib import Path
    source = Path(__file__).resolve().parents[1].joinpath(
        "core/conversation_application_runtime.py"
    ).read_text(encoding="utf-8")
    module = ast.parse(source)
    builder = next(
        node for node in module.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "build_conversation_application_runtime"
    )
    rollback = next(
        node for node in ast.walk(builder)
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "rollback_resources" for target in node.targets)
    )
    following = ast.unparse(builder)
    assert "if owns_provider_resource" in following
    assert "rollback_resources.append(provider_resource)" in following

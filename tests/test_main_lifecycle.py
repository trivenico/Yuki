"""CLI lifecycle regression coverage; executed by the later Brain verification gate."""
from main import _close_runtime_resources


class _Closable:
    def __init__(self, name, calls, fail=False):
        self.name = name
        self.calls = calls
        self.fail = fail

    def close(self):
        self.calls.append(self.name)
        if self.fail:
            raise RuntimeError("synthetic close failure")


def test_runtime_resources_close_in_dependency_order(capsys):
    calls = []
    task = _Closable("task", calls)
    conversation = _Closable("conversation", calls)

    _close_runtime_resources(task, conversation)

    assert calls == ["task", "conversation"]
    assert capsys.readouterr().out == ""


def test_one_close_failure_does_not_skip_remaining_resources(capsys):
    calls = []
    task = _Closable("task", calls, fail=True)
    conversation = _Closable("conversation", calls)

    _close_runtime_resources(task, conversation)

    assert calls == ["task", "conversation"]
    assert "durable task runtime could not close cleanly" in capsys.readouterr().out


def test_missing_runtime_is_ignored(capsys):
    calls = []
    _close_runtime_resources(None, _Closable("conversation", calls))

    assert calls == ["conversation"]
    assert capsys.readouterr().out == ""


def test_repeated_shutdown_closes_each_runtime_only_once(capsys):
    calls = []
    task = _Closable("task", calls)
    conversation = _Closable("conversation", calls)

    _close_runtime_resources(task, conversation)
    _close_runtime_resources(task, conversation)

    assert calls == ["task", "conversation"]
    assert capsys.readouterr().out == ""



def test_provider_cleanup_waits_for_registered_worker_to_stop(capsys):
    from main import _close_provider_safely, _register_provider_worker_guard

    calls = []

    class Provider:
        def close(self):
            calls.append("provider")

    class Controller:
        alive = True
        def status(self):
            return {"thread_alive": self.alive}

    provider = Provider()
    controller = Controller()
    _register_provider_worker_guard(provider, controller)
    _close_provider_safely(provider)
    assert calls == []
    assert "cleanup deferred" in capsys.readouterr().out

    controller.alive = False
    _close_provider_safely(provider)
    _close_provider_safely(provider)
    assert calls == ["provider"]


def test_runtime_close_can_retry_after_worker_shutdown(capsys):
    from main import _close_runtime_resources

    class Runtime:
        def __init__(self):
            self.calls = 0
        def close(self):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("worker still active")

    runtime = Runtime()
    _close_runtime_resources(runtime, None)
    assert "could not close cleanly" in capsys.readouterr().out
    _close_runtime_resources(runtime, None)
    assert runtime.calls == 2


def test_runtime_cleanup_waits_for_registered_worker(capsys):
    from main import _close_runtime_resources, _register_runtime_worker_guard

    calls = []

    class Runtime:
        def close(self):
            calls.append("runtime")

    class Controller:
        alive = True
        def status(self):
            return {"thread_alive": self.alive}

    runtime = Runtime()
    controller = Controller()
    _register_runtime_worker_guard(runtime, controller)
    _close_runtime_resources(runtime, None)
    assert calls == []
    assert "cleanup deferred" in capsys.readouterr().out

    controller.alive = False
    _close_runtime_resources(runtime, None)
    assert calls == ["runtime"]


def test_runtime_cleanup_fails_closed_when_worker_status_is_unknown(capsys):
    from main import _close_runtime_resources, _register_runtime_worker_guard

    calls = []

    class Runtime:
        def close(self):
            calls.append("runtime")

    class Controller:
        def status(self):
            raise RuntimeError("status unavailable")

    runtime = Runtime()
    _register_runtime_worker_guard(runtime, Controller())
    _close_runtime_resources(runtime, None)
    assert calls == []
    assert "cleanup deferred" in capsys.readouterr().out


def test_composition_root_shutdown_stops_workers_before_closing_runtime_and_provider(capsys):
    from main import (
        _register_provider_worker_guard, _register_runtime_worker_guard,
        _shutdown_cli_resources,
    )

    events = []
    class Controller:
        def stop(self, *, timeout_seconds):
            events.append("worker")
            return True
        def status(self):
            return {"thread_alive": False}

    class Runtime:
        def __init__(self, name):
            self.name = name
        def close(self):
            events.append(self.name)

    class Provider:
        def close(self):
            events.append("provider")

    controller = Controller()
    workers = type("Workers", (), {"controller": controller})()
    task = Runtime("task")
    conversation = Runtime("conversation")
    provider = Provider()
    _register_runtime_worker_guard(task, controller)
    _register_runtime_worker_guard(conversation, controller)
    _register_provider_worker_guard(provider, controller)

    assert _shutdown_cli_resources(workers, task, conversation, provider)
    assert events == ["worker", "task", "conversation", "provider"]
    assert capsys.readouterr().out == ""



def test_composition_root_does_not_close_runtime_when_stop_is_unconfirmed(capsys):
    from main import _register_runtime_worker_guard, _shutdown_cli_resources

    events = []

    class Controller:
        def stop(self, *, timeout_seconds):
            return False
        def status(self):
            return {"thread_alive": False}

    class Runtime:
        def close(self):
            events.append("runtime")

    class Provider:
        def close(self):
            events.append("provider")

    controller = Controller()
    workers = type("Workers", (), {"controller": controller})()
    runtime = Runtime()
    provider = Provider()
    _register_runtime_worker_guard(runtime, controller)

    assert not _shutdown_cli_resources(workers, runtime, None, provider)
    assert events == []
    output = capsys.readouterr().out
    assert "Runtime cleanup deferred" in output
    assert "Provider cleanup deferred" in output


def test_composition_root_does_not_close_provider_when_stop_reports_failure(capsys):
    from main import _register_provider_worker_guard, _shutdown_cli_resources

    events = []

    class Controller:
        def stop(self, *, timeout_seconds):
            events.append("worker")
            return False
        def status(self):
            # Even if the thread has exited by the time it is inspected, a
            # failed stop result remains an explicit unconfirmed shutdown.
            return {"thread_alive": False}

    class Provider:
        def close(self):
            events.append("provider")

    controller = Controller()
    workers = type("Workers", (), {"controller": controller})()
    provider = Provider()
    _register_provider_worker_guard(provider, controller)

    assert not _shutdown_cli_resources(workers, None, None, provider)
    assert events == ["worker"]
    assert "Provider cleanup deferred" in capsys.readouterr().out

def test_composition_root_defers_runtime_and_provider_when_worker_stop_is_unconfirmed(capsys):
    from main import (
        _register_provider_worker_guard, _register_runtime_worker_guard,
        _shutdown_cli_resources,
    )

    events = []
    class Controller:
        alive = True
        def stop(self, *, timeout_seconds):
            events.append("worker")
            return not self.alive
        def status(self):
            return {"thread_alive": self.alive}

    class Runtime:
        def close(self):
            events.append("runtime")

    class Provider:
        def close(self):
            events.append("provider")

    controller = Controller()
    workers = type("Workers", (), {"controller": controller})()
    runtime = Runtime()
    provider = Provider()
    _register_runtime_worker_guard(runtime, controller)
    _register_provider_worker_guard(provider, controller)

    assert not _shutdown_cli_resources(workers, runtime, None, provider)
    assert events == ["worker"]
    assert "cleanup will remain deferred" in capsys.readouterr().out

    controller.alive = False
    assert _shutdown_cli_resources(workers, runtime, None, provider)
    assert events == ["worker", "worker", "runtime", "provider"]


def test_composition_root_atexit_hook_is_registered_after_required_runtime_composition():
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    task_registration = source.index("atexit.register(_close_runtime_resources, task_runtime, None)")
    ordered_shutdown = source.index("_shutdown_cli_resources, local_workers, task_runtime,")
    assert task_registration < ordered_shutdown


def test_verifier_cleanup_is_registered_before_optional_provider_construction():
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    registration = source.index("atexit.register(_close_verifier_resources)")
    provider_creation = source.index("verifier_provider = create_provider(verifier_config, environ=verifier_env)")
    assert registration < provider_creation
    assert "def _close_semantic_verifier_resources(semantic_verifier, verifier_provider):" in source
    assert "_close_semantic_verifier_resources(semantic_verifier, verifier_provider)" in source
    assert "semantic_verifier.close()" in source


def test_worker_atexit_retry_runs_before_unified_runtime_cleanup():
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    unified = source.index("_shutdown_cli_resources, local_workers, task_runtime,")
    worker_retry = source.index("atexit.register(local_workers.controller.stop, timeout_seconds=30.0)", unified)
    assert unified < worker_retry
    assert "if not stopped:" in source
    assert "atexit.register(local_workers.controller.stop, timeout_seconds=30.0)" in source


def test_partial_task_runtime_startup_registers_worker_retry_only_when_stop_fails():
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    failure = source.index("Required Yuki Brain task runtime could not be composed")
    registration = source.rfind("atexit.register(local_workers.controller.stop, timeout_seconds=30.0)", 0, failure)
    stop_check = source.rfind("if not stopped:", 0, failure)
    assert registration >= 0
    assert stop_check >= 0
    assert stop_check < registration


def test_worker_shutdown_is_registered_before_required_task_runtime_build():
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    worker_registration = source.index("_register_provider_worker_guard(ai.provider, local_workers.controller)")
    task_runtime_build = source.index("task_runtime = build_local_task_execution_runtime(config, ai.provider)")
    assert worker_registration < task_runtime_build
    assert "atexit.register(local_workers.controller.stop, timeout_seconds=30.0)" in source

def test_cli_help_does_not_advertise_disabled_cloud_answer_path():
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    assert "Disabled: direct cloud answers bypass Brain verification" in source
    assert "Explicitly send an allow-listed task prompt to cloud" not in source
    assert source.count("/ask PROMPT") == 1


def test_brain_status_exposes_core_gate_separately_from_optional_capabilities():
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    assert source.count("Yuki Brain core readiness: ready (required startup dependency gate passed)") == 2


def test_skill_command_errors_do_not_terminate_cli_loop():
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    assert "Skill operation failed safely" in source
    assert "Use /skill NAME [ARG]." in source


def test_main_fails_closed_when_required_brain_runtime_cannot_compose():
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    assert "Required Yuki Brain conversation runtime could not be composed" in source
    assert "Required Yuki Brain task runtime could not be composed" in source
    assert "refusing degraded startup" in source
    assert "_close_provider_safely(ai.provider)" in source


def test_cli_ask_route_uses_the_brain_acceptance_pipeline():
    import ast
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    main = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    ask_branch = next(
        node for node in ast.walk(main)
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Call)
        and isinstance(node.test.func, ast.Attribute)
        and node.test.func.attr == "startswith"
        and node.test.args
        and isinstance(node.test.args[0], ast.Constant)
        and node.test.args[0].value == "/ask "
    )
    calls = {
        node.func.id for node in ast.walk(ask_branch)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "_reply_to_brain" in calls
    assert "ask" not in calls


def test_cli_task_route_uses_durable_brain_task_runtime():
    import ast
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    main = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    task_branch = next(
        node for node in ast.walk(main)
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Call)
        and isinstance(node.test.func, ast.Attribute)
        and node.test.func.attr == "startswith"
        and node.test.args
        and isinstance(node.test.args[0], ast.Constant)
        and node.test.args[0].value == "/task "
    )
    calls = {
        node.func.id for node in ast.walk(task_branch)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }
    assert "_run_durable_task" in calls
    assert "run" not in calls


def test_cli_direct_cloud_answer_route_is_disabled():
    import ast
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    main = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    cloud_branch = next(
        node for node in ast.walk(main)
        if isinstance(node, ast.If)
        and isinstance(node.test, ast.Call)
        and isinstance(node.test.func, ast.Attribute)
        and node.test.func.attr == "startswith"
        and node.test.args
        and isinstance(node.test.args[0], ast.Constant)
        and node.test.args[0].value == "/ask-cloud "
    )
    assert not any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "generate_for"
        for node in ast.walk(cloud_branch)
    )


def test_cli_skill_output_is_not_presented_as_semantically_verified_answer():
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    assert "Skill execution result (not independently semantically verified)" in source
    assert "Skill output (tool-provided data; verify before relying on factual claims)" in source


def test_cli_brain_response_displays_each_verification_dimension_without_claiming_proof():
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    assert "Verification provenance:" in source
    assert "citation_integrity=" in source
    assert "independent_verifier=" in source
    assert "semantic_entailment=" in source
    assert "Verification provenance unavailable; no verification claim is made." in source

def test_brain_startup_rejects_disconnected_core_dependencies():
    import pytest
    from main import _assert_brain_core_dependencies_connected

    keys = (
        "answer_evidence_validation", "conversation_provider", "task_orchestrator",
        "task_plan_registry", "task_provider", "task_tool_protocol", "task_store",
        "task_audit_recovery", "executive_planner", "knowledge_memory",
        "workspace_knowledge_chat", "recovery_approval_gate", "recovery_audit_sink",
    )
    audit = {"checks": [{"key": key, "status": "connected"} for key in keys]}
    _assert_brain_core_dependencies_connected(audit)

    audit["checks"].append({"key": "specialist_runtime_identity", "status": "disconnected"})
    # Optional specialist runtime failures do not prevent core Brain chat.
    _assert_brain_core_dependencies_connected(audit)

    audit["checks"][0]["status"] = "disconnected"
    with pytest.raises(RuntimeError, match="answer_evidence_validation"):
        _assert_brain_core_dependencies_connected(audit)


def test_brain_startup_requires_independent_verifier_only_when_configured():
    import pytest
    from main import _assert_brain_core_dependencies_connected

    audit = {"checks": [
        {"key": key, "status": "connected"}
        for key in (
            "answer_evidence_validation", "conversation_provider", "task_orchestrator",
            "task_plan_registry", "task_provider", "task_tool_protocol", "task_store",
            "task_audit_recovery", "executive_planner", "knowledge_memory",
            "workspace_knowledge_chat", "recovery_approval_gate", "recovery_audit_sink",
        )
    ] + [
        {"key": "semantic_claim_verification", "status": "disabled"},
        {"key": "semantic_verification_audit", "status": "connected"},
    ]}
    _assert_brain_core_dependencies_connected(audit)
    with pytest.raises(RuntimeError, match="semantic_claim_verification"):
        _assert_brain_core_dependencies_connected(audit, require_semantic_verifier=True)


def test_cli_required_semantic_verifier_policy_is_fail_closed():
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    assert 'YUKI_REQUIRE_SEMANTIC_VERIFIER' in source
    assert 'must be exactly \'true\' or \'false\'' in source
    assert 'refusing to start without semantic verification' in source
    assert 'refusing to continue.' in source

def test_provider_cleanup_is_idempotent_across_explicit_shutdown_and_atexit(capsys):
    from main import _close_provider_safely

    calls = []

    class Provider:
        def close(self):
            calls.append("provider")

    provider = Provider()
    _close_provider_safely(provider)
    _close_provider_safely(provider)

    assert calls == ["provider"]
    assert capsys.readouterr().out == ""


def test_provider_cleanup_waits_for_dependent_conversation_runtime(capsys):
    from main import (
        _close_provider_safely, _register_provider_runtime_guard,
        _close_runtime_resources,
    )

    events = []

    class Runtime:
        closed = False
        def close(self):
            events.append("runtime")
            self.closed = True

    class Provider:
        def close(self):
            events.append("provider")

    runtime = Runtime()
    provider = Provider()
    _register_provider_runtime_guard(provider, runtime)
    _close_provider_safely(provider)
    assert events == []
    assert "dependent runtime is not confirmed closed" in capsys.readouterr().out

    _close_runtime_resources(None, runtime)
    _close_provider_safely(provider)
    assert events == ["runtime", "provider"]


def test_provider_cleanup_recognizes_task_runtime_health_contract(capsys):
    from main import _close_provider_safely, _register_provider_runtime_guard

    events = []

    class TaskRuntime:
        state = "ready"
        @property
        def health(self):
            return {"status": self.state}

    class Provider:
        def close(self):
            events.append("provider")

    runtime = TaskRuntime()
    provider = Provider()
    _register_provider_runtime_guard(provider, runtime)
    _close_provider_safely(provider)
    assert events == []
    assert "dependent runtime is not confirmed closed" in capsys.readouterr().out

    runtime.state = "closed"
    _close_provider_safely(provider)
    assert events == ["provider"]


def test_composition_shutdown_defers_provider_when_conversation_close_fails(capsys):
    from main import (
        _register_provider_runtime_guard, _shutdown_cli_resources,
    )

    events = []

    class Runtime:
        closed = False
        def __init__(self):
            self.fail = True
        def close(self):
            events.append("runtime")
            if self.fail:
                raise RuntimeError("active reply")
            self.closed = True

    class Provider:
        def close(self):
            events.append("provider")

    runtime = Runtime()
    provider = Provider()
    _register_provider_runtime_guard(provider, runtime)
    assert _shutdown_cli_resources(None, None, runtime, provider)
    assert events == ["runtime"]
    assert "dependent runtime is not confirmed closed" in capsys.readouterr().out

    runtime.fail = False
    assert _shutdown_cli_resources(None, None, runtime, provider)
    assert events == ["runtime", "runtime", "provider"]


def test_provider_cleanup_failure_is_reported_without_escaping(capsys):
    from main import _close_provider_safely

    class Provider:
        def close(self):
            raise RuntimeError("synthetic close failure")

    provider = Provider()
    _close_provider_safely(provider)
    _close_provider_safely(provider)

    assert "Provider cleanup could not complete cleanly" in capsys.readouterr().out


def test_task_runtime_startup_failure_stops_already_composed_optional_workers():
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    start = source.index("task_runtime = build_local_task_execution_runtime")
    end = source.index("# The conversation runtime already has an earlier fallback registration", start)
    failure_path = source[start:end]
    assert "local_workers.controller.stop(timeout_seconds=5.0)" in failure_path

def test_optional_unsupported_tts_backend_does_not_block_brain_startup(monkeypatch, capsys):
    import main

    constructed = []

    class FakeTTS:
        def __init__(self, *, enabled, rate, backend, model_path=None):
            constructed.append((enabled, rate, backend, model_path))
            if backend == "kokoro":
                raise ValueError("backend is not implemented")
            self.enabled = enabled
            self.backend = backend

    monkeypatch.setattr(main, "LocalTTS", FakeTTS)
    result = main._build_optional_tts({
        "voice_enabled": True,
        "tts_rate": 170,
        "tts_backend": "kokoro",
        "piper_model_path": "",
    })

    assert result.enabled is False
    assert result.backend == "piper"
    assert constructed == [
        (True, 170, "kokoro", None),
        (False, 170, "piper", None),
    ]
    output = capsys.readouterr().out
    assert "Optional TTS unavailable (ValueError)" in output
    assert "Brain chat remains available" in output

def test_optional_component_failure_uses_disabled_fallback_without_raising(capsys):
    from main import _build_optional_component

    fallback = object()
    result = _build_optional_component(
        "network reconnaissance",
        lambda: (_ for _ in ()).throw(ValueError("invalid optional allow-list")),
        lambda: fallback,
    )

    assert result is fallback
    output = capsys.readouterr().out
    assert "Optional network reconnaissance unavailable (ValueError)" in output
    assert "Brain core will continue" in output


def test_optional_component_success_does_not_construct_fallback():
    from main import _build_optional_component

    primary = object()
    fallback_calls = []
    result = _build_optional_component(
        "speech recognition",
        lambda: primary,
        lambda: fallback_calls.append(True),
    )

    assert result is primary
    assert fallback_calls == []



def test_component_enabled_reports_effective_runtime_state():
    from main import _component_is_enabled

    class Component:
        enabled = True

    class DisabledFallback:
        enabled = False

    assert _component_is_enabled(Component()) is True
    assert _component_is_enabled(DisabledFallback()) is False
    assert _component_is_enabled(object()) is False


def test_optional_component_does_not_mask_unexpected_programming_error():
    import pytest
    from main import _build_optional_component

    with pytest.raises(TypeError, match="programming defect"):
        _build_optional_component(
            "test subsystem",
            lambda: (_ for _ in ()).throw(TypeError("programming defect")),
            lambda: object(),
        )


def test_optional_component_can_degrade_declared_domain_error(capsys):
    from main import _build_optional_component

    class OptionalSetupError(RuntimeError):
        pass

    fallback = object()
    result = _build_optional_component(
        "optional adapter",
        lambda: (_ for _ in ()).throw(OptionalSetupError("not configured")),
        lambda: fallback,
        expected_errors=(OptionalSetupError,),
    )

    assert result is fallback
    assert "Optional optional adapter unavailable (OptionalSetupError)" in capsys.readouterr().out


def test_provider_cleanup_when_agent_adapter_validation_fails(monkeypatch):
    import pytest
    import main

    events = []

    class InvalidProvider:
        def close(self):
            events.append("provider_closed")

    provider = InvalidProvider()
    registered = []
    monkeypatch.setattr(
        main.atexit, "register",
        lambda callback, *args, **kwargs: registered.append((callback, args, kwargs)),
    )

    class InvalidAgent:
        def __init__(self, supplied):
            assert supplied is provider
            events.append("agent_validation")
            raise TypeError("provider adapter contract is invalid")

    monkeypatch.setattr(main, "YukiAgent", InvalidAgent)

    with pytest.raises(TypeError, match="provider adapter contract"):
        main._build_managed_yuki_agent(lambda: provider)

    assert events == ["agent_validation", "provider_closed"]
    assert len(registered) == 1
    assert registered[0][0] is main._close_provider_safely
    assert registered[0][1] == (provider,)



def test_verifier_cleanup_retries_provider_when_adapter_close_fails(capsys):
    from main import _close_semantic_verifier_resources

    events = []

    class Provider:
        def close(self):
            events.append("provider_closed")

    class Verifier:
        def close(self):
            events.append("verifier_close")
            raise RuntimeError("synthetic verifier cleanup failure")

    provider = Provider()
    assert _close_semantic_verifier_resources(Verifier(), provider) is True
    assert events == ["verifier_close", "provider_closed"]
    output = capsys.readouterr().out
    assert "retrying provider cleanup" in output


def test_brain_dependency_audit_construction_is_inside_startup_rollback():
    import ast
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    main = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    guarded = [
        node for node in ast.walk(main)
        if isinstance(node, ast.Try)
        and any(
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Name)
            and child.func.id == "build_brain_dependency_audit"
            for statement in node.body for child in ast.walk(statement)
        )
    ]
    assert guarded
    assert any(
        isinstance(child, ast.Call)
        and isinstance(child.func, ast.Name)
        and child.func.id == "_assert_brain_core_dependencies_connected"
        for statement in guarded[0].body for child in ast.walk(statement)
    )
    assert guarded[0].handlers


def test_post_runtime_brain_composition_has_one_synchronous_rollback_boundary():
    import ast
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("main.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    main = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    candidates = [
        node for node in ast.walk(main)
        if isinstance(node, ast.Try)
        and any(
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Name)
            and child.func.id == "MemoryStore"
            for statement in node.body for child in ast.walk(statement)
        )
    ]
    assert candidates
    boundary = candidates[0]
    calls = {
        child.func.id for statement in boundary.body for child in ast.walk(statement)
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
    }
    assert {"Planner", "RecoveryAuditLog", "build_brain_dependency_audit"} <= calls
    rollback_calls = {
        child.func.id for handler in boundary.handlers
        for statement in handler.body for child in ast.walk(statement)
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
    }
    assert "_shutdown_cli_resources" in rollback_calls


def test_composition_shutdown_closes_semantic_verifier_before_answer_provider():
    from main import _shutdown_cli_resources

    events = []

    class Verifier:
        def close(self):
            events.append("verifier")

    class Provider:
        def close(self):
            events.append("answer_provider")

    verifier = Verifier()
    provider = Provider()
    _shutdown_cli_resources(
        None, None, None, provider,
        semantic_verifier=verifier,
    )
    _shutdown_cli_resources(
        None, None, None, provider,
        semantic_verifier=verifier,
    )

    assert events == ["verifier", "answer_provider"]

def test_composition_shutdown_stops_registered_archive_worker_before_task_store():
    from main import _register_runtime_worker_guard, _shutdown_cli_resources

    events = []

    class ArchiveWorker:
        alive = True

        def health(self):
            return type("Health", (), {"thread_alive": self.alive})()

        def stop(self, *, timeout_seconds):
            events.append("archive_worker_stop")
            self.alive = False
            return True

    class Runtime:
        def close(self):
            events.append("task_store_close")

    worker = ArchiveWorker()
    runtime = Runtime()
    _register_runtime_worker_guard(runtime, worker)

    assert _shutdown_cli_resources(None, runtime, None, None)
    assert events == ["archive_worker_stop", "task_store_close"]


def test_composition_shutdown_defers_task_store_when_archive_worker_stop_fails(capsys):
    from main import _register_runtime_worker_guard, _shutdown_cli_resources

    events = []

    class ArchiveWorker:
        def health(self):
            return type("Health", (), {"thread_alive": True})()

        def stop(self, *, timeout_seconds):
            events.append("archive_worker_stop")
            return False

    class Runtime:
        def close(self):
            events.append("task_store_close")

    runtime = Runtime()
    _register_runtime_worker_guard(runtime, ArchiveWorker())

    assert not _shutdown_cli_resources(None, runtime, None, None)
    assert events == ["archive_worker_stop"]
    assert "Runtime cleanup deferred" in capsys.readouterr().out


def test_task_event_archive_worker_composition_is_explicit_and_uses_task_runtime_store(tmp_path):
    from main import build_task_event_archive_worker
    from yuki_agent_runtime import TaskStore

    class Runtime:
        def __init__(self, store):
            self.task_store = store

    class Signer:
        key_id = "test-main-event-key"
        def sign(self, payload):
            return b"signature"

    class Verifier:
        def verify(self, *, key_id, payload, signature):
            return key_id == "test-main-event-key" and signature == b"signature"

    class Archive:
        supports_immutable_retention = True
        def put_immutable(self, **kwargs):
            raise AssertionError("empty outbox must not write")
        def get(self, **kwargs):
            raise AssertionError("empty outbox must not read")

    store = TaskStore(tmp_path / "main-task-store.sqlite3")
    worker = build_task_event_archive_worker(
        Runtime(store), signer=Signer(), verifier=Verifier(), archive=Archive(),
    )
    assert worker.health().status == "idle"
    assert not worker.health().thread_alive
    assert worker.stop()


def test_task_event_archive_worker_composition_rejects_missing_durable_runtime():
    import pytest
    from main import build_task_event_archive_worker

    class Signer:
        key_id = "test-main-event-key"
        def sign(self, payload):
            return b"signature"

    class Verifier:
        def verify(self, **kwargs):
            return True

    class Archive:
        supports_immutable_retention = True
        def put_immutable(self, **kwargs):
            return {}
        def get(self, **kwargs):
            return b""

    with pytest.raises(ValueError, match="durable_task_runtime_required"):
        build_task_event_archive_worker(
            None, signer=Signer(), verifier=Verifier(), archive=Archive(),
        )



def test_configured_task_event_archive_factory_is_inert_when_disabled():
    from main import build_configured_task_event_archive_worker

    assert build_configured_task_event_archive_worker(
        None, {"task_event_archive_enabled": False},
    ) is None


def test_configured_task_event_archive_factory_fails_closed_without_trusted_adapters():
    import pytest
    from main import build_configured_task_event_archive_worker

    with pytest.raises(RuntimeError, match="trusted_adapters_missing"):
        build_configured_task_event_archive_worker(
            None, {"task_event_archive_enabled": True},
        )


def test_configured_task_event_archive_factory_starts_only_with_complete_host_adapters(tmp_path):
    from main import build_configured_task_event_archive_worker
    from yuki_agent_runtime import TaskStore

    class Runtime:
        def __init__(self, store):
            self.task_store = store

    class Signer:
        key_id = "configured-test-event-key"
        def sign(self, payload):
            return b"signature"

    class Verifier:
        def verify(self, *, key_id, payload, signature):
            return key_id == "configured-test-event-key" and signature == b"signature"

    class Archive:
        supports_immutable_retention = True
        def put_immutable(self, **kwargs):
            raise AssertionError("empty outbox must not write")
        def get(self, **kwargs):
            raise AssertionError("empty outbox must not read")

    store = TaskStore(tmp_path / "configured-task-store.sqlite3")
    worker = build_configured_task_event_archive_worker(
        Runtime(store),
        {
            "task_event_archive_enabled": True,
            "task_event_archive_retention_days": 730,
            "task_event_archive_batch_size": 12,
            "task_event_archive_poll_interval_seconds": 0.5,
        },
        signer=Signer(), verifier=Verifier(), archive=Archive(),
    )
    assert worker is not None
    assert worker.archiver.retention_days == 730
    assert worker.batch_size == 12
    assert worker.stop(timeout_seconds=2)
    store.close()

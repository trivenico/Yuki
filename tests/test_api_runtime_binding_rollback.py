"""Regression guards for transactional API dependency binding."""
import ast
from pathlib import Path


def _builder():
    source = Path(__file__).resolve().parents[1].joinpath("api/runtime.py").read_text(
        encoding="utf-8"
    )
    module = ast.parse(source)
    return next(
        node for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name == "build_conversation_runtime"
    )


def test_caller_owned_execution_bindings_are_mutated_inside_composition_transaction():
    builder = _builder()
    transaction = next(
        node for node in ast.walk(builder)
        if isinstance(node, ast.Try)
        and any(
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Attribute)
            and child.func.attr == "attach_execution_ledger"
            for statement in node.body for child in ast.walk(statement)
        )
    )

    calls = {
        child.func.attr for statement in transaction.body for child in ast.walk(statement)
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute)
    }
    assert {"attach_execution_ledger", "wire_execution_ledger"} <= calls

    prior_mutations = [
        child for statement in builder.body[:builder.body.index(transaction)]
        for child in ast.walk(statement)
        if isinstance(child, ast.Call)
        and isinstance(child.func, ast.Attribute)
        and child.func.attr in {"attach_execution_ledger"}
    ]
    assert prior_mutations == []


def test_composition_rollback_restores_scanner_and_primary_approval_ledger_bindings():
    builder = _builder()
    transaction = next(
        node for node in ast.walk(builder)
        if isinstance(node, ast.Try)
        and any(
            isinstance(child, ast.Call)
            and isinstance(child.func, ast.Attribute)
            and child.func.attr == "attach_execution_ledger"
            for statement in node.body for child in ast.walk(statement)
        )
    )
    assert transaction.handlers
    rollback_source = ast.unparse(transaction.handlers[0])
    assert "approval_recovery_scanner._execution_ledger = approval_scanner_prior_ledger" in rollback_source
    assert "primary_approval_service.execution_ledger = primary_approval_service_prior_ledger" in rollback_source
    assert "rollback_binding_transaction" in rollback_source


def test_owner_loop_bindings_restore_prior_state_when_runtime_binding_fails():
    builder = _builder()
    resolver = next(
        node for node in ast.walk(builder)
        if isinstance(node, ast.FunctionDef) and node.name == "resolve_owner_loop"
    )
    source = ast.unparse(resolver)
    assert "prior_ledger" in source
    assert "prior_usage_tracker" in source
    assert "approval_service.execution_ledger = prior_ledger" in source
    assert "adapter.set_usage_tracker(prior_usage_tracker)" in source
    assert "yuki_cleanup_failures" in source


def test_owner_loop_and_tracker_caches_are_published_after_binding_succeeds():
    builder = _builder()
    resolver = next(
        node for node in ast.walk(builder)
        if isinstance(node, ast.FunctionDef) and node.name == "resolve_owner_loop"
    )
    source = ast.unparse(resolver)
    assert source.index("wire_execution_ledger(loop)") < source.index("owner_loop_scopes[loop] = owner_id")
    assert source.index("adapter.set_usage_tracker(tracker)") < source.index("owner_usage_trackers[owner_id] = tracker")
    assert "new_tracker" in source


def test_api_runtime_exposes_explicit_host_safe_provider_ownership():
    import ast
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath("api/runtime.py").read_text(encoding="utf-8")
    module = ast.parse(source)
    builder = next(
        node for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name == "build_conversation_runtime"
    )
    defaults = dict(zip(
        [arg.arg for arg in builder.args.args[-len(builder.args.defaults):]],
        builder.args.defaults,
    ))
    assert ast.literal_eval(defaults["owns_provider_resource"]) is False
    assert "provider_resource=provider_resource" in ast.unparse(builder)
    assert "owns_provider_resource=owns_provider_resource" in ast.unparse(builder)


def test_owner_loop_resolver_contract_keeps_dynamic_loop_ownership_with_host():
    builder = _builder()
    resolver = next(
        node for node in ast.walk(builder)
        if isinstance(node, ast.FunctionDef) and node.name == "resolve_owner_loop"
    )
    source = ast.unparse(resolver)
    assert "owner_loop_resolver(owner_id)" in source
    assert ".close(" not in source
    doc = ast.get_docstring(builder)
    assert "agent_loop_for_owner" in doc
    assert "host-owned factory" in doc
    assert "owner_loop_lifecycle" in doc

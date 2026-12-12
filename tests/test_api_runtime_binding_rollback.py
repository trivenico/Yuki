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

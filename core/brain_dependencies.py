"""Read-only identity audit for the local Brain composition graph."""
from __future__ import annotations

from typing import Any


def _provider(runtime: Any, *, conversation: bool = False) -> Any:
    root = getattr(runtime, "conversations", None) if conversation else runtime
    loop = getattr(root, "agent_loop", None)
    return getattr(getattr(loop, "model", None), "provider", None)


def build_brain_dependency_audit(provider: Any, conversation_runtime: Any, task_runtime: Any) -> dict[str, Any]:
    """Verify actual object-identity edges without side effects."""
    conversation_provider = _provider(conversation_runtime, conversation=True)
    task_provider = _provider(task_runtime)
    task_loop = getattr(task_runtime, "agent_loop", None)
    protocol = getattr(task_runtime, "tool_protocol", None)
    handler = getattr(task_runtime, "agent_handler", None)
    dispatcher = getattr(task_runtime, "dispatcher", None)
    store = getattr(task_runtime, "task_store", None)
    worker = getattr(task_runtime, "worker", None)
    recovery = getattr(task_runtime, "recovery", None)
    conversation_service = getattr(conversation_runtime, "conversations", None)
    memory_factory = getattr(conversation_runtime, "memory_provider", None)
    orchestrator = getattr(task_runtime, "task_orchestrator", None)

    memory_factory_ok = memory_factory is getattr(conversation_service, "memory_for_owner", None)
    embedding_provider = getattr(memory_factory, "_embedding_provider", None)
    if embedding_provider is not None:
        memory_factory_ok = memory_factory_ok and embedding_provider is provider
    orchestrator_ok = (
        orchestrator is not None
        and getattr(handler, "_task_orchestrator", None) is orchestrator
        and getattr(handler, "_loop", None) is task_loop
        and getattr(handler, "_store", None) is store
    )

    checks = [
        ("conversation_provider", provider is not None and conversation_provider is provider,
         "Conversation model adapter shares the composition-root provider."),
        ("conversation_memory_factory", memory_factory_ok,
         "Conversation service and application runtime share the owner-memory factory; its embedding provider is shared when configured."),
        ("task_orchestrator", orchestrator_ok,
         "Task handler uses the runtime's orchestrator, agent loop, and task store."),
        ("task_provider", provider is not None and task_provider is provider,
         "Task model adapter shares the composition-root provider."),
        ("task_tool_protocol", task_loop is not None and protocol is not None
         and getattr(task_loop, "tool_protocol", None) is protocol
         and getattr(handler, "_dispatcher", None) is dispatcher
         and getattr(dispatcher, "_protocol", None) is protocol,
         "Task loop and handler share the guarded protocol and dispatcher."),
        ("task_store", store is not None and getattr(worker, "_store", None) is store
         and getattr(handler, "_store", None) is store
         and getattr(dispatcher, "_tasks", None) is store,
         "Task worker and handler share the same task store."),
        ("task_audit_recovery", recovery is not None
         and getattr(recovery, "_audit", None) is getattr(task_runtime, "audit_log", None)
         and getattr(recovery, "_ledger", None) is getattr(task_runtime, "execution_ledger", None),
         "Recovery shares the configured audit log and execution ledger."),
    ]
    rows = [
        {"key": key, "status": "connected" if ok else "disconnected", "detail": detail}
        for key, ok, detail in checks
    ]
    failures = sum(row["status"] != "connected" for row in rows)
    return {
        "status": "connected" if failures == 0 else "degraded",
        "checks": rows,
        "disconnected_count": failures,
        "side_effects": "none",
        "tool_execution": "deny_all",
    }

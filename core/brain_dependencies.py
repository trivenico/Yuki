"""Read-only identity audit for the local Brain composition graph."""
from __future__ import annotations

from typing import Any
from pathlib import Path
from collections.abc import Mapping

from core.answer_evidence import validate_answer_evidence
from providers.semantic_verifier import IndependentSemanticVerifier


def _provider(runtime: Any, *, conversation: bool = False) -> Any:
    root = getattr(runtime, "conversations", None) if conversation else runtime
    loop = getattr(root, "agent_loop", None)
    return getattr(getattr(loop, "model", None), "provider", None)


def build_brain_dependency_audit(
    provider: Any, conversation_runtime: Any, task_runtime: Any, *,
    executive_planner: Any = None, planner: Any = None,
    knowledge_indexer: Any = None, searchable_memory: Any = None,
    recovery_engine: Any = None, recovery_audit: Any = None,
    specialist_runtime: Any = None,
    require_semantic_verifier: bool = False,
) -> dict[str, Any]:
    """Verify actual object-identity edges without side effects or runtime probes."""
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
    answer_evidence_validator_ok = (
        conversation_service is not None
        and getattr(conversation_service, "answer_evidence_validator", None)
            is validate_answer_evidence
    )
    semantic_verifier = getattr(conversation_service, "semantic_verifier", None)
    verifier_provider = getattr(semantic_verifier, "provider", None)
    semantic_verifier_ok = (
        isinstance(semantic_verifier, IndependentSemanticVerifier)
        and conversation_provider is not None
        and verifier_provider is not None
        and verifier_provider is not conversation_provider
        and getattr(semantic_verifier, "identity", None)
            == IndependentSemanticVerifier.provider_identity(verifier_provider)
        and IndependentSemanticVerifier.provider_identity(verifier_provider)
            != IndependentSemanticVerifier.provider_identity(conversation_provider)
    )
    from core.semantic_verification_audit import SemanticVerificationAuditStore
    semantic_audit_store = getattr(conversation_service, "semantic_verification_audit", None)
    conversation_store = getattr(conversation_service, "store", None)
    conversation_database_path = getattr(conversation_store, "database_path", None)
    audit_database_path = getattr(semantic_audit_store, "database_path", None)
    semantic_audit_ok = (
        semantic_verifier is None and semantic_audit_store is None
        and require_semantic_verifier is False
    ) or (
        semantic_verifier is not None
        and isinstance(semantic_audit_store, SemanticVerificationAuditStore)
        and conversation_database_path is not None
        and audit_database_path is not None
        and Path(conversation_database_path).resolve() == Path(audit_database_path).resolve()
    )
    memory_factory = getattr(conversation_runtime, "memory_provider", None)
    orchestrator = getattr(task_runtime, "task_orchestrator", None)

    memory_factory_ok = (
        memory_factory is not None
        and memory_factory is getattr(conversation_service, "memory_for_owner", None)
    )
    embedding_provider = getattr(memory_factory, "_embedding_provider", None)
    if embedding_provider is not None:
        memory_factory_ok = memory_factory_ok and embedding_provider is provider
    plan_capabilities = getattr(task_runtime, "task_plan_capabilities", {})
    registered_step_ids = getattr(orchestrator, "registered_step_ids", frozenset())
    orchestrator_ok = (
        orchestrator is not None
        and getattr(handler, "_task_orchestrator", None) is orchestrator
        and getattr(handler, "_loop", None) is task_loop
        and getattr(handler, "_store", None) is store
        and getattr(orchestrator, "_store", None) is store
    )
    plan_registry_ok = (
        orchestrator is not None and isinstance(plan_capabilities, Mapping)
        and bool(registered_step_ids)
        and set(registered_step_ids) == set(plan_capabilities)
    )
    working_memory = getattr(task_runtime, "working_memory", None)
    handler_working_memory = getattr(handler, "_working_memory", None)
    working_memory_status = (
        "disabled" if working_memory is None and handler_working_memory is None
        else "connected" if working_memory is not None and handler_working_memory is working_memory
        else "disconnected"
    )
    task_recovery_ok = (
        recovery is not None
        and getattr(recovery, "_tasks", None) is store
        and getattr(recovery, "_audit", None) is getattr(task_runtime, "audit_log", None)
        and getattr(recovery, "_ledger", None) is getattr(task_runtime, "execution_ledger", None)
    )
    planner_ok = (
        executive_planner is not None and planner is not None
        and getattr(executive_planner, "planner", None) is planner
    )
    knowledge_ok = (
        knowledge_indexer is not None and searchable_memory is not None
        and getattr(knowledge_indexer, "memory", None) is searchable_memory
    )
    knowledge_chat_ok = (
        conversation_service is not None
        and getattr(conversation_service, "knowledge_indexer", None) is knowledge_indexer
        and callable(getattr(conversation_service, "knowledge_context_for_owner", None))
    )
    recovery_gate_ok = (
        recovery_engine is not None
        and callable(getattr(recovery_engine, "propose", None))
        and callable(getattr(recovery_engine, "execute_approved", None))
        and callable(getattr(recovery_engine, "_approve", None))
    )
    recovery_audit_ok = (
        recovery_audit is not None
        and callable(getattr(recovery_audit, "record", None))
        and callable(getattr(recovery_audit, "recent", None))
    )

    specialist_task_runtime = getattr(specialist_runtime, "runtime", None)
    specialist_coordinator = getattr(specialist_runtime, "coordinator", None)
    specialist_supervisor = getattr(specialist_runtime, "supervisor", None)
    specialist_worker = getattr(specialist_supervisor, "worker", None)
    specialist_store = getattr(specialist_task_runtime, "store", None)
    specialist_handlers = getattr(specialist_worker, "handlers", {})
    specialist_agents = getattr(specialist_coordinator, "agents", {})
    specialist_activation = getattr(specialist_worker, "activation_registry", None)
    specialist_manifest_store = getattr(specialist_runtime, "manifest_store", None)
    specialist_activation_bindings = getattr(specialist_activation, "handler_bindings", {})
    specialist_reviewer_policy_ok = (
        not specialist_activation_bindings
        or (
            getattr(specialist_manifest_store, "_reviewer_id", None) is not None
            and getattr(specialist_manifest_store, "_reviewer_token_digest", None) is not None
        )
    )
    specialist_activation_ok = (
        (specialist_activation is None and specialist_manifest_store is None)
        or (
            specialist_activation is not None
            and specialist_activation is getattr(specialist_runtime, "activation_registry", None)
            and specialist_manifest_store is not None
            and getattr(specialist_activation, "catalog", None) is specialist_manifest_store
            and isinstance(specialist_activation_bindings, Mapping)
            and callable(getattr(specialist_activation, "resolve", None))
            and callable(getattr(specialist_activation, "get_active", None))
        )
    )
    specialist_runtime_ok = (
        specialist_task_runtime is not None
        and specialist_coordinator is not None
        and specialist_supervisor is not None
        and specialist_worker is not None
        and getattr(specialist_coordinator, "runtime", None) is specialist_task_runtime
        and getattr(specialist_supervisor, "runtime", None) is specialist_task_runtime
        and getattr(specialist_worker, "runtime", None) is specialist_task_runtime
        and getattr(specialist_runtime, "operator_actor_id", None)
            != getattr(specialist_worker, "service_actor_id", None)
        and callable(getattr(specialist_task_runtime, "authorize", None))
    )
    specialist_registry_ok = (
        specialist_runtime_ok
        and specialist_activation_ok
        and isinstance(specialist_handlers, Mapping)
        and isinstance(specialist_agents, Mapping)
        and bool(specialist_agents)
        and set(specialist_agents) == (set(specialist_handlers) | set(specialist_activation_bindings))
        and all(
            (
                getattr(agent, "enabled", False) is False
                and (agent_id not in specialist_activation_bindings
                     or specialist_activation.resolve(agent_id=agent_id) is None)
            ) or (
                getattr(agent, "enabled", False) is True
                and (
                    specialist_activation.resolve(agent_id=agent_id) is not None
                    if agent_id in specialist_activation_bindings
                    else agent_id in specialist_handlers
                )
            )
            for agent_id, agent in specialist_agents.items()
        )
    )
    specialist_isolation_ok = (
        specialist_runtime_ok
        and specialist_store is not None
        and callable(getattr(specialist_store, "owner_digest", None))
        and callable(getattr(specialist_store, "list_for_owner", None))
        and callable(getattr(specialist_store, "get_for_owner", None))
        and callable(getattr(specialist_coordinator, "_plan_allowed", None))
        and callable(getattr(specialist_coordinator, "get_plan", None))
        and isinstance(getattr(specialist_runtime, "operator_actor_id", None), str)
        and bool(getattr(specialist_runtime, "operator_actor_id", "").strip())
        and isinstance(getattr(specialist_runtime, "approval_session_id", None), str)
        and bool(getattr(specialist_runtime, "approval_session_id", "").strip())
    )
    specialist_health_router = getattr(specialist_coordinator, "_health_router", None)
    specialist_agent_health = getattr(specialist_runtime, "health", None)
    specialist_provider_health = getattr(specialist_runtime, "provider_health", None)
    specialist_provider_mapping = getattr(specialist_runtime, "provider_by_agent", {})
    specialist_health_routing_enabled = (
        getattr(specialist_runtime, "health_aware_routing", False) is True
    )
    specialist_health_routing_ok = (
        not specialist_health_routing_enabled
        or (
            specialist_runtime_ok
            and specialist_health_router is not None
            and getattr(specialist_health_router, "coordinator", None) is specialist_coordinator
            and getattr(specialist_health_router, "agent_health", None) is specialist_agent_health
            and getattr(specialist_health_router, "provider_health", None) is specialist_provider_health
            and getattr(specialist_health_router, "provider_by_agent", None) == specialist_provider_mapping
            and isinstance(specialist_provider_mapping, Mapping)
            and set(specialist_provider_mapping)
                == (set(specialist_handlers) | set(specialist_activation_bindings))
        )
    )
    specialist_cancellation_recovery_ok = (
        specialist_runtime_ok
        and callable(getattr(specialist_task_runtime, "get_by_idempotency_key", None))
        and callable(getattr(specialist_store, "get_by_idempotency_key_for_owner", None))
        and callable(getattr(specialist_coordinator, "cancel_plan", None))
        and callable(getattr(specialist_coordinator, "_set_subtask", None))
    )

    checks = [
        ("semantic_claim_verification", semantic_verifier_ok,
         "An explicitly injected verifier is called after citation-integrity checks and before answer persistence; its report is schema- and evidence-reference-validated."),
        ("semantic_verification_audit", semantic_audit_ok,
         "Configured semantic-verification attempts write privacy-minimized, owner-scoped outcome metadata to the durable SQLite audit ledger; audit write failures fail the answer closed."),
        ("answer_evidence_validation", answer_evidence_validator_ok,
         "Conversation responses use the deterministic structured-evidence citation integrity validator before persistence or streaming."),
        ("conversation_provider", provider is not None and conversation_provider is provider,
         "Conversation model adapter shares the composition-root provider."),
        ("conversation_memory_factory", memory_factory_ok,
         "Conversation service and application runtime share the owner-memory factory; its embedding provider is shared when configured."),
        ("task_orchestrator", orchestrator_ok,
         "Task handler and orchestrator share the runtime's agent loop and durable task store."),
        ("task_plan_registry", plan_registry_ok,
         "Persisted task-plan steps are restricted to the exact trusted handler/capability registry."),
        ("task_working_memory", working_memory_status == "connected",
         "Task handler shares the runtime's process-local working-memory instance; absent memory is intentionally disabled."),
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
         "Task worker, handler, dispatcher, and recovery service share the same task store."),
        ("task_audit_recovery", task_recovery_ok,
         "Task recovery shares the runtime task store, audit log, and execution ledger."),
        ("executive_planner", planner_ok,
         "Executive planner delegates to the planner composed by the CLI root."),
        ("knowledge_memory", knowledge_ok,
         "Knowledge indexer writes to the same searchable-memory instance exposed by the CLI."),
        ("workspace_knowledge_chat", knowledge_chat_ok,
         "Ordinary Brain chat retrieves page-cited workspace documents through the exact composed indexer and owner-scoped provider."),
        ("recovery_approval_gate", recovery_gate_ok,
         "Recovery engine exposes proposal and execution entry points with a configured approval callback."),
        ("recovery_audit_sink", recovery_audit_ok,
         "CLI recovery audit sink exposes durable record and read operations; it is recorded by the host after recovery."),
        ("specialist_runtime_identity", specialist_runtime_ok,
         "Specialist coordinator, supervisor, worker, and task runtime share the same runtime; operator and worker principals are distinct."),
        ("specialist_activation_registry", specialist_activation_ok,
         "Local worker and Brain composition share the versioned manifest store and the host-owned activation registry."),
        ("specialist_reviewer_authorization", specialist_reviewer_policy_ok,
         "Dynamic specialist manifest review and revocation are authenticated inside the manifest store; configured host bindings require a reviewer policy."),
        ("specialist_handler_registry", specialist_registry_ok,
         "Coordinator entries resolve only to built-in handlers or currently active reviewed manifests with trusted host bindings; disabled dynamic entries have no active pin."),
        ("specialist_owner_session_boundary", specialist_isolation_ok,
         "Specialist task and plan APIs expose owner-scoped persistence checks and the local approval session boundary."),
        ("specialist_health_routing", specialist_health_routing_ok,
         "When enabled, specialist dispatch uses the runtime's exact worker-health, provider-health, and per-agent provider identity stores."),
        ("specialist_cancellation_recovery", specialist_cancellation_recovery_ok,
         "Specialist cancellation can recover exact owner-scoped idempotent enqueues and apply monotonic coordinator projection updates."),
    ]
    rows = [
        {
            "key": key,
            "status": (
                working_memory_status if key == "task_working_memory"
                else "disconnected" if key == "semantic_claim_verification" and require_semantic_verifier and not semantic_verifier_ok
                else "disabled" if key == "semantic_claim_verification" and not semantic_verifier_ok
                else "disconnected" if key == "semantic_verification_audit" and require_semantic_verifier and not semantic_audit_ok
                else "disabled" if key == "specialist_health_routing" and not specialist_health_routing_enabled
                else "connected" if ok else "disconnected"
            ),
            "detail": detail,
        }
        for key, ok, detail in checks
    ]
    failures = sum(row["status"] == "disconnected" for row in rows)
    return {
        "status": "connected" if failures == 0 else "degraded",
        "checks": rows,
        "disconnected_count": failures,
        "side_effects": "none",
        "tool_execution": "deny_all",
    }

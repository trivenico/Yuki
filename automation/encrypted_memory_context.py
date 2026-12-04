"""Trusted adapter from tenant task execution to encrypted working memory.

The builder captures an exact owner and store. Task payloads may provide only
the bounded retrieval query; they cannot select memory scope or actor identity.
"""
from __future__ import annotations

from automation.encrypted_tenant_agent_memory import EncryptedTenantAgentMemoryStore
from automation.task_ownership import TaskOwnerContext
from automation.task_runtime import TaskRecord
from automation.tenant_task_runtime import TenantTaskRuntime


def build_encrypted_memory_context_factory(
    store: EncryptedTenantAgentMemoryStore,
    *,
    owner: TaskOwnerContext,
    max_chars: int = 6_000,
    limit: int = 8,
):
    """Build the optional TaskAgentHandler callback using trusted host bindings."""
    if type(store) is not EncryptedTenantAgentMemoryStore:
        raise TypeError("an exact EncryptedTenantAgentMemoryStore is required")
    if type(owner) is not TaskOwnerContext or store.owner is not owner:
        raise TypeError("store and factory must share the exact trusted owner context")
    if type(max_chars) is not int or not 256 <= max_chars <= 6_000:
        raise ValueError("max_chars must be between 256 and 6000")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("limit must be between 1 and 20")

    def memory_context(task: TaskRecord, runtime: TenantTaskRuntime, service_actor_id: str) -> str:
        if type(task) is not TaskRecord or not isinstance(runtime, TenantTaskRuntime):
            raise TypeError("authoritative task and tenant task runtime are required")
        if runtime.owner_context is not owner or runtime.bound_task_id != task.task_id:
            raise PermissionError("memory context runtime owner or task binding mismatch")
        if not isinstance(service_actor_id, str) or not service_actor_id.strip():
            raise ValueError("service actor ID is required")
        if not isinstance(task.steps, list) or len(task.steps) != 1:
            raise ValueError("memory context requires exactly one supported task step")
        step = task.steps[0]
        if not isinstance(step, dict) or step.get("action") != "emit":
            raise ValueError("memory context task step is unsupported")
        query = step.get("argument")
        if not isinstance(query, str) or not query.strip() or len(query) > 2_000:
            raise ValueError("task objective must be bounded text for memory retrieval")
        return store.build_context(
            actor_id=service_actor_id,
            query=query,
            limit=limit,
            max_chars=max_chars,
            task_id=task.task_id,
        )

    return memory_context



def build_encrypted_memory_task_agent_handler(
    *,
    provider,
    store: EncryptedTenantAgentMemoryStore,
    owner: TaskOwnerContext,
    harness_factory,
    toolbox_factory,
    tool_definitions,
    system_text: str | None = None,
    max_chars: int = 6_000,
    limit: int = 8,
):
    """Compose TaskAgentHandler with tenant-bound encrypted memory and cleanup.

    This factory deliberately requires the store's automatic cleanup handler to
    target a queue bound to the exact same owner context. It does not construct
    providers, vault credentials, tools, or task permissions.
    """
    from automation.encrypted_memory_key_cleanup import EncryptedMemoryKeyCleanupQueue
    from automation.task_agent_handler import TaskAgentHandler

    if type(store) is not EncryptedTenantAgentMemoryStore:
        raise TypeError("an exact encrypted memory store is required")
    if type(owner) is not TaskOwnerContext or store.owner is not owner:
        raise TypeError("store and factory must share the exact trusted owner context")
    cleanup_handler = store.cleanup_incident_handler
    cleanup_queue = getattr(cleanup_handler, "queue", None)
    if (
        cleanup_handler is None
        or type(cleanup_queue) is not EncryptedMemoryKeyCleanupQueue
        or cleanup_queue.owner is not owner
    ):
        raise ValueError("encrypted memory store must have an owner-bound durable cleanup queue")
    memory_factory = build_encrypted_memory_context_factory(
        store, owner=owner, max_chars=max_chars, limit=limit
    )
    kwargs = {
        "provider": provider,
        "harness_factory": harness_factory,
        "toolbox_factory": toolbox_factory,
        "tool_definitions": tool_definitions,
        "memory_context_factory": memory_factory,
    }
    if system_text is not None:
        kwargs["system_text"] = system_text
    return TaskAgentHandler(**kwargs)

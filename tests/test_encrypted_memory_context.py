from __future__ import annotations

from datetime import datetime, timezone

import pytest

from automation.encrypted_memory_context import build_encrypted_memory_context_factory
from automation.encrypted_tenant_agent_memory import EncryptedTenantAgentMemoryStore
from automation.task_ownership import TaskOwnerContext
from automation.task_runtime import TaskRecord
from automation.tenant_task_runtime import TenantTaskRuntime


class FakeEnvelopeKeyService:
    def __init__(self):
        self.keys = {}

    def encrypt(self, *, record_id, plaintext, aad):
        key_ref = "key-" + record_id
        key = record_id.encode("ascii")
        self.keys[key_ref] = key
        return bytes(value ^ key[i % len(key)] for i, value in enumerate(plaintext)), key_ref

    def decrypt(self, *, key_ref, ciphertext, aad):
        key = self.keys[key_ref]
        return bytes(value ^ key[i % len(key)] for i, value in enumerate(ciphertext))

    def destroy(self, *, key_ref):
        self.keys.pop(key_ref, None)


def _task(task_id="task-1"):
    now = datetime.now(timezone.utc).isoformat()
    return TaskRecord(
        task_id=task_id, name="research", state="running",
        steps=[{"action": "emit", "argument": "deployment integration evidence"}],
        result=None, error_code=None, version=1, attempts=1,
        created_at=now, updated_at=now, lease_owner="worker",
        lease_expires_at=now,
    )


def test_adapter_binds_owner_task_actor_and_encrypted_retrieval(tmp_path):
    owner = TaskOwnerContext("tenant-a", "owner-a")
    store = EncryptedTenantAgentMemoryStore(
        tmp_path / "memory.sqlite", key_service=FakeEnvelopeKeyService(),
        authorize=lambda actor, action, resource: (
            (actor == "writer" and action == "memory:append" and resource == "task-1")
            or (actor == "worker-service" and action == "memory:read" and resource == "task-1")
        ), owner=owner,
    )
    store.append_event(
        actor_id="writer", task_id="task-1", event_type="note",
        content="deployment integration evidence is ready",
    )
    runtime = object.__new__(TenantTaskRuntime)
    runtime._owner = owner
    runtime._task_id = "task-1"
    callback = build_encrypted_memory_context_factory(store, owner=owner)
    context = callback(_task(), runtime, "worker-service")
    assert "deployment integration evidence is ready" in context
    assert "untrusted_evidence" in context


def test_adapter_rejects_owner_or_task_scope_mismatch(tmp_path):
    owner = TaskOwnerContext("tenant-a", "owner-a")
    other = TaskOwnerContext("tenant-a", "owner-a")
    store = EncryptedTenantAgentMemoryStore(
        tmp_path / "memory.sqlite", key_service=FakeEnvelopeKeyService(),
        authorize=lambda *args: True, owner=owner,
    )
    with pytest.raises(TypeError, match="exact trusted owner"):
        build_encrypted_memory_context_factory(store, owner=other)
    callback = build_encrypted_memory_context_factory(store, owner=owner)
    runtime = object.__new__(TenantTaskRuntime)
    runtime._owner = owner
    runtime._task_id = "different-task"
    with pytest.raises(PermissionError, match="binding mismatch"):
        callback(_task(), runtime, "worker-service")


def test_adapter_rejects_oversized_or_unsupported_task_query(tmp_path):
    owner = TaskOwnerContext("tenant-a", "owner-a")
    store = EncryptedTenantAgentMemoryStore(
        tmp_path / "memory.sqlite", key_service=FakeEnvelopeKeyService(),
        authorize=lambda *args: True, owner=owner,
    )
    callback = build_encrypted_memory_context_factory(store, owner=owner)
    runtime = object.__new__(TenantTaskRuntime)
    runtime._owner = owner
    runtime._task_id = "task-1"
    task = _task()
    task.steps[0]["argument"] = "x" * 2_001
    with pytest.raises(ValueError, match="bounded text"):
        callback(task, runtime, "worker-service")
    task.steps[0]["action"] = "shell"
    with pytest.raises(ValueError, match="unsupported"):
        callback(task, runtime, "worker-service")

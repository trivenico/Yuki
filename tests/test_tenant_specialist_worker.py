"""Integration tests for tenant-scoped specialist task execution."""
from __future__ import annotations

import tempfile
import time
import unittest

import pytest
from pathlib import Path

from automation.task_ownership import TaskOwnerContext
from automation.specialist_worker_factory import (
    build_tenant_specialist_worker,
    build_tenant_encrypted_memory_agent_worker,
)
from automation.tenant_specialist_worker import TenantSpecialistTaskWorker
from automation.tenant_workflow_store import TenantWorkflowRunStore
from automation.encrypted_memory_key_cleanup import (
    EncryptedMemoryKeyCleanupQueue, build_cleanup_incident_handler,
)
from automation.encrypted_tenant_agent_memory import EncryptedTenantAgentMemoryStore
from automation.task_agent_handler import TaskAgentHandler
from automation.workflow_store import WorkflowRunStore


class TenantSpecialistWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.legacy = WorkflowRunStore(str(Path(self.temp.name) / "tasks.sqlite3"))
        self.store = TenantWorkflowRunStore(self.legacy)
        self.owner = TaskOwnerContext("tenant-a", "principal-a")
        self.other = TaskOwnerContext("tenant-b", "principal-b")
        self.authorize = lambda actor, action, task: actor == "worker-service" and action in {
            "task:read", "task:complete", "task:fail", "task:progress",
            "task:artifact", "task:lease:renew",
        }

    def tearDown(self):
        self.temp.cleanup()

    def enqueue(self, owner, key, workflow="agent-research-job"):
        return self.store.create(
            owner=owner,
            idempotency_key=key,
            workflow_name=workflow,
            definition=[{
                "name": "report", "action": "emit",
                "argument": "research this", "requires_approval": False,
            }],
        )

    def worker(self, owner=None, handlers=None):
        return TenantSpecialistTaskWorker(
            self.store,
            owner=owner or self.owner,
            worker_id="worker-a",
            service_actor_id="worker-service",
            authorize=self.authorize,
            handlers=handlers or {"research": lambda text: "evidence-based result"},
        )

    def test_factory_rejects_untrusted_owner_shape_before_provider_setup(self):
        with self.assertRaises(TypeError):
            build_tenant_specialist_worker(
                store=self.store, owner={"tenant_id": "tenant-a"},
                worker_id="worker-a", service_actor_id="worker-service",
                authorize=self.authorize, provider_manager=None,
                agent_roles={"research": "research"},
            )

    def test_executes_only_owned_task_and_completes_with_receipt(self):
        created = self.enqueue(self.owner, "tenant-a-job")
        foreign = self.enqueue(self.other, "tenant-b-job")
        result = self.worker().run_once()
        self.assertEqual(result.task_id, created.run.run_id)
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(result.lease_owner, None)
        self.assertIsNone(self.store.get(owner=self.other, run_id=created.run.run_id))
        self.assertEqual(
            self.store.get(owner=self.other, run_id=foreign.run.run_id).run.state,
            "queued",
        )
        events = self.store.events(owner=self.owner, run_id=created.run.run_id)
        self.assertEqual(events[-1].kind, "task.completed")
        # The legacy global worker cannot claim either tenant-owned task.
        self.assertIsNone(self.legacy.claim_next(worker_id="legacy-worker"))

    def test_explicit_task_aware_handler_receives_tenant_bound_runtime(self):
        created = self.enqueue(self.owner, "task-aware-handler")
        observed = {}

        class TaskAwareHandler:
            def run_task(self, *, task, runtime, service_actor_id, worker_id):
                observed["task_id"] = task.task_id
                observed["runtime_owner"] = runtime._owner
                observed["runtime_task_id"] = runtime._task_id
                observed["service_actor_id"] = service_actor_id
                observed["worker_id"] = worker_id
                return "agent loop result"

        result = self.worker(handlers={"research": TaskAwareHandler()}).run_once()
        self.assertEqual(result.task_id, created.run.run_id)
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(observed["task_id"], created.run.run_id)
        self.assertEqual(observed["runtime_owner"], self.owner)
        self.assertEqual(observed["runtime_task_id"], created.run.run_id)
        self.assertEqual(observed["service_actor_id"], "worker-service")
        self.assertEqual(observed["worker_id"], "worker-a")

    def test_real_task_agent_handler_runs_through_tenant_worker_and_persists_result(self):
        from automation.task_agent_handler import TaskAgentHandler
        from automation.specialist_worker_factory import build_tenant_task_agent_worker
        from core.task_harness import TaskBudget, TaskHarness
        from core.task_toolbox import TaskToolboxSession, ToolboxRegistry

        created = self.enqueue(self.owner, "real-agent-loop-in-worker")

        class Provider:
            def generate_chat(self, *, messages, tools, tool_choice):
                return {"text": "integrated agent result", "tool_calls": {"tool_calls": []}}

        class DenyAll:
            def authorize_tool(self, name):
                return False

        def make_harness(task):
            return TaskHarness(
                task_id=task.task_id,
                goal="research this",
                domain="research",
                base_harness_id="integration-test-v1",
                component_refs=(),
                tool_scope=(),
                verifier_ids=("result_check",),
                budget=TaskBudget(
                    max_model_turns=2,
                    max_tool_calls=1,
                    max_duration_seconds=10,
                ),
            )

        def make_toolbox(harness, runtime, guard):
            return TaskToolboxSession(
                harness,
                ToolboxRegistry([]),
                trusted_policy=DenyAll(),
                invocation_guard=guard,
            )

        agent = TaskAgentHandler(
            provider=Provider(),
            harness_factory=make_harness,
            toolbox_factory=make_toolbox,
            tool_definitions=(),
        )
        worker = build_tenant_task_agent_worker(
            store=self.store,
            owner=self.owner,
            worker_id="worker-agent-loop",
            service_actor_id="worker-service",
            authorize=self.authorize,
            task_agent_handlers={"research": agent},
        )
        result = worker.run_once()
        self.assertEqual(result.task_id, created.run.run_id)
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(result.result["output"], "integrated agent result")
        self.assertEqual(result.result["specialist"], "research")
        events = self.store.events(owner=self.owner, run_id=created.run.run_id)
        self.assertEqual(events[-1].kind, "task.completed")
        self.assertIsNone(self.store.get(owner=self.other, run_id=created.run.run_id))

    def test_task_aware_handler_cancellation_returns_cancelled_receipt(self):
        created = self.enqueue(self.owner, "task-aware-cancel")

        class CancellingTaskHandler:
            def run_task(self, *, task, runtime, service_actor_id, worker_id):
                current = runtime.get(actor_id=service_actor_id, task_id=task.task_id)
                self_outer.store.cancel(
                    owner=self_outer.owner, run_id=task.task_id,
                    actor_id=self_outer.owner.owner_principal_id,
                    expected_version=current.version,
                )
                raise RuntimeError("agent loop observed cancellation")

        self_outer = self
        result = self.worker(handlers={"research": CancellingTaskHandler()}).run_once()
        self.assertEqual(result.task_id, created.run.run_id)
        self.assertEqual(result.state, "cancelled")

    def test_approval_required_task_is_not_claimed_until_approved(self):
        created = self.store.create(
            owner=self.owner, idempotency_key="approval-required",
            workflow_name="agent-research-job",
            definition=[{
                "name": "report", "action": "emit", "argument": "private",
                "requires_approval": True,
            }],
        )
        self.assertIsNone(self.worker().run_once())
        approved = self.store.approve(
            owner=self.owner, run_id=created.run.run_id,
            actor_id=self.owner.owner_principal_id, session_id="owner-session",
            expected_version=created.run.version,
        )
        result = self.worker().run_once()
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(result.task_id, approved.run.run_id)

    def test_cancellation_during_handler_prevents_completion(self):
        created = self.enqueue(self.owner, "cancel-during-handler")
        def cancel_during_run(_):
            current = self.store.get(owner=self.owner, run_id=created.run.run_id)
            self.store.cancel(
                owner=self.owner, run_id=created.run.run_id,
                actor_id=self.owner.owner_principal_id,
                expected_version=current.run.version,
            )
            return "late result must not be committed"
        result = self.worker(handlers={"research": cancel_during_run}).run_once()
        self.assertEqual(result.state, "cancelled")
        events = self.store.events(owner=self.owner, run_id=created.run.run_id)
        self.assertEqual(events[-1].kind, "task.cancelled")
        self.assertNotIn("task.completed", [event.kind for event in events])

    def test_heartbeat_keeps_long_running_handler_lease_alive(self):
        created = self.enqueue(self.owner, "long-running-handler")
        def slow_handler(_):
            time.sleep(1.25)
            return "completed after original lease window"
        worker = TenantSpecialistTaskWorker(
            self.store, owner=self.owner, worker_id="worker-a",
            service_actor_id="worker-service", authorize=self.authorize,
            handlers={"research": slow_handler}, lease_seconds=1,
        )
        result = worker.run_once()
        self.assertEqual(result.task_id, created.run.run_id)
        self.assertEqual(result.state, "succeeded")
        events = self.store.events(owner=self.owner, run_id=created.run.run_id)
        self.assertEqual(events[-1].kind, "task.completed")

    def test_heartbeat_authorization_loss_prevents_terminal_mutation(self):
        created = self.enqueue(self.owner, "heartbeat-auth-loss")
        def authorize(actor, action, task):
            if actor != "worker-service" or task != created.run.run_id:
                return False
            return action in {"task:read", "task:complete", "task:fail"}

        def slow_handler(_):
            time.sleep(1.25)
            return "must not be committed after lease renewal denial"

        worker = TenantSpecialistTaskWorker(
            self.store, owner=self.owner, worker_id="worker-a",
            service_actor_id="worker-service", authorize=authorize,
            handlers={"research": slow_handler}, lease_seconds=1,
        )
        with self.assertRaisesRegex(RuntimeError, "heartbeat was lost"):
            worker.run_once()
        current = self.store.get(owner=self.owner, run_id=created.run.run_id)
        self.assertEqual(current.run.state, "running")
        self.assertEqual(current.run.lease_owner, "worker-a")
        events = self.store.events(owner=self.owner, run_id=created.run.run_id)
        self.assertNotIn("task.completed", [event.kind for event in events])
        self.assertNotIn("task.failed", [event.kind for event in events])

    def test_handler_failure_is_redacted_and_scoped(self):
        created = self.enqueue(self.owner, "handler-failure")
        def fail(_):
            raise RuntimeError("secret prompt and provider token")
        result = self.worker(handlers={"research": fail}).run_once()
        self.assertEqual(result.state, "failed")
        self.assertEqual(result.error_code, "specialist_handler_failed")
        events = self.store.events(owner=self.owner, run_id=created.run.run_id)
        self.assertEqual(events[-1].kind, "task.failed")
        self.assertNotIn("secret", str(events[-1].payload))


if __name__ == "__main__":
    unittest.main()



class _MemoryVault:
    def encrypt(self, *, record_id, plaintext, aad):
        return plaintext, "key-" + record_id

    def decrypt(self, *, key_ref, ciphertext, aad):
        return ciphertext

    def destroy(self, *, key_ref):
        return None


class _ChatProvider:
    def __init__(self):
        self.received = []

    def generate_chat(self, *, messages, tools, tool_choice):
        self.received.append((messages, tools, tool_choice))
        return {"text": "result", "tool_calls": {"tool_calls": []}}


def test_tenant_worker_factory_registers_encrypted_memory_agent(tmp_path):
    legacy = WorkflowRunStore(str(tmp_path / "tasks.sqlite3"))
    store = TenantWorkflowRunStore(legacy)
    owner = TaskOwnerContext("tenant-a", "principal-a")
    queue = EncryptedMemoryKeyCleanupQueue(
        tmp_path / "cleanup.sqlite", owner=owner, authorize=lambda *args: True,
    )
    memory = EncryptedTenantAgentMemoryStore(
        tmp_path / "memory.sqlite", key_service=_MemoryVault(),
        authorize=lambda *args: True, owner=owner,
        cleanup_incident_handler=build_cleanup_incident_handler(
            queue=queue, actor_id="cleanup-service",
        ),
    )
    worker = build_tenant_encrypted_memory_agent_worker(
        store=store, owner=owner, worker_id="worker-a",
        service_actor_id="worker-service", authorize=lambda *args: True,
        agent_id="research", provider=_ChatProvider(),
        encrypted_memory_store=memory,
        harness_factory=lambda task: None,
        toolbox_factory=lambda harness, runtime, guard: None,
        tool_definitions=(),
    )
    assert worker.owner is owner
    assert "research" in worker.handlers
    assert isinstance(worker.handlers["research"], TaskAgentHandler)


def test_tenant_worker_factory_rejects_memory_without_cleanup_queue(tmp_path):
    legacy = WorkflowRunStore(str(tmp_path / "tasks.sqlite3"))
    store = TenantWorkflowRunStore(legacy)
    owner = TaskOwnerContext("tenant-a", "principal-a")
    memory = EncryptedTenantAgentMemoryStore(
        tmp_path / "memory.sqlite", key_service=_MemoryVault(),
        authorize=lambda *args: True, owner=owner,
    )
    with pytest.raises(ValueError, match="durable cleanup queue"):
        build_tenant_encrypted_memory_agent_worker(
            store=store, owner=owner, worker_id="worker-a",
            service_actor_id="worker-service", authorize=lambda *args: True,
            agent_id="research", provider=_ChatProvider(),
            encrypted_memory_store=memory,
            harness_factory=lambda task: None,
            toolbox_factory=lambda harness, runtime, guard: None,
            tool_definitions=(),
        )



class _NoToolsPolicy:
    def authorize_tool(self, name):
        return False


def test_encrypted_memory_agent_executes_through_real_tenant_worker_claim(tmp_path):
    legacy = WorkflowRunStore(str(tmp_path / "tasks.sqlite3"))
    store = TenantWorkflowRunStore(legacy)
    owner = TaskOwnerContext("tenant-a", "principal-a")
    created = store.create(
        owner=owner,
        idempotency_key="integrated-memory-worker",
        workflow_name="agent-research-job",
        definition=[{
            "name": "report", "action": "emit",
            "argument": "Research the assigned topic", "requires_approval": False,
        }],
    )
    queue = EncryptedMemoryKeyCleanupQueue(
        tmp_path / "cleanup.sqlite", owner=owner, authorize=lambda *args: True,
    )
    memory = EncryptedTenantAgentMemoryStore(
        tmp_path / "memory.sqlite", key_service=_MemoryVault(),
        authorize=lambda *args: True, owner=owner,
        cleanup_incident_handler=build_cleanup_incident_handler(
            queue=queue, actor_id="cleanup-service",
        ),
    )
    # Seed task-local memory so the recall assertion proves actual retrieval,
    # not merely that the adapter prepends a static warning.
    memory.append_event(
        actor_id="worker-service",
        task_id=created.run.run_id,
        event_type="note",
        content="Previous research note: the assigned topic needs source checking.",
    )
    provider = _ChatProvider()
    worker = build_tenant_encrypted_memory_agent_worker(
        store=store, owner=owner, worker_id="worker-a",
        service_actor_id="worker-service", authorize=lambda *args: True,
        agent_id="research", provider=provider,
        encrypted_memory_store=memory,
        harness_factory=lambda task: TaskHarness(
            task_id=task.task_id,
            goal="Research the assigned topic",
            domain="research",
            base_harness_id="trusted-research-v1",
            component_refs=(),
            tool_scope=(),
            verifier_ids=("result_check",),
            budget=TaskBudget(max_model_turns=2, max_tool_calls=2, max_duration_seconds=10),
        ),
        toolbox_factory=lambda harness, runtime, guard: TaskToolboxSession(
            harness, ToolboxRegistry([]), trusted_policy=_NoToolsPolicy(),
            invocation_guard=guard,
        ),
        tool_definitions=(),
    )
    result = worker.run_once()
    assert result is not None
    assert result.state == "succeeded"
    assert result.result["output"] == "result"
    assert provider.received
    assert "Research the assigned topic" in provider.received[0][0][-1]["content"]
    assert "untrusted retrieved memory evidence" in provider.received[0][0][-1]["content"]
    assert "Previous research note" in provider.received[0][0][-1]["content"]
    assert store.get(owner=owner, run_id=created.run.run_id).run.state == "succeeded"

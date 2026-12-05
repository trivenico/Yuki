import sqlite3
import tempfile
import unittest
from contextlib import closing
from threading import Barrier, Event, Lock, Thread
from pathlib import Path

from automation.agent_coordinator import (
    SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec,
)
from automation.specialist_worker import (
    SpecialistTaskWorker, build_provider_specialist_handlers, build_handlers_from_provider_manager,
)
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore


class FakeProvider:
    def __init__(self, output="draft output", available=True):
        self.output = output
        self.available = available
        self.prompts = []

    def is_available(self):
        return self.available

    def generate(self, prompt):
        self.prompts.append(prompt)
        return self.output


class SpecialistWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = str(Path(self.tmp.name) / "yuki.sqlite3")
        self.store = WorkflowRunStore(db)
        grants = {"task:create", "task:read", "task:progress", "task:artifact",
                  "task:complete", "task:fail", "task:cancel", "task:lease:renew"}
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, _task: actor in {"alice", "worker-service"} and action in grants,
        )
        self.coordinator = SpecialistAgentCoordinator(
            self.runtime, db,
            [SpecialistAgent("code-review", "Code review", frozenset({"coding"}), "emit")],
            authorize=lambda actor, action, _plan: actor == "alice" and action in {
                "agent:plan", "agent:dispatch", "agent:read"
            },
        )

    def create_task(self, *, approval=False):
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="worker-task-" + str(approval),
            subtasks=[SubtaskSpec("implement", "Propose a safe patch", ("coding",),
                                  requires_approval=approval)],
        )
        plan = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        return plan.subtasks[0].task_id

    def worker(self, handlers, **kwargs):
        return SpecialistTaskWorker(
            self.runtime, worker_id="worker-a", service_actor_id="worker-service",
            handlers=handlers, claim_allowed=lambda: True, **kwargs,
        )

    def test_worker_is_disabled_by_default_without_host_execution_permit(self):
        task_id = self.create_task()
        worker = SpecialistTaskWorker(
            self.runtime, worker_id="disabled-worker",
            service_actor_id="worker-service",
            handlers={"code-review": lambda _: "must not run"},
        )
        self.assertIsNone(worker.run_once())
        self.assertEqual(self.store.get(task_id).state, "queued")

    def test_health_snapshot_distinguishes_disabled_and_permitted_worker(self):
        disabled = SpecialistTaskWorker(
            self.runtime, worker_id="disabled-worker",
            service_actor_id="worker-service",
            handlers={"code-review": lambda _: "unused"},
        )
        snapshot = disabled.health_snapshot()
        self.assertEqual(snapshot.status, "disabled")
        self.assertFalse(snapshot.execution_permit_configured)
        self.assertEqual(snapshot.active_handler_count, 0)
        enabled = self.worker({"code-review": lambda _: "unused"})
        snapshot = enabled.health_snapshot()
        self.assertEqual(snapshot.status, "idle")
        self.assertTrue(snapshot.execution_permit_configured)
        self.assertEqual(snapshot.handler_count, 1)
        self.assertIsNone(snapshot.last_heartbeat_at)

    def test_health_snapshot_reports_active_handler_and_clears_after_completion(self):
        task_id = self.create_task()
        started = Event()
        release = Event()
        worker = self.worker({
            "code-review": lambda _: (started.set(), release.wait(timeout=3), "done")[-1],
        })
        results = []
        thread = Thread(target=lambda: results.append(worker.run_once()))
        thread.start()
        self.assertTrue(started.wait(timeout=3))
        active = worker.health_snapshot()
        self.assertEqual(active.status, "busy")
        self.assertEqual(active.active_handler_count, 1)
        self.assertEqual(active.worker_id, "worker-a")
        release.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        idle = worker.health_snapshot()
        self.assertEqual(idle.status, "idle")
        self.assertEqual(idle.active_handler_count, 0)
        self.assertEqual(results[0].task_id, task_id)

    def test_registered_handler_executes_and_persists_bounded_result(self):
        task_id = self.create_task()
        result = self.worker({"code-review": lambda text: "reviewed: " + text}).run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(result.result["specialist"], "code-review")
        self.assertEqual(result.result["output"], "reviewed: Propose a safe patch")
        self.assertEqual(result.result["execution"], "text-only")
        self.assertEqual(self.runtime.events(actor_id="worker-service", task_id=task_id)[-1].kind,
                         "task.completed")

    def test_slow_handler_renews_lease_without_invalidating_completion(self):
        import time
        task_id = self.create_task()
        observed_versions = []
        def slow_handler(_):
            observed_versions.append(self.store.get(task_id).version)
            time.sleep(2.5)
            observed_versions.append(self.store.get(task_id).version)
            return "slow result"
        worker = self.worker(
            {"code-review": slow_handler},
            lease_seconds=2,
            heartbeat_interval_seconds=1,
        )
        result = worker.run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "succeeded")
        # Heartbeats extend lease metadata only; they must not mutate the
        # task state version while the handler is running. Completion may
        # advance the version through the normal state transition.
        self.assertEqual(observed_versions[1], observed_versions[0])
        self.assertGreater(result.version, observed_versions[1])

    def test_cooperative_shutdown_stops_cancellable_handler_and_fails_task(self):
        from threading import Event, Thread
        task_id = self.create_task()
        started = Event()
        result = []
        def handler(_request, token):
            started.set()
            token.wait(timeout=5)
            self.assertTrue(token.is_cancelled)
            return "must not be accepted"
        worker = self.worker(
            {"code-review": handler}, cancellable_handlers=("code-review",),
        )
        thread = Thread(target=lambda: result.append(worker.run_once()))
        thread.start()
        self.assertTrue(started.wait(timeout=3))
        worker.request_shutdown()
        self.assertEqual(worker.health_snapshot().status, "stopping")
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].task_id, task_id)
        self.assertEqual(result[0].state, "failed")
        self.assertEqual(result[0].error_code, "worker_shutdown")
        self.assertIsNone(worker.run_once())

    def test_health_snapshot_marks_lease_loss_unhealthy(self):
        import time
        task_id = self.create_task()
        started = Event()
        release = Event()
        original = self.runtime.heartbeat_lease
        self.runtime.heartbeat_lease = lambda **kwargs: (_ for _ in ()).throw(RuntimeError("private detail"))
        worker = self.worker(
            {"code-review": lambda _: (started.set(), release.wait(timeout=4), "late")[-1]},
            lease_seconds=2, heartbeat_interval_seconds=1,
        )
        results = []
        thread = Thread(target=lambda: results.append(worker.run_once()))
        thread.start()
        self.assertTrue(started.wait(timeout=3))
        deadline = __import__("time").monotonic() + 3
        while worker.health_snapshot().status != "unhealthy" and __import__("time").monotonic() < deadline:
            time.sleep(0.02)
        snapshot = worker.health_snapshot()
        self.assertEqual(snapshot.status, "unhealthy")
        self.assertEqual(snapshot.last_error, "lease_lost")
        self.assertNotIn("private detail", str(snapshot))
        release.set()
        thread.join(timeout=5)
        self.runtime.heartbeat_lease = original
        self.assertFalse(thread.is_alive())
        self.assertEqual(results[0].task_id, task_id)

    def test_lease_heartbeat_loss_emits_content_free_worker_event(self):
        import time
        task_id = self.create_task()
        started = Event()
        release = Event()
        events = []
        self.runtime.heartbeat_lease = lambda **kwargs: (_ for _ in ()).throw(
            RuntimeError("private provider and task details")
        )
        worker = self.worker(
            {"code-review": lambda _: (started.set(), release.wait(timeout=4), "late")[-1]},
            lease_seconds=2, heartbeat_interval_seconds=1,
            on_lease_heartbeat_lost=lambda worker_id: events.append({
                "worker_id": worker_id, "kind": "lease_heartbeat_lost",
                "metadata": {"error_code": "lease_lost"},
            }),
        )
        results = []
        thread = Thread(target=lambda: results.append(worker.run_once()))
        thread.start()
        self.assertTrue(started.wait(timeout=3))
        deadline = time.monotonic() + 3
        while not events and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(events, [{
            "worker_id": "worker-a", "kind": "lease_heartbeat_lost",
            "metadata": {"error_code": "lease_lost"},
        }])
        release.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results[0].task_id, task_id)
        self.assertEqual(results[0].state, "failed")
        self.assertEqual(results[0].error_code, "worker_lease_lost")
        self.assertNotIn(task_id, str(events))
        self.assertNotIn("private provider", str(events))

    def test_heartbeat_journal_failure_does_not_change_lease_loss_outcome(self):
        import time
        task_id = self.create_task()
        started = Event()
        release = Event()
        self.runtime.heartbeat_lease = lambda **kwargs: (_ for _ in ()).throw(
            RuntimeError("private heartbeat failure")
        )
        def broken_journal(_worker_id):
            raise OSError("private database failure")
        worker = self.worker(
            {"code-review": lambda _: (started.set(), release.wait(timeout=4), "late")[-1]},
            lease_seconds=2, heartbeat_interval_seconds=1,
            on_lease_heartbeat_lost=broken_journal,
        )
        results = []
        thread = Thread(target=lambda: results.append(worker.run_once()))
        thread.start()
        self.assertTrue(started.wait(timeout=3))
        deadline = time.monotonic() + 3
        while not worker._health_state.get("telemetry_degraded") and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertTrue(worker._health_state.get("telemetry_degraded"))
        self.assertTrue(worker.health_snapshot().telemetry_degraded)
        release.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results[0].task_id, task_id)
        self.assertEqual(results[0].state, "failed")
        self.assertEqual(results[0].error_code, "worker_lease_lost")

    def test_non_cancellable_handler_remains_backward_compatible(self):
        task_id = self.create_task()
        result = self.worker({"code-review": lambda _: "ordinary result"}).run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "succeeded")

    def test_shutdown_wait_reports_non_cooperative_handler_timeout(self):
        from threading import Event, Thread
        task_id = self.create_task()
        started = Event()
        release = Event()
        results = []
        def blocking_handler(_):
            started.set()
            release.wait(timeout=5)
            return "finished"
        worker = self.worker({"code-review": blocking_handler})
        thread = Thread(target=lambda: results.append(worker.run_once()))
        thread.start()
        self.assertTrue(started.wait(timeout=3))
        self.assertFalse(worker.shutdown(timeout=0.01))
        release.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results[0].task_id, task_id)
        self.assertTrue(worker.wait_for_idle(timeout=0.1))
        self.assertIsNone(worker.run_once())

    def test_unapproved_task_is_not_claimed(self):
        task_id = self.create_task(approval=True)
        self.assertIsNone(self.worker({"code-review": lambda _: "should not run"}).run_once())
        self.assertEqual(self.store.get(task_id).state, "queued")

    def test_approved_task_can_execute(self):
        task_id = self.create_task(approval=True)
        queued = self.store.get(task_id)
        self.store.approve(task_id, actor_id="reviewer", session_id="secure-session",
                           expected_version=queued.version)
        result = self.worker({"code-review": lambda _: "approved result"}).run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "succeeded")

    def test_signed_delegation_is_verified_before_handler_execution(self):
        task_id = self.create_task()
        order = []
        worker = self.worker(
            {"code-review": lambda _: order.append("handler") or "reviewed"},
            verify_delegation=lambda task, agent: order.append(
                ("verify", task.run_id, agent)
            ),
            require_signed_delegation=False,
        )
        result = worker.run_once()
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(order[0], ("verify", task_id, "code-review"))
        self.assertEqual(order[1], "handler")

    def test_invalid_signed_delegation_fails_without_running_handler(self):
        task_id = self.create_task()
        invoked = []
        def reject(_task, _agent):
            raise ValueError("invalid signature")
        result = self.worker(
            {"code-review": lambda _: invoked.append(True) or "must not run"},
            verify_delegation=reject,
            require_signed_delegation=False,
        ).run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "failed")
        self.assertEqual(result.error_code, "delegation_verification_failed")
        self.assertEqual(invoked, [])

    def test_signed_delegation_worker_completes_durable_execution_receipt(self):
        from datetime import datetime, timedelta, timezone
        import hashlib
        import json
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from automation.signed_delegation import (
            DelegationExecutionReceiptStore, DelegationReplayStore,
            Ed25519DelegationSigner, SignedDelegationStore,
            build_worker_delegation_verifier,
        )
        private_key = Ed25519PrivateKey.generate()
        now = datetime.now(timezone.utc)
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="signed-worker-lifecycle",
            name="agent-code-review-task",
            steps=[{"name":"review","action":"emit","argument":"Review this","requires_approval":False}],
        )
        payload = json.dumps(
            task.steps, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
        signer = Ed25519DelegationSigner(
            issuer_id="jarvis", key_id="jarvis-test-v1", private_key=private_key,
        )
        envelope = signer.issue(
            recipient_id="code-review", owner_id="alice", task_id=task.task_id,
            action_id="emit", permission_scope=("task:execute",),
            payload=payload, idempotency_key="signed-worker-lifecycle",
            audience="yuki-specialist-worker", ttl=timedelta(minutes=5), now=now,
        )
        envelope_store = SignedDelegationStore(str(Path(self.tmp.name) / "envelopes.sqlite3"))
        envelope_store.put(envelope, created_at=now)
        shared_journal = self.store.database_path
        receipts = DelegationExecutionReceiptStore(shared_journal)
        class IdentityRegistry:
            def resolve_active_public_key(self, owner_id, issuer_id, key_id):
                if (owner_id, issuer_id, key_id) != ("alice", "jarvis", "jarvis-test-v1"):
                    raise KeyError("unknown identity")
                return private_key.public_key()
        verifier = build_worker_delegation_verifier(
            envelope_store=envelope_store, identity_registry=IdentityRegistry(),
            replay_store=DelegationReplayStore(shared_journal),
            owner_for_task=lambda task_id: "alice",
            permission_scope_for_task=lambda task_id: ("task:execute",),
            execution_receipts=receipts, clock=lambda: now,
        )
        result = self.worker(
            {"code-review": lambda _: "reviewed"},
            verify_delegation=verifier, require_signed_delegation=True,
            execution_receipts=receipts,
        ).run_once()
        self.assertEqual(result.state, "succeeded")
        receipt = receipts.get(owner_id="alice", task_id=task.task_id)
        self.assertEqual(receipt["state"], "completed")
        self.assertEqual(receipt["worker_id"], "worker-a")
        with closing(sqlite3.connect(shared_journal)) as db:
            nonce_count = db.execute(
                "SELECT COUNT(*) FROM delegation_nonces WHERE task_id=?",
                (task.task_id,),
            ).fetchone()[0]
            receipt_count = db.execute(
                "SELECT COUNT(*) FROM delegation_execution_receipts WHERE owner_id=? AND task_id=?",
                ("alice", task.task_id),
            ).fetchone()[0]
        self.assertEqual(nonce_count, 1)
        self.assertEqual(receipt_count, 1)
        self.assertEqual(receipt["result_sha256"], hashlib.sha256(
            json.dumps(result.result, sort_keys=True, separators=(",", ":"),
                       ensure_ascii=False, allow_nan=False).encode("utf-8")
        ).hexdigest())

    def test_signed_delegation_worker_fails_and_finalizes_receipt(self):
        from datetime import datetime, timedelta, timezone
        import hashlib
        import json
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from automation.signed_delegation import (
            DelegationExecutionReceiptStore, DelegationReplayStore,
            Ed25519DelegationSigner, SignedDelegationStore,
            build_worker_delegation_verifier,
        )
        private_key = Ed25519PrivateKey.generate()
        now = datetime.now(timezone.utc)
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="signed-worker-failure",
            name="agent-code-review-task",
            steps=[{"name":"review","action":"emit","argument":"Review this","requires_approval":False}],
        )
        # Workflow IDs must satisfy the signed-delegation identifier contract.
        self.assertRegex(task.task_id, r"^[A-Za-z0-9][A-Za-z0-9_.:@/-]{0,127}$")
        payload = json.dumps(
            task.steps, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
        signer = Ed25519DelegationSigner(
            issuer_id="jarvis", key_id="jarvis-test-v1", private_key=private_key,
        )
        envelope = signer.issue(
            recipient_id="code-review", owner_id="alice", task_id=task.task_id,
            action_id="emit", permission_scope=("task:execute",),
            payload=payload, idempotency_key="signed-worker-failure",
            audience="yuki-specialist-worker", ttl=timedelta(minutes=5), now=now,
        )
        envelope_store = SignedDelegationStore(str(Path(self.tmp.name) / "envelopes.sqlite3"))
        envelope_store.put(envelope, created_at=now)
        shared_journal = self.store.database_path
        receipts = DelegationExecutionReceiptStore(shared_journal)
        class IdentityRegistry:
            def resolve_active_public_key(self, owner_id, issuer_id, key_id):
                if (owner_id, issuer_id, key_id) != ("alice", "jarvis", "jarvis-test-v1"):
                    raise KeyError("unknown identity")
                return private_key.public_key()
        verifier = build_worker_delegation_verifier(
            envelope_store=envelope_store, identity_registry=IdentityRegistry(),
            replay_store=DelegationReplayStore(shared_journal),
            owner_for_task=lambda task_id: "alice",
            permission_scope_for_task=lambda task_id: ("task:execute",),
            execution_receipts=receipts, clock=lambda: now,
        )
        result = self.worker(
            {"code-review": lambda _: (_ for _ in ()).throw(RuntimeError("provider secret"))},
            verify_delegation=verifier, require_signed_delegation=True,
            execution_receipts=receipts,
        ).run_once()
        self.assertEqual(result.state, "failed")
        receipt = receipts.get(owner_id="alice", task_id=task.task_id)
        self.assertEqual(receipt["state"], "failed")
        self.assertEqual(receipt["worker_id"], "worker-a")
        with closing(sqlite3.connect(shared_journal)) as db:
            nonce_count = db.execute(
                "SELECT COUNT(*) FROM delegation_nonces WHERE task_id=?",
                (task.task_id,),
            ).fetchone()[0]
            receipt_count = db.execute(
                "SELECT COUNT(*) FROM delegation_execution_receipts WHERE owner_id=? AND task_id=?",
                ("alice", task.task_id),
            ).fetchone()[0]
        self.assertEqual(nonce_count, 1)
        self.assertEqual(receipt_count, 1)
        self.assertEqual(receipt["error_code"], "specialist_handler_failed")

    def test_signed_delegation_mode_requires_a_verifier(self):
        with self.assertRaisesRegex(ValueError, "signed_delegation_verifier_required"):
            self.worker(
                {"code-review": lambda _: "must not run"},
                require_signed_delegation=True,
            )

    def test_cancellation_during_handler_prevents_late_completion(self):
        task_id = self.create_task()
        started = Event()
        release = Event()
        outcome = {}

        def slow_handler(_argument):
            started.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test handler timed out")
            return "late provider response"

        worker = self.worker({"code-review": slow_handler})
        thread = Thread(target=lambda: outcome.setdefault("result", worker.run_once()))
        thread.start()
        self.assertTrue(started.wait(timeout=5), "worker did not start handler")
        running = self.store.get(task_id)
        cancelled = self.runtime.cancel(
            actor_id="alice", task_id=task_id, expected_version=running.version,
        )
        self.assertEqual(cancelled.state, "cancelled")
        release.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive(), "worker did not exit after handler returned")
        self.assertEqual(outcome["result"].state, "cancelled")
        self.assertEqual(self.store.get(task_id).state, "cancelled")
        events = self.runtime.events(actor_id="worker-service", task_id=task_id)
        self.assertEqual(events[-1].kind, "task.cancelled")

    def test_handler_failure_is_redacted_and_terminal(self):
        task_id = self.create_task()
        result = self.worker({
            "code-review": lambda _: (_ for _ in ()).throw(RuntimeError("secret prompt and token")),
        }).run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "failed")
        self.assertEqual(result.error_code, "specialist_handler_failed")
        self.assertNotIn("secret", str(result.result))
        self.assertEqual(self.runtime.events(actor_id="worker-service", task_id=task_id)[-1].kind,
                         "task.failed")

    def test_provider_handlers_are_bounded_and_role_specific(self):
        provider = FakeProvider(output="x" * 20_000)
        handlers = build_provider_specialist_handlers(provider)
        self.assertEqual(set(handlers), {"research", "coding", "testing", "reporting", "security", "architecture", "evaluation", "proposal_security", "proposal_architecture", "proposal_testing", "proposal_evaluation"})
        result = handlers["coding"]("Review this change")
        self.assertEqual(len(result), 12_000)
        self.assertIn("Do not claim files were changed", provider.prompts[0])
        with self.assertRaises(ValueError):
            handlers["research"]("x" * 2_001)

    def test_hybrid_specialists_use_only_explicit_cloud_task_allowlist(self):
        from providers.hybrid import HybridProvider
        local = FakeProvider(output="local result")
        cloud = FakeProvider(output="cloud result")
        hybrid = HybridProvider(local, cloud, cloud_tasks=("research",))
        handlers = build_provider_specialist_handlers(hybrid)

        self.assertEqual(handlers["research"]("Research this"), "cloud result")
        self.assertEqual(handlers["coding"]("Review this"), "local result")
        self.assertEqual(len(cloud.prompts), 1)
        self.assertEqual(len(local.prompts), 1)

    def test_provider_unavailable_fails_closed(self):
        handlers = build_provider_specialist_handlers(FakeProvider(available=False))
        with self.assertRaises(RuntimeError):
            handlers["reporting"]("Summarize the supplied facts")

    def test_selected_provider_manager_is_wired_to_registered_agent_roles(self):
        class Manager:
            def create_selected_adapter(self):
                return FakeProvider(output="provider result")

        handlers = build_handlers_from_provider_manager(
            Manager(), {"code-review": "coding", "qa-check": "testing"}
        )
        self.assertEqual(set(handlers), {"code-review", "qa-check"})
        self.assertEqual(handlers["code-review"]("Review this patch"), "provider result")

    def test_provider_preferences_route_each_specialist_independently(self):
        class RoutedManager:
            def __init__(self):
                self.calls = []
                self.selected = FakeProvider(output="selected")
                self.cloud = FakeProvider(output="cloud-routed")
            def create_selected_adapter(self):
                return self.selected
            def create_routed_adapter(self, *, required, preference, allow_cloud):
                self.calls.append((required, preference, allow_cloud))
                return self.cloud

        manager = RoutedManager()
        handlers = build_handlers_from_provider_manager(
            manager,
            {"local-review": "coding", "cloud-research": "research"},
            provider_preferences={"cloud-research": ("openai", "gemini")},
            allow_cloud=True,
        )
        self.assertEqual(handlers["local-review"]("Review this"), "selected")
        self.assertEqual(handlers["cloud-research"]("Research this"), "cloud-routed")
        self.assertEqual(manager.calls, [(("text",), ("openai", "gemini"), True)])

    def test_provider_preference_failures_never_fall_back_to_selected_provider(self):
        class RoutedManager:
            def __init__(self):
                self.selected = FakeProvider(output="must-not-be-used")
            def create_selected_adapter(self):
                return self.selected
            def create_routed_adapter(self, **kwargs):
                raise RuntimeError("no eligible route")

        manager = RoutedManager()
        with self.assertRaisesRegex(RuntimeError, "no eligible route"):
            build_handlers_from_provider_manager(
                manager, {"research-agent": "research"},
                provider_preferences={"research-agent": ("openai",)},
                allow_cloud=True,
            )
        with self.assertRaises(ValueError):
            build_handlers_from_provider_manager(
                manager, {"research-agent": "research"},
                provider_preferences={"research-agent": ["openai"]},
            )

    def test_provider_manager_role_map_fails_closed(self):
        class MissingManager:
            pass

        with self.assertRaises(TypeError):
            build_handlers_from_provider_manager(MissingManager(), {"agent": "coding"})
        class EmptyManager:
            def create_selected_adapter(self):
                return None
        with self.assertRaises(RuntimeError):
            build_handlers_from_provider_manager(EmptyManager(), {"agent": "coding"})
        with self.assertRaises(ValueError):
            build_handlers_from_provider_manager(object(), {"agent": "shell"})

    def test_parallel_worker_pool_executes_independent_tasks_concurrently(self):
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="parallel-plan",
            subtasks=[
                SubtaskSpec("first", "First independent review", ("coding",), requires_approval=False),
                SubtaskSpec("second", "Second independent review", ("coding",), requires_approval=False),
            ],
        )
        plan = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        self.assertEqual(len([s for s in plan.subtasks if s.task_id]), 2)

        rendezvous = Barrier(2, timeout=5)
        active_lock = Lock()
        active = 0
        peak_active = 0

        def handler(argument):
            nonlocal active, peak_active
            with active_lock:
                active += 1
                peak_active = max(peak_active, active)
            try:
                rendezvous.wait()
                return "completed: " + argument
            finally:
                with active_lock:
                    active -= 1

        results = self.worker({"code-review": handler}).run_concurrently(max_workers=2, max_tasks=2)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(result.state == "succeeded" for result in results))
        self.assertEqual(peak_active, 2)

    def test_parallel_worker_pool_respects_task_budget_and_argument_bounds(self):
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="parallel-budget-plan",
            subtasks=[
                SubtaskSpec("one", "First task", ("coding",), requires_approval=False),
                SubtaskSpec("two", "Second task", ("coding",), requires_approval=False),
                SubtaskSpec("three", "Third task", ("coding",), requires_approval=False),
            ],
        )
        plan = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        results = self.worker({"code-review": lambda text: "ok " + text}).run_concurrently(
            max_workers=2, max_tasks=2,
        )
        self.assertEqual(len(results), 2)
        self.assertEqual(sum(s.state == "queued" for s in self.store.list_runs()), 1)
        with self.assertRaises(ValueError):
            self.worker({"code-review": lambda _: "ok"}).run_concurrently(max_workers=17)
        with self.assertRaises(ValueError):
            self.worker({"code-review": lambda _: "ok"}).run_concurrently(max_tasks=101)

    def test_invalid_handler_registry_rejected(self):
        with self.assertRaises(ValueError):
            self.worker({})
        with self.assertRaises(ValueError):
            self.worker({"not valid": lambda _: "no"})


if __name__ == "__main__":
    unittest.main()

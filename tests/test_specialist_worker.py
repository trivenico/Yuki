import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from threading import Barrier, Event, Lock, Thread, enumerate as enumerate_threads
from pathlib import Path

from automation.agent_coordinator import (
    SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec,
)
from automation.agent_catalog import AgentManifestStore
from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.specialist_worker import (
    SpecialistTaskWorker, build_provider_specialist_handlers, build_handlers_from_provider_manager,
)
from automation.provider_health import ProviderHealthStore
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
            worker_service_actor_ids=("worker-service",),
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
        owner_id_provider = kwargs.pop("owner_id_provider", lambda: "alice")
        return SpecialistTaskWorker(
            self.runtime, worker_id="worker-a",
            service_actor_id="worker-service",
            handlers=handlers,
            owner_id_provider=owner_id_provider,
            **kwargs,
        )

    def test_worker_requires_an_authenticated_owner_identity_provider(self):
        with self.assertRaises(TypeError):
            SpecialistTaskWorker(
                self.runtime, worker_id="missing-owner",
                service_actor_id="worker-service",
                handlers={"code-review": lambda _: "must not run"},
            )

    def test_registered_handler_executes_and_persists_bounded_result(self):
        task_id = self.create_task()
        result = self.worker({"code-review": lambda text: "reviewed: " + text}).run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(result.result["specialist"], "code-review")
        self.assertEqual(result.result["output"], "reviewed: Propose a safe patch")
        self.assertEqual(result.result["execution"], "text-only")
        self.assertFalse(any(
            thread.name == "yuki-task-lease-renewal" and thread.is_alive()
            for thread in enumerate_threads()
        ))
        self.assertEqual(self.runtime.events(actor_id="worker-service", task_id=task_id)[-1].kind,
                         "task.completed")

    def test_activation_registry_gates_execution_and_selects_trusted_handler(self):
        task_id = self.create_task()
        catalog = AgentManifestStore(str(Path(self.tmp.name) / "catalog.sqlite"))
        submitted = catalog.submit(owner_id="owner", manifest={
            "agent_id": "code-review", "name": "Code review", "version": "1.0.0",
            "capabilities": ["coding"], "action": "emit", "permissions": [],
        })
        approved = catalog.review(
            reviewer_id="admin", agent_id="code-review", version="1.0.0",
            expected_digest=submitted["digest"], approve=True,
        )
        activations = AgentActivationRegistry(
            str(Path(self.tmp.name) / "activations.sqlite"), catalog,
            {"code-review": TrustedHandlerBinding(
                lambda _: "host-approved-handler", frozenset({"coding"}), frozenset(),
            )},
        )
        inactive = self.worker(
            {"code-review": lambda _: "must-not-run"}, activation_registry=activations,
        ).run_once()
        self.assertEqual(inactive.state, "failed")
        self.assertEqual(inactive.error_code, "agent_activation_required")
        self.assertEqual(self.store.get(task_id).state, "failed")

        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="worker-task-activation-enabled",
            subtasks=[SubtaskSpec(
                "implement", "Propose an approved patch", ("coding",),
                requires_approval=False,
            )],
        )
        plan = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        task_id = plan.subtasks[0].task_id
        activations.activate(
            actor_id="admin", agent_id="code-review", version="1.0.0",
            expected_digest=approved["digest"], expected_active_version=None
        )
        active = self.worker(
            {"code-review": lambda _: "untrusted-worker-override"},
            activation_registry=activations,
        ).run_once()
        self.assertEqual(active.task_id, task_id)
        self.assertEqual(active.state, "succeeded")
        self.assertEqual(active.result["output"], "host-approved-handler")

    def test_deactivated_specialist_cannot_execute_with_stale_worker_instance(self):
        task_id = self.create_task()
        catalog = AgentManifestStore(str(Path(self.tmp.name) / "revocation-catalog.sqlite"))
        submitted = catalog.submit(owner_id="owner", manifest={
            "agent_id": "code-review", "name": "Code review", "version": "1.0.0",
            "capabilities": ["coding"], "action": "emit", "permissions": [],
        })
        approved = catalog.review(
            reviewer_id="admin", agent_id="code-review", version="1.0.0",
            expected_digest=submitted["digest"], approve=True,
        )
        executions = []
        activations = AgentActivationRegistry(
            str(Path(self.tmp.name) / "revocation-activations.sqlite"), catalog,
            {"code-review": TrustedHandlerBinding(
                lambda request: executions.append(request) or "trusted output",
                frozenset({"coding"}), frozenset(),
            )},
        )
        activations.activate(
            actor_id="admin", agent_id="code-review", version="1.0.0",
            expected_digest=approved["digest"], expected_active_version=None,
        )
        worker = self.worker(
            {"code-review": lambda _: "untrusted fallback"},
            activation_registry=activations,
        )
        activations.deactivate(
            actor_id="admin", agent_id="code-review",
            expected_version="1.0.0", expected_digest=approved["digest"],
        )

        result = worker.run_once()

        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "failed")
        self.assertEqual(result.error_code, "agent_activation_required")
        self.assertEqual(executions, [])
        self.assertIsNone(result.result)

    def test_provider_manager_closes_partial_adapters_when_handler_build_fails(self):
        class ClosableProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.close_calls = 0

            def close(self):
                self.close_calls += 1

        provider = ClosableProvider()

        class FailingProviderManager:
            def __init__(self):
                self.calls = 0

            def create_selected_adapter(self):
                return provider

            def create_routed_adapter(self, **_kwargs):
                self.calls += 1
                if self.calls == 1:
                    return provider
                raise RuntimeError("second provider route failed")

        manager = FailingProviderManager()
        with self.assertRaisesRegex(RuntimeError, "second provider route failed"):
            build_handlers_from_provider_manager(
                manager,
                {"first": "coding", "second": "testing"},
                provider_preferences={
                    "first": ("local-a",),
                    "second": ("local-b",),
                },
            )
        self.assertEqual(provider.close_calls, 1)

    def test_worker_does_not_claim_unowned_legacy_workflow(self):
        legacy = self.store.create(
            idempotency_key="legacy-unowned-specialist",
            workflow_name="agent-code-review-legacy",
            definition=[{
                "name": "review", "action": "emit",
                "argument": "legacy request", "requires_approval": False,
            }],
        )
        self.assertIsNone(self.worker({"code-review": lambda _: "must not run"}).run_once())
        self.assertEqual(self.store.get(legacy.run_id).state, "queued")
        self.assertIsNone(self.store.get(legacy.run_id).owner_id)

    def test_owner_scoped_worker_does_not_claim_another_users_task(self):
        alice_task = self.store.create(
            idempotency_key="owner-scope-alice", workflow_name="agent-code-review",
            definition=[{
                "name": "review", "action": "emit", "argument": "alice task",
                "requires_approval": False,
            }], owner_id="alice",
        )
        bob_task = self.store.create(
            idempotency_key="owner-scope-bob", workflow_name="agent-code-review",
            definition=[{
                "name": "review", "action": "emit", "argument": "bob task",
                "requires_approval": False,
            }], owner_id="bob",
        )
        worker = self.worker(
            {"code-review": lambda request: "processed: " + request},
            owner_id_provider=lambda: "alice",
        )

        result = worker.run_once()

        self.assertEqual(result.task_id, alice_task.run_id)
        self.assertEqual(self.store.get(alice_task.run_id).state, "succeeded")
        self.assertEqual(self.store.get(bob_task.run_id).state, "queued")

    def test_unapproved_task_is_not_claimed(self):
        task_id = self.create_task(approval=True)
        self.assertIsNone(self.worker({"code-review": lambda _: "should not run"}).run_once())
        self.assertEqual(self.store.get(task_id).state, "queued")

    def test_worker_revalidates_approval_after_claim_before_handler(self):
        task_id = self.create_task(approval=True)
        queued = self.store.get(task_id)
        self.store.approve(
            task_id, actor_id="alice", session_id="session-that-will-be-revoked",
            expected_version=queued.version,
        )
        self.runtime.approval_session_validator = lambda _digest: True
        self.runtime.approval_execution_authorizer = lambda *_args: False
        executions = []
        result = self.worker({
            "code-review": lambda text: executions.append(text) or "must not execute",
        }).run_once()

        self.assertTrue(self.runtime.approval_session_validator("a" * 64))
        self.assertEqual(executions, [])
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "cancelled")
        self.assertEqual(result.error_code, "approval_session_revoked")
        self.assertEqual(
            self.runtime.events(actor_id="worker-service", task_id=task_id)[-1].kind,
            "task.cancelled",
        )

    def test_worker_does_not_claim_already_revoked_approval(self):
        task_id = self.create_task(approval=True)
        queued = self.store.get(task_id)
        self.store.approve(
            task_id, actor_id="alice", session_id="already-revoked-session",
            expected_version=queued.version,
        )
        self.runtime.approval_session_validator = lambda _digest: False
        executions = []

        result = self.worker({
            "code-review": lambda text: executions.append(text) or "must not execute",
        }).run_once()

        self.assertIsNone(result)
        self.assertEqual(executions, [])
        self.assertEqual(self.store.get(task_id).state, "queued")

    def test_approved_task_can_execute(self):
        self.runtime.approval_session_validator = lambda _digest: True
        self.runtime.approval_execution_authorizer = lambda *_args: True
        task_id = self.create_task(approval=True)
        queued = self.store.get(task_id)
        # Approval must be performed by the task owner; the worker's
        # execution authorizer is an additional fence, not an owner override.
        self.store.approve(task_id, actor_id="alice", session_id="secure-session",
                           expected_version=queued.version)
        result = self.worker({"code-review": lambda _: "approved result"}).run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "succeeded")

    def test_long_handler_renews_lease_and_completes(self):
        import time
        task_id = self.create_task()
        worker = SpecialistTaskWorker(
            self.runtime, worker_id="long-worker", service_actor_id="worker-service", owner_id_provider=lambda: "alice",
            handlers={"code-review": lambda _: (time.sleep(2.2) or "finished")},
            lease_seconds=2, lease_renew_interval=0.3,
        )

        result = worker.run_once()

        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "succeeded")
        self.assertGreater(result.version, 2)

    def test_expiry_recovery_wins_race_against_blocked_specialist_handler(self):
        task_id = self.create_task()
        started = Event()
        release = Event()
        outcome = {}

        def slow_handler(_argument):
            started.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test handler timed out")
            return "must not be committed after recovery"

        worker = SpecialistTaskWorker(
            self.runtime, worker_id="recovery-race-worker",
            service_actor_id="worker-service", owner_id_provider=lambda: "alice",
            handlers={"code-review": slow_handler},
            lease_seconds=2, lease_renew_interval=0.2,
        )

        def run_worker():
            try:
                outcome["result"] = worker.run_once()
            except Exception as exc:
                outcome["error"] = exc

        thread = Thread(target=run_worker)
        thread.start()
        self.assertTrue(started.wait(timeout=5), "worker did not start handler")
        expired_at = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        # sqlite3.Connection's context manager commits/rolls back but does
        # not close the handle. Close explicitly so Windows can remove the
        # TemporaryDirectory database after this race test completes.
        db = sqlite3.connect(self.store.database_path)
        try:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                (expired_at, task_id),
            )
            db.commit()
        finally:
            db.close()

        recovered = self.store.recover_expired_with_events(
            actor_id="worker-service", limit=10,
        )
        self.assertEqual([item.run_id for item in recovered], [task_id])
        self.assertEqual(self.store.get(task_id).state, "interrupted")

        release.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive(), "stale specialist handler did not exit")
        self.assertIn("error", outcome)
        self.assertNotIn("result", outcome)
        final = self.store.get(task_id)
        self.assertEqual(final.state, "interrupted")
        self.assertIsNone(final.result)
        self.assertIsNone(final.lease_owner)

    def test_worker_lease_configuration_is_bounded(self):
        with self.assertRaises(ValueError):
            SpecialistTaskWorker(
                self.runtime, worker_id="worker", service_actor_id="worker-service", owner_id_provider=lambda: "alice",
                handlers={"code-review": lambda _: "ok"}, lease_seconds=1,
            )
        with self.assertRaises(ValueError):
            SpecialistTaskWorker(
                self.runtime, worker_id="worker", service_actor_id="worker-service", owner_id_provider=lambda: "alice",
                handlers={"code-review": lambda _: "ok"},
                lease_seconds=10, lease_renew_interval=5,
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

    def test_blocked_lease_renewal_has_bounded_shutdown_and_cannot_complete(self):
        import time

        attempted = Event()
        release = Event()
        renewal_finished = Event()
        original_renew = self.runtime.renew_lease

        def blocked_renewal(**kwargs):
            attempted.set()
            try:
                release.wait(timeout=5)
                return original_renew(**kwargs)
            finally:
                renewal_finished.set()

        self.runtime.renew_lease = blocked_renewal
        try:
            worker = SpecialistTaskWorker(
                self.runtime, worker_id="blocked-renewal-worker",
                service_actor_id="worker-service", owner_id_provider=lambda: "alice",
                handlers={"code-review": lambda _: (attempted.wait(timeout=5) or "finished")},
                lease_seconds=2, lease_renew_interval=0.05,
                heartbeat_join_timeout=0.1,
            )
            task_id = self.create_task()
            started = time.monotonic()
            with self.assertRaisesRegex(RuntimeError, "lease renewal"):
                worker.run_once()
            self.assertLess(time.monotonic() - started, 1.0)
            current = self.store.get(task_id)
            self.assertEqual(current.state, "running")
            self.assertEqual(current.lease_owner, "blocked-renewal-worker")
        finally:
            release.set()
            # The production timeout intentionally does not kill a Python
            # thread blocked in storage. Let the test double finish before
            # TemporaryDirectory tears down its SQLite database (Windows
            # refuses to unlink an open database file).
            if not renewal_finished.wait(timeout=2):
                self.fail("blocked renewal thread did not exit after release")
            self.runtime.renew_lease = original_renew

    def test_lease_renewal_error_does_not_mark_owned_task_failed(self):
        attempted = Event()
        original_renew = self.runtime.renew_lease

        def unavailable_renewal(**kwargs):
            attempted.set()
            raise RuntimeError("temporary workflow store outage: secret=do-not-leak")

        self.runtime.renew_lease = unavailable_renewal
        try:
            worker = SpecialistTaskWorker(
                self.runtime, worker_id="renewal-outage-worker",
                service_actor_id="worker-service", owner_id_provider=lambda: "alice",
                handlers={"code-review": lambda _: (attempted.wait(timeout=5) or "finished")},
                lease_seconds=2, lease_renew_interval=0.05,
            )
            task_id = self.create_task()
            with self.assertRaisesRegex(RuntimeError, "lease renewal") as raised:
                worker.run_once()
            self.assertNotIn("do-not-leak", str(raised.exception))
            self.assertNotIn("temporary workflow store outage", str(raised.exception))
            current = self.store.get(task_id)
            self.assertEqual(current.state, "running")
            self.assertEqual(current.lease_owner, "renewal-outage-worker")
        finally:
            self.runtime.renew_lease = original_renew

    def test_handler_failure_is_redacted_and_terminal(self):
        task_id = self.create_task()
        result = self.worker({
            "code-review": lambda _: (_ for _ in ()).throw(RuntimeError("secret prompt and token")),
        }).run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "failed")
        self.assertEqual(result.error_code, "specialist_handler_failed")
        self.assertNotIn("secret", str(result.result))
        self.assertFalse(any(
            thread.name == "yuki-task-lease-renewal" and thread.is_alive()
            for thread in enumerate_threads()
        ))
        self.assertEqual(self.runtime.events(actor_id="worker-service", task_id=task_id)[-1].kind,
                         "task.failed")

    def test_worker_close_drains_active_handler_before_closing_provider(self):
        import time

        task_id = self.create_task()
        started = Event()
        release = Event()
        outcomes = {}

        class ClosableHandler:
            def __init__(self):
                self.close_calls = 0
            def __call__(self, _argument):
                started.set()
                if not release.wait(timeout=5):
                    raise TimeoutError("test handler timed out")
                return "late output"
            def close(self):
                self.close_calls += 1

        handler = ClosableHandler()
        worker = self.worker({"code-review": handler})

        def execute():
            try:
                outcomes["result"] = worker.run_once()
            except Exception as exc:
                outcomes["error"] = exc

        def close_worker():
            try:
                worker.close()
                outcomes["closed"] = True
            except Exception as exc:
                outcomes["close_error"] = exc

        run_thread = Thread(target=execute)
        close_thread = Thread(target=close_worker)
        run_thread.start()
        self.assertTrue(started.wait(timeout=5), "worker did not start handler")
        close_thread.start()
        try:
            deadline = time.monotonic() + 5
            while not worker.shutdown_event.is_set() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(worker.shutdown_event.is_set())
            self.assertTrue(close_thread.is_alive(), "close should wait for the active handler")
            self.assertEqual(handler.close_calls, 0)
        finally:
            release.set()
            run_thread.join(timeout=5)
            close_thread.join(timeout=5)

        self.assertFalse(run_thread.is_alive())
        self.assertFalse(close_thread.is_alive())
        self.assertTrue(outcomes.get("closed"))
        self.assertEqual(handler.close_calls, 1)
        current = self.store.get(task_id)
        self.assertEqual(current.state, "running")
        self.assertIsNone(current.result)
        self.assertRegex(str(outcomes.get("error")), "shutdown requested")

    def test_worker_close_timeout_keeps_handler_resources_open_for_retry(self):
        started = Event()
        release = Event()
        # Use a real callable object so its close callback is owned by the worker.
        class BlockingHandler:
            close_calls = 0
            def __call__(self, _argument):
                started.set()
                release.wait(timeout=5)
                return "late output"
            def close(self):
                self.close_calls += 1
        blocking = BlockingHandler()
        worker = SpecialistTaskWorker(
            self.runtime, worker_id="drain-timeout-worker",
            service_actor_id="worker-service", owner_id_provider=lambda: "alice", handlers={"code-review": blocking},
            shutdown_drain_timeout=0.05,
        )
        task_id = self.create_task()
        thread = Thread(target=lambda: self._capture_worker_outcome(worker, {}))
        thread.start()
        self.assertTrue(started.wait(timeout=5))
        try:
            with self.assertRaisesRegex(RuntimeError, "timed out"):
                worker.close()
            self.assertEqual(blocking.close_calls, 0)
        finally:
            release.set()
            thread.join(timeout=5)
        worker.close()
        self.assertEqual(blocking.close_calls, 1)
        self.assertEqual(self.store.get(task_id).state, "running")

    def test_worker_closes_owned_handler_resources_once(self):
        class ClosableProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.close_calls = 0

            def close(self):
                self.close_calls += 1

        provider = ClosableProvider()
        handlers = build_provider_specialist_handlers(provider)
        worker = self.worker({
            "research-agent": handlers["research"],
            "coding-agent": handlers["coding"],
        })
        worker.close()
        worker.close()
        self.assertEqual(provider.close_calls, 1)

    def test_worker_close_releases_audited_handler_resource(self):
        class Handler:
            def __init__(self):
                self.close_calls = 0

            def __call__(self, _request):
                return "ok"

            def close(self):
                self.close_calls += 1

        handler = Handler()
        worker = self.worker({"code-review": handler})
        worker.close()
        worker.close()
        self.assertEqual(handler.close_calls, 1)

    def test_health_wrapped_provider_handler_retains_worker_close_ownership(self):
        class ClosableProvider(FakeProvider):
            def __init__(self):
                super().__init__()
                self.close_calls = 0

            def close(self):
                self.close_calls += 1

        provider = ClosableProvider()

        class Manager:
            def create_selected_adapter(self):
                return provider

        health = ProviderHealthStore(
            str(Path(self.tmp.name) / "health-owned-provider.sqlite3")
        )
        handlers = build_handlers_from_provider_manager(
            Manager(), {"research-agent": "research"},
            provider_health_store=health,
            provider_ids={"research-agent": "local-provider"},
        )
        worker = self.worker(handlers)
        worker.close()
        worker.close()

        self.assertEqual(provider.close_calls, 1)

    def test_provider_handlers_are_bounded_and_role_specific(self):
        provider = FakeProvider(output="x" * 20_000)
        handlers = build_provider_specialist_handlers(provider)
        self.assertEqual(set(handlers), {"research", "coding", "testing", "reporting"})
        result = handlers["coding"]("Review this change")
        self.assertEqual(len(result), 12_000)
        self.assertIn("Do not claim files were changed", provider.prompts[0])
        with self.assertRaises(ValueError):
            handlers["research"]("x" * 2_001)

    def test_hybrid_specialist_handlers_keep_legacy_role_dispatch_local_only(self):
        from providers.hybrid import HybridProvider
        local = FakeProvider(output="local result")
        cloud = FakeProvider(output="cloud result")
        hybrid = HybridProvider(local, cloud, cloud_tasks=("research",))
        handlers = build_provider_specialist_handlers(hybrid)

        # The legacy generate_for compatibility API is deliberately local-only.
        # Classified cloud dispatch must use generate_classified() with an
        # authenticated principal and task-bound consent, never this handler.
        self.assertEqual(handlers["research"]("Research this"), "local result")
        self.assertEqual(cloud.prompts, [])
        self.assertEqual(handlers["coding"]("Review this"), "local result")
        self.assertEqual(len(local.prompts), 2)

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

    def test_shutdown_stops_lease_heartbeat_while_handler_remains_blocked(self):
        import time
        task_id = self.create_task()
        handler_started = Event()
        release_handler = Event()
        shutdown = Event()
        renewal_attempted = Event()
        renewals = []
        original_renew = self.runtime.renew_lease

        def tracked_renew(**kwargs):
            renewals.append(kwargs["expected_version"])
            renewal_attempted.set()
            return original_renew(**kwargs)

        self.runtime.renew_lease = tracked_renew
        def slow_handler(_argument):
            handler_started.set()
            if not release_handler.wait(timeout=5):
                raise TimeoutError("test handler timed out")
            return "late result"

        worker = SpecialistTaskWorker(
            self.runtime, worker_id="shutdown-heartbeat-worker",
            service_actor_id="worker-service", owner_id_provider=lambda: "alice", handlers={"code-review": slow_handler},
            lease_seconds=2, lease_renew_interval=0.05, shutdown_event=shutdown,
        )
        outcome = {}
        thread = Thread(target=lambda: self._capture_worker_outcome(worker, outcome))
        try:
            thread.start()
            self.assertTrue(handler_started.wait(timeout=5))
            self.assertTrue(renewal_attempted.wait(timeout=5))
            shutdown.set()
            time.sleep(0.2)
            renewal_count_after_shutdown = len(renewals)
            time.sleep(0.2)
            self.assertEqual(len(renewals), renewal_count_after_shutdown)
            self.assertTrue(thread.is_alive(), "handler should remain blocked until released")
        finally:
            release_handler.set()
            thread.join(timeout=5)
            self.runtime.renew_lease = original_renew
        self.assertFalse(thread.is_alive())
        self.assertIn("shutdown requested", str(outcome.get("error")))
        current = self.store.get(task_id)
        self.assertEqual(current.state, "running")
        self.assertEqual(current.lease_owner, "shutdown-heartbeat-worker")

    def test_close_drains_parallel_child_workers_before_closing_shared_handler(self):
        from time import sleep

        first = self.create_task()
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="parallel-close-second",
            subtasks=[SubtaskSpec(
                "implement-second", "Propose another safe patch", ("coding",),
                requires_approval=False,
            )],
        )
        plan = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        second = plan.subtasks[0].task_id
        started = Barrier(2, timeout=5)
        both_started = Event()
        release = Event()
        close_calls = []

        class BlockingHandler:
            def __call__(self, argument):
                started.wait()
                both_started.set()
                if not release.wait(timeout=5):
                    raise TimeoutError("parallel shutdown test handler timed out")
                return "completed: " + argument

            def close(self):
                close_calls.append("closed")

        handler = BlockingHandler()
        worker = SpecialistTaskWorker(
            self.runtime, worker_id="parallel-close-worker",
            service_actor_id="worker-service", owner_id_provider=lambda: "alice", handlers={"code-review": handler},
        )
        execution = {}
        execution_thread = Thread(
            target=lambda: self._capture_parallel_outcome(worker, execution),
        )
        close_outcome = {}
        close_waiting = Event()
        original_wait_until_idle = worker._execution_state.wait_until_idle

        def observe_shutdown_wait(timeout):
            close_waiting.set()
            return original_wait_until_idle(timeout)

        worker._execution_state.wait_until_idle = observe_shutdown_wait
        close_thread = Thread(
            target=lambda: self._capture_close_outcome(worker, close_outcome),
        )
        execution_thread.start()
        try:
            self.assertTrue(both_started.wait(timeout=5))
            close_thread.start()
            # Synchronize on the actual drain wait rather than thread scheduling.
            self.assertTrue(close_waiting.wait(timeout=5))
            self.assertTrue(close_thread.is_alive())
            self.assertEqual(close_calls, [])
        finally:
            release.set()
            execution_thread.join(timeout=5)
            if close_thread.ident is not None:
                close_thread.join(timeout=5)

        self.assertFalse(execution_thread.is_alive())
        self.assertFalse(close_thread.is_alive())
        self.assertNotIn("error", close_outcome)
        self.assertEqual(close_calls, ["closed"])
        for task_id in (first, second):
            current = self.store.get(task_id)
            self.assertEqual(current.state, "running")
            self.assertIsNone(current.result)
        self.assertIn("error", execution)

    @staticmethod
    def _capture_parallel_outcome(worker, outcome):
        try:
            outcome["result"] = worker.run_concurrently(max_workers=2, max_tasks=2)
        except Exception as exc:
            outcome["error"] = exc

    @staticmethod
    def _capture_close_outcome(worker, outcome):
        try:
            worker.close()
        except Exception as exc:
            outcome["error"] = exc

    @staticmethod
    def _capture_worker_outcome(worker, outcome):
        try:
            outcome["result"] = worker.run_once()
        except Exception as exc:
            outcome["error"] = exc

    def test_shutdown_signal_fences_late_handler_result_for_expiry_recovery(self):
        task_id = self.create_task()
        started = Event()
        release = Event()
        shutdown = Event()
        outcome = {}

        def slow_handler(_argument):
            started.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test handler timed out")
            return "must not be committed after shutdown"

        worker = SpecialistTaskWorker(
            self.runtime, worker_id="shutdown-worker",
            service_actor_id="worker-service", owner_id_provider=lambda: "alice", handlers={"code-review": slow_handler},
            shutdown_event=shutdown,
        )

        def execute():
            try:
                outcome["result"] = worker.run_once()
            except Exception as exc:
                outcome["error"] = exc

        thread = Thread(target=execute)
        thread.start()
        self.assertTrue(started.wait(timeout=5), "worker did not start handler")
        shutdown.set()
        release.set()
        thread.join(timeout=5)

        self.assertFalse(thread.is_alive(), "worker did not return after handler released")
        self.assertRegex(str(outcome.get("error")), "shutdown requested")
        current = self.store.get(task_id)
        self.assertEqual(current.state, "running")
        self.assertEqual(current.lease_owner, "shutdown-worker")
        self.assertIsNone(current.result)
        self.assertFalse(any(
            thread.name == "yuki-task-lease-renewal" and thread.is_alive()
            for thread in enumerate_threads()
        ))

    def test_shutdown_signal_prevents_new_task_claims(self):
        task_id = self.create_task()
        shutdown = Event()
        shutdown.set()
        worker = SpecialistTaskWorker(
            self.runtime, worker_id="stopped-worker",
            service_actor_id="worker-service", owner_id_provider=lambda: "alice", handlers={"code-review": lambda _: "no"},
            shutdown_event=shutdown,
        )
        self.assertIsNone(worker.run_once())
        self.assertEqual(self.store.get(task_id).state, "queued")

    def test_shutdown_arriving_during_claim_prevents_handler_dispatch(self):
        task_id = self.create_task()
        shutdown = Event()
        handler_calls = []
        original_claim = self.store.claim_next

        def claim_then_shutdown(**kwargs):
            claimed = original_claim(**kwargs)
            shutdown.set()
            return claimed

        self.store.claim_next = claim_then_shutdown
        worker = SpecialistTaskWorker(
            self.runtime, worker_id="claim-race-worker",
            service_actor_id="worker-service", owner_id_provider=lambda: "alice",
            handlers={"code-review": lambda argument: handler_calls.append(argument) or "must not run"},
            shutdown_event=shutdown,
        )

        self.assertIsNone(worker.run_once())
        self.assertEqual(handler_calls, [])
        current = self.store.get(task_id)
        self.assertEqual(current.state, "running")
        self.assertEqual(current.lease_owner, "claim-race-worker")
        self.assertIsNone(current.result)

    def test_parallel_worker_pool_propagates_shutdown_before_claiming(self):
        task_id = self.create_task()
        shutdown = Event()
        shutdown.set()
        worker = SpecialistTaskWorker(
            self.runtime, worker_id="stopped-pool-worker",
            service_actor_id="worker-service", owner_id_provider=lambda: "alice", handlers={"code-review": lambda _: "no"},
            shutdown_event=shutdown,
        )
        self.assertEqual(worker.run_concurrently(max_workers=2, max_tasks=2), ())
        self.assertEqual(self.store.get(task_id).state, "queued")

    def test_invalid_handler_registry_rejected(self):
        with self.assertRaises(ValueError):
            self.worker({})
        with self.assertRaises(ValueError):
            self.worker({"not valid": lambda _: "no"})


    def test_provider_health_gate_probes_and_records_success(self):
        health = ProviderHealthStore(str(Path(self.tmp.name) / "provider-health.sqlite3"))
        provider = FakeProvider(output="healthy result", available=True)

        class Manager:
            def create_selected_adapter(self):
                return provider

        handlers = build_handlers_from_provider_manager(
            Manager(), {"research-agent": "research"},
            provider_health_store=health,
            provider_ids={"research-agent": "local-provider"},
        )
        self.assertEqual(handlers["research-agent"]("research this"), "healthy result")
        self.assertTrue(health.provider_available("local-provider"))
        metrics = health.agent_metrics("research-agent")
        self.assertEqual(metrics["outcome_count"], 1)
        self.assertEqual(metrics["success_rate"], 1.0)

    def test_provider_health_gate_blocks_failed_live_probe(self):
        health = ProviderHealthStore(str(Path(self.tmp.name) / "provider-down.sqlite3"))
        provider = FakeProvider(output="must not run", available=False)

        class Manager:
            def create_selected_adapter(self):
                return provider

        handlers = build_handlers_from_provider_manager(
            Manager(), {"research-agent": "research"},
            provider_health_store=health,
            provider_ids={"research-agent": "local-provider"},
        )
        with self.assertRaisesRegex(RuntimeError, "live probe failed"):
            handlers["research-agent"]("research this")
        self.assertFalse(health.provider_available("local-provider"))
        metrics = health.agent_metrics("research-agent")
        self.assertEqual(metrics["outcome_count"], 1)
        self.assertEqual(metrics["success_rate"], 0.0)

    def test_provider_health_configuration_requires_exact_agent_mapping(self):
        health = ProviderHealthStore(str(Path(self.tmp.name) / "provider-config.sqlite3"))

        class Manager:
            def create_selected_adapter(self):
                return FakeProvider()

        with self.assertRaises(ValueError):
            build_handlers_from_provider_manager(
                Manager(), {"research-agent": "research"},
                provider_health_store=health,
            )
        with self.assertRaises(ValueError):
            build_handlers_from_provider_manager(
                Manager(), {"research-agent": "research"},
                provider_health_store=health,
                provider_ids={"other-agent": "local-provider"},
            )


if __name__ == "__main__":
    unittest.main()

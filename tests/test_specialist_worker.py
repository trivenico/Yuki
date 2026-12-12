import tempfile
import unittest
from threading import Barrier, Event, Lock, Thread
from pathlib import Path

from automation.agent_coordinator import (
    SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec,
)
from automation.agent_catalog import AgentManifestStore
from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.specialist_worker import (
    SpecialistTaskWorker, build_provider_specialist_handlers, build_handlers_from_provider_manager,
    observe_provider_handler,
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
        worker_grants = {
            "task:progress:any", "task:complete:any", "task:fail:any",
            "task:lease:renew:any",
        }
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, _task: (
                actor == "alice" and action in grants
            ) or (actor == "worker-service" and action in worker_grants),
        )
        self.coordinator = SpecialistAgentCoordinator(
            self.runtime, db,
            [SpecialistAgent("code-review", "Code review", frozenset({"coding"}), "emit")],
            authorize=lambda actor, action, _plan: actor == "alice" and action in {
                "agent:plan", "agent:dispatch", "agent:read", "agent:cancel"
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
            handlers=handlers, **kwargs,
        )

    def test_dispatch_recovers_task_created_before_plan_projection_commit(self):
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="dispatch-crash-window",
            subtasks=[SubtaskSpec("implement", "Propose a safe patch", ("coding",),
                                  requires_approval=False)],
        )
        pending = plan.subtasks[0]
        # Simulate process death after TaskRuntime committed enqueue but before
        # the coordinator persisted task_id/status in agent_plan_subtasks.
        orphan = self.runtime.enqueue(
            actor_id="alice",
            idempotency_key=f"agent-plan:{plan.idempotency_key}:implement",
            name="agent-code-review-implement",
            steps=[{
                "name": "implement", "action": "emit",
                "argument": "Propose a safe patch",
                "requires_approval": False,
            }],
        )
        self.assertIsNone(pending.task_id)
        recovered = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        self.assertEqual(recovered.subtasks[0].task_id, orphan.task_id)
        self.assertEqual(recovered.subtasks[0].status, orphan.state)
        # A repeated recovery pass remains idempotent.
        repeated = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        self.assertEqual(repeated.subtasks[0].task_id, orphan.task_id)
    def test_cancel_reconciles_enqueue_committed_before_task_id_projection(self):
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="cancel-crash-window",
            subtasks=[SubtaskSpec("implement", "Propose a safe patch", ("coding",),
                                  requires_approval=False)],
        )
        orphan = self.runtime.enqueue(
            actor_id="alice",
            idempotency_key=f"agent-plan:{plan.idempotency_key}:implement",
            name="agent-code-review-implement",
            steps=[{
                "name": "implement", "action": "emit",
                "argument": "Propose a safe patch",
                "requires_approval": False,
            }],
        )
        self.coordinator._set_subtask(plan.plan_id, "implement", status="cancelled")
        cancelled = self.coordinator.cancel_plan(actor_id="alice", plan_id=plan.plan_id)
        self.assertEqual(cancelled.subtasks[0].status, "cancelled")
        self.assertEqual(self.runtime.get(actor_id="alice", task_id=orphan.task_id).state, "cancelled")
        # Repeated cancellation is safe and continues to reconcile by the stable key.
        self.coordinator.cancel_plan(actor_id="alice", plan_id=plan.plan_id)
        self.assertEqual(self.runtime.get(actor_id="alice", task_id=orphan.task_id).state, "cancelled")

    def test_late_enqueue_is_compensated_when_cancellation_wins_projection_race(self):
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="cancel-dispatch-race",
            subtasks=[SubtaskSpec("implement", "Propose a safe patch", ("coding",),
                                  requires_approval=False)],
        )
        original_enqueue = self.runtime.enqueue
        created = {}

        def enqueue_then_cancel_projection(**kwargs):
            task = original_enqueue(**kwargs)
            created["task"] = task
            # Deterministically place cancellation between durable enqueue and
            # the coordinator's task-ID projection compare-and-set.
            self.coordinator._set_subtask(
                plan.plan_id, "implement", status="cancelled",
            )
            return task

        self.runtime.enqueue = enqueue_then_cancel_projection
        try:
            result = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        finally:
            self.runtime.enqueue = original_enqueue
        task = self.runtime.get(
            actor_id="alice", task_id=created["task"].task_id,
        )
        self.assertEqual(result.subtasks[0].status, "cancelled")
        self.assertEqual(task.state, "cancelled")

    def test_stale_coordinator_reconciliation_cannot_resurrect_terminal_subtask(self):
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="terminal-monotonicity",
            subtasks=[SubtaskSpec("implement", "Propose a safe patch", ("coding",),
                                  requires_approval=False)],
        )
        self.coordinator._set_subtask(plan.plan_id, "implement", status="cancelled")
        # Simulate a second process holding an old pending snapshot and trying
        # to attach a task and move the projection back to queued.
        self.coordinator._set_subtask(
            plan.plan_id, "implement", task_id="late-task-id", status="queued",
        )
        self.coordinator._set_subtask(plan.plan_id, "implement", status="running")
        current = self.coordinator.get_plan(actor_id="alice", plan_id=plan.plan_id)
        self.assertEqual(current.subtasks[0].status, "cancelled")
        self.assertIsNone(current.subtasks[0].task_id)

    def test_registered_handler_executes_and_persists_bounded_result(self):
        task_id = self.create_task()
        result = self.worker({"code-review": lambda text: "reviewed: " + text}).run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(result.result["specialist"], "code-review")
        self.assertEqual(result.result["output"], "reviewed: Propose a safe patch")
        self.assertEqual(result.result["execution"], "text-only")
        self.assertEqual(result.result["execution_identity"], {
            "agent_id": "code-review",
            "handler_authority": "host_registered",
            "manifest_version": None,
            "manifest_digest": None,
        })
        self.assertEqual(self.runtime.events(actor_id="alice", task_id=task_id)[-1].kind,
                         "task.completed")

    def test_each_claim_uses_a_fresh_lease_identity(self):
        first_task_id = self.create_task()
        second_plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="worker-task-second-claim",
            subtasks=[SubtaskSpec("implement", "Propose another safe patch", ("coding",),
                                  requires_approval=False)],
        )
        second_plan = self.coordinator.advance(
            actor_id="alice", plan_id=second_plan.plan_id,
        )
        second_task_id = second_plan.subtasks[0].task_id
        claimed_worker_ids = []
        original_claim_next = self.store.claim_next

        def capture_claim(worker_id, **kwargs):
            claimed_worker_ids.append(worker_id)
            return original_claim_next(worker_id, **kwargs)

        self.store.claim_next = capture_claim
        try:
            worker = self.worker({"code-review": lambda text: "reviewed: " + text})
            first = worker.run_once()
            second = worker.run_once()
        finally:
            self.store.claim_next = original_claim_next

        self.assertEqual(first.task_id, first_task_id)
        self.assertEqual(second.task_id, second_task_id)
        self.assertEqual(first.state, "succeeded")
        self.assertEqual(second.state, "succeeded")
        self.assertEqual(len(claimed_worker_ids), 2)
        self.assertNotEqual(claimed_worker_ids[0], claimed_worker_ids[1])
        self.assertTrue(all(item.startswith("worker-a.claim-") for item in claimed_worker_ids))
        self.assertLessEqual(max(map(len, claimed_worker_ids)), 200)

    def test_manifest_submitter_cannot_approve_own_submission(self):
        catalog = AgentManifestStore(str(Path(self.tmp.name) / "self-review-catalog.sqlite"))
        submitted = catalog.submit(owner_id="same-actor", manifest={
            "agent_id": "code-review", "name": "Code review", "version": "1.0.0",
            "capabilities": ["coding"], "action": "emit", "permissions": [],
        })
        with self.assertRaisesRegex(PermissionError, "cannot_review_own_submission"):
            catalog.review(
                reviewer_id="same-actor", agent_id="code-review", version="1.0.0",
                expected_digest=submitted["digest"], approve=True,
            )
        self.assertEqual(
            catalog.get(agent_id="code-review", version="1.0.0")["state"],
            "pending",
        )

    def test_activation_registry_gates_execution_and_selects_trusted_host_handler(self):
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
        host_handler = lambda _: "host-approved-handler"
        activations = AgentActivationRegistry(
            str(Path(self.tmp.name) / "activations.sqlite"), catalog,
            {"code-review": TrustedHandlerBinding(
                host_handler, frozenset({"coding"}), frozenset(),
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
            subtasks=[SubtaskSpec("implement", "Propose an approved patch", ("coding",),
                                          requires_approval=False)],
        )
        plan = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        task_id = plan.subtasks[0].task_id
        activations.activate(
            actor_id="admin", agent_id="code-review", version="1.0.0",
            expected_digest=approved["digest"],
        )
        active = self.worker(
            {"code-review": lambda _: "untrusted-worker-override"},
            activation_registry=activations,
        ).run_once()
        self.assertEqual(active.task_id, task_id)
        self.assertEqual(active.state, "succeeded")
        self.assertEqual(active.result["output"], "host-approved-handler")
        self.assertEqual(active.result["execution_identity"], {
            "agent_id": "code-review",
            "handler_authority": "reviewed_manifest",
            "manifest_version": "1.0.0",
            "manifest_digest": approved["digest"],
        })
        self.assertEqual(active.result["execution_identity"], {
            "agent_id": "code-review",
            "handler_authority": "reviewed_manifest",
            "manifest_version": "1.0.0",
            "manifest_digest": approved["digest"],
        })

    def test_activation_registry_discovers_dynamic_handler_without_worker_override(self):
        catalog = AgentManifestStore(str(Path(self.tmp.name) / "dynamic-catalog.sqlite"))
        submitted = catalog.submit(owner_id="owner", manifest={
            "agent_id": "translator", "name": "Translation Specialist", "version": "1.0.0",
            "capabilities": ["translate"], "action": "emit", "permissions": [],
        })
        approved = catalog.review(
            reviewer_id="admin", agent_id="translator", version="1.0.0",
            expected_digest=submitted["digest"], approve=True,
        )
        activations = AgentActivationRegistry(
            str(Path(self.tmp.name) / "dynamic-activations.sqlite"), catalog,
            {"translator": TrustedHandlerBinding(
                lambda _: "trusted translation", frozenset({"translate"}), frozenset(),
            )},
        )
        activations.activate(
            actor_id="admin", agent_id="translator", version="1.0.0",
            expected_digest=approved["digest"],
        )
        self.coordinator.register_agent(
            actor_id="alice",
            agent=SpecialistAgent("translator", "Translation Specialist",
                                  frozenset({"translate"}), "emit"),
        )
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="dynamic-translator-task",
            subtasks=[SubtaskSpec("translate", "Translate supplied text", ("translate",),
                                  requires_approval=False)],
        )
        plan = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        task_id = plan.subtasks[0].task_id
        # The worker's legacy handler map deliberately does not contain "translator".
        result = self.worker(
            {"code-review": lambda _: "must-not-run"},
            activation_registry=activations,
        ).run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(result.result["specialist"], "translator")
        self.assertEqual(result.result["output"], "trusted translation")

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
        events = self.runtime.events(actor_id="alice", task_id=task_id)
        self.assertEqual(events[-1].kind, "task.cancelled")


    def test_long_handler_renews_lease_until_completion(self):
        task_id = self.create_task()
        started = Event()
        release = Event()
        outcome = {}
        worker = self.worker(
            {"code-review": lambda _: (started.set(), release.wait(timeout=5), "long result")[-1]},
            lease_seconds=1, heartbeat_interval_seconds=0.1,
        )
        thread = Thread(target=lambda: outcome.setdefault("result", worker.run_once()))
        thread.start()
        self.assertTrue(started.wait(timeout=3))
        initial = self.store.get(task_id)
        self.assertEqual(initial.state, "running")
        import time
        time.sleep(1.3)
        renewed = self.store.get(task_id)
        self.assertEqual(renewed.state, "running")
        self.assertEqual(renewed.lease_owner, "worker-a")
        self.assertGreater(renewed.lease_expires_at, initial.lease_expires_at)
        release.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(outcome["result"].state, "succeeded")
        self.assertEqual(self.store.get(task_id).state, "succeeded")


    def test_heartbeat_failure_leaves_task_for_explicit_recovery(self):
        task_id = self.create_task()
        original_renew = self.store.renew_lease
        self.store.renew_lease = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("db unavailable"))
        worker = self.worker(
            {"code-review": lambda _: (__import__("time").sleep(0.25), "result")[-1]},
            lease_seconds=1, heartbeat_interval_seconds=0.05,
        )
        with self.assertRaisesRegex(RuntimeError, "lease was lost"):
            worker.run_once()
        self.assertEqual(self.store.get(task_id).state, "running")
        self.store.renew_lease = original_renew


    def test_heartbeat_requires_task_runtime_lease_permission(self):
        task_id = self.create_task()
        restricted = TaskRuntime(
            self.store,
            authorize=lambda actor, action, _task: (
                actor in {"alice", "worker-service"}
                and action in {"task:create", "task:read", "task:complete", "task:fail"}
            ),
        )
        worker = SpecialistTaskWorker(
            restricted, worker_id="restricted-worker",
            service_actor_id="worker-service",
            handlers={"code-review": lambda _: (__import__("time").sleep(0.25), "result")[-1]},
            lease_seconds=1, heartbeat_interval_seconds=0.05,
        )
        with self.assertRaisesRegex(RuntimeError, "lease was lost"):
            worker.run_once()
        self.assertEqual(self.store.get(task_id).state, "running")

    def test_lease_configuration_is_bounded(self):
        with self.assertRaises(ValueError):
            self.worker({"code-review": lambda _: "ok"}, lease_seconds=0)
        with self.assertRaises(ValueError):
            self.worker({"code-review": lambda _: "ok"}, lease_seconds=1,
                        heartbeat_interval_seconds=1)
        with self.assertRaises(ValueError):
            self.worker({"code-review": lambda _: "ok"}, lease_seconds=1,
                        heartbeat_interval_seconds=float("nan"))
        with self.assertRaises(ValueError):
            self.worker({"code-review": lambda _: "ok"}, lease_seconds=1,
                        heartbeat_interval_seconds=float("inf"))

    def test_handler_failure_is_redacted_and_terminal(self):
        task_id = self.create_task()
        result = self.worker({
            "code-review": lambda _: (_ for _ in ()).throw(RuntimeError("secret prompt and token")),
        }).run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "failed")
        self.assertEqual(result.error_code, "specialist_handler_failed")
        self.assertNotIn("secret", str(result.result))
        self.assertEqual(self.runtime.events(actor_id="alice", task_id=task_id)[-1].kind,
                         "task.failed")

    def test_provider_handlers_are_bounded_and_role_specific(self):
        provider = FakeProvider(output="x" * 20_000)
        handlers = build_provider_specialist_handlers(provider)
        self.assertEqual(set(handlers), {"research", "coding", "testing", "reporting"})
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

    def test_specialist_handler_uses_provider_lease_and_closes_routed_adapter(self):
        from contextlib import contextmanager

        class LeasedManager:
            def __init__(self):
                self.provider = FakeProvider(output="leased result")
                self.provider.close_calls = 0
                self.calls = 0
                def close():
                    self.provider.close_calls += 1
                self.provider.close = close
            def create_selected_adapter(self):
                return FakeProvider(output="selected")
            @contextmanager
            def lease_routed_adapter(self, *, required, preference, allow_cloud):
                self.calls += 1
                self.assertions = (required, preference, allow_cloud)
                try:
                    yield self.provider
                finally:
                    self.provider.close()

        manager = LeasedManager()
        handlers = build_handlers_from_provider_manager(
            manager, {"research-agent": "research"},
            provider_preferences={"research-agent": ("openai",)},
            allow_cloud=True,
        )
        self.assertEqual(handlers["research-agent"]("Research this"), "leased result")
        self.assertEqual(manager.calls, 1)
        self.assertEqual(manager.assertions, (("text",), ("openai",), True))
        self.assertEqual(manager.provider.close_calls, 1)

    def test_provider_route_is_revalidated_for_each_specialist_invocation(self):
        class MutableRouteManager:
            def __init__(self):
                self.enabled = True
                self.route_calls = 0
                self.selected = FakeProvider(output="must-not-fallback")
                self.pinned = FakeProvider(output="pinned-route")
            def create_selected_adapter(self):
                return self.selected
            def create_routed_adapter(self, *, required, preference, allow_cloud):
                self.route_calls += 1
                if not self.enabled:
                    raise RuntimeError("pinned provider is disabled")
                self.assertions = (required, preference, allow_cloud)
                return self.pinned

        manager = MutableRouteManager()
        handlers = build_handlers_from_provider_manager(
            manager, {"research-agent": "research"},
            provider_preferences={"research-agent": ("openai",)},
            allow_cloud=True,
        )
        self.assertEqual(handlers["research-agent"]("first request"), "pinned-route")
        self.assertEqual(manager.route_calls, 1)
        manager.enabled = False
        with self.assertRaisesRegex(RuntimeError, "pinned provider is disabled"):
            handlers["research-agent"]("second request")
        self.assertEqual(manager.route_calls, 2)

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


    def test_provider_invocation_records_success_and_latency(self):
        health = ProviderHealthStore(
            str(Path(self.tmp.name) / "invocation-health.sqlite3"),
            failure_threshold=2,
        )
        health.record_probe(provider_id="provider-a", available=True)
        observed = observe_provider_handler(
            lambda _: "provider result", health_store=health,
            provider_id="provider-a", agent_id="research-agent",
        )
        self.assertEqual(observed("request"), "provider result")
        metrics = health.agent_metrics("research-agent")
        self.assertEqual(metrics["outcome_count"], 1)
        self.assertEqual(metrics["success_rate"], 1.0)
        self.assertGreaterEqual(metrics["median_latency_ms"], 0)

    def test_provider_invocation_rejects_nul_before_health_accounting(self):
        health = ProviderHealthStore(str(Path(self.tmp.name) / "nul-health.sqlite3"))
        health.record_probe(provider_id="provider-a", available=True)
        called = []
        observed = observe_provider_handler(
            lambda request: called.append(request), health_store=health,
            provider_id="provider-a", agent_id="research-agent",
        )
        with self.assertRaisesRegex(ValueError, "bounded non-empty text"):
            observed("bad\x00request")
        self.assertEqual(called, [])
        self.assertEqual(health.agent_metrics("research-agent")["outcome_count"], 0)

    def test_provider_invocation_records_failure_and_opens_circuit(self):
        health = ProviderHealthStore(
            str(Path(self.tmp.name) / "failure-health.sqlite3"),
            failure_threshold=1,
        )
        health.record_probe(provider_id="provider-a", available=True)
        observed = observe_provider_handler(
            lambda _: (_ for _ in ()).throw(RuntimeError("provider down")),
            health_store=health, provider_id="provider-a", agent_id="research-agent",
        )
        with self.assertRaisesRegex(RuntimeError, "provider down"):
            observed("request")
        self.assertFalse(health.provider_available("provider-a"))
        metrics = health.agent_metrics("research-agent")
        self.assertEqual(metrics["outcome_count"], 1)
        self.assertEqual(metrics["success_rate"], 0.0)

    def test_provider_invocation_does_not_call_handler_when_circuit_open(self):
        health = ProviderHealthStore(
            str(Path(self.tmp.name) / "open-health.sqlite3"),
            failure_threshold=1,
        )
        health.record_probe(provider_id="provider-a", available=False)
        called = []
        observed = observe_provider_handler(
            lambda _: called.append(True), health_store=health,
            provider_id="provider-a", agent_id="research-agent",
        )
        with self.assertRaisesRegex(RuntimeError, "health gate is closed"):
            observed("request")
        self.assertEqual(called, [])
        self.assertEqual(health.agent_metrics("research-agent")["outcome_count"], 0)

    def test_provider_manager_can_wire_trusted_health_mapping(self):
        class Manager:
            def create_selected_adapter(self):
                return FakeProvider(output="observed result")

        health = ProviderHealthStore(str(Path(self.tmp.name) / "manager-health.sqlite3"))
        health.record_probe(provider_id="provider-a", available=True)
        handlers = build_handlers_from_provider_manager(
            Manager(), {"research-agent": "research"},
            provider_health_store=health,
            provider_ids={"research-agent": "provider-a"},
        )
        self.assertEqual(handlers["research-agent"]("Research this"), "observed result")
        self.assertEqual(health.agent_metrics("research-agent")["outcome_count"], 1)

    def test_provider_health_configuration_must_be_complete(self):
        class Manager:
            def create_selected_adapter(self):
                return FakeProvider()

        health = ProviderHealthStore(str(Path(self.tmp.name) / "partial-health.sqlite3"))
        with self.assertRaises(ValueError):
            build_handlers_from_provider_manager(
                Manager(), {"research-agent": "research"},
                provider_health_store=health,
            )


    def test_dependency_handoff_contains_owner_and_result_provenance(self):
        coordinator = SpecialistAgentCoordinator(
            self.runtime, str(Path(self.tmp.name) / "handoff.sqlite3"),
            [
                SpecialistAgent("research", "Research", frozenset({"research"}), "emit"),
                SpecialistAgent("coding", "Coding", frozenset({"coding"}), "emit"),
            ],
            authorize=lambda actor, action, _plan: actor == "alice" and action in {
                "agent:plan", "agent:dispatch", "agent:read"
            },
        )
        plan = coordinator.submit(
            actor_id="alice", idempotency_key="owner-bound-handoff",
            subtasks=[
                SubtaskSpec("research-step", "Find relevant evidence", ("research",)),
                SubtaskSpec("coding-step", "Use the research evidence", ("coding",),
                            depends_on=("research-step",)),
            ],
        )
        plan = coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        research_task_id = next(
            item.task_id for item in plan.subtasks if item.subtask_id == "research-step"
        )
        worker = SpecialistTaskWorker(
            self.runtime, worker_id="handoff-worker",
            service_actor_id="worker-service",
            handlers={
                "research": lambda _: "Evidence: the source is unverified.",
                "coding": lambda _: "Implementation proposal.",
            },
        )
        completed = worker.run_once()
        self.assertEqual(completed.task_id, research_task_id)
        plan = coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        coding_task_id = next(
            item.task_id for item in plan.subtasks if item.subtask_id == "coding-step"
        )
        coding_task = self.runtime.get(actor_id="alice", task_id=coding_task_id)
        argument = coding_task.steps[0]["argument"]
        self.assertIn('"source":"specialist_task_result"', argument)
        self.assertIn('"source_task_id":"' + research_task_id + '"', argument)
        self.assertIn('"source_agent_id":"research"', argument)
        self.assertIn('"trust":"untrusted_reference"', argument)
        self.assertIn('"authority":"none"', argument)
        self.assertIn("Evidence: the source is unverified.", argument)



if __name__ == "__main__":
    unittest.main()

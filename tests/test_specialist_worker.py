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

    def probe(self):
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
            handlers=handlers, **kwargs,
        )


    def test_long_running_handler_renews_its_lease(self):
        import time
        task_id = self.create_task()
        before = self.store.get(task_id).version
        worker = self.worker(
            {"code-review": lambda text: (time.sleep(0.25), "renewed: " + text)[1]},
            lease_seconds=5, heartbeat_interval_seconds=0.05,
        )
        result = worker.run_once()
        self.assertEqual(result.state, "succeeded")
        # Claim + at least one heartbeat renewal + completion each advance the
        # durable compare-and-swap version.
        self.assertGreaterEqual(result.version, before + 3)

    def test_lease_renewal_failure_discards_late_handler_output(self):
        task_id = self.create_task()
        renewal_attempted = Event()
        handler_started = Event()

        def fail_renewal(**_kwargs):
            renewal_attempted.set()
            raise RuntimeError("simulated lease ownership loss")

        def slow_handler(argument):
            handler_started.set()
            if not renewal_attempted.wait(timeout=3):
                raise TimeoutError("heartbeat did not attempt renewal")
            return "must never be published: " + argument

        # Simulate a lease coordinator rejecting renewal while inference is
        # still in flight. The worker may finish its non-interruptible handler,
        # but it must not publish that output as a successful task result.
        self.runtime.renew_lease = fail_renewal
        worker = self.worker(
            {"code-review": slow_handler},
            lease_seconds=5, heartbeat_interval_seconds=0.05,
        )
        result = worker.run_once()

        self.assertTrue(handler_started.is_set())
        self.assertTrue(renewal_attempted.is_set())
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "failed")
        self.assertNotIn("output", result.result or {})
        self.assertEqual(self.store.list_task_events(task_id)[-1].kind, "task.failed")

    def test_worker_records_learning_for_verified_task_owner_not_service_actor(self):
        from learning.service import OwnerLearningService

        task_id = self.create_task()
        learning = OwnerLearningService(Path(self.tmp.name) / "learning")
        learning.set_consent(
            "alice", local_learning=True, model_training=False, confirm=True,
        )
        runtime = TaskRuntime(
            self.store, authorize=self.runtime.authorize,
            learning_service=learning,
        )
        worker = SpecialistTaskWorker(
            runtime, worker_id="worker-learning",
            service_actor_id="worker-service",
            handlers={"code-review": lambda text: "reviewed: " + text},
            owner_id_provider=lambda: "alice",
        )
        result = worker.run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(learning.summary("alice")["total"], 1)

    def test_worker_rejects_unsafe_lease_and_heartbeat_settings(self):
        with self.assertRaises(ValueError):
            self.worker({"code-review": lambda text: text}, lease_seconds=4)
        with self.assertRaises(ValueError):
            self.worker(
                {"code-review": lambda text: text},
                lease_seconds=5, heartbeat_interval_seconds=5,
            )

    def test_registered_handler_executes_and_persists_bounded_result(self):
        task_id = self.create_task()
        result = self.worker({"code-review": lambda text: "reviewed: " + text}).run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(result.result["specialist"], "code-review")
        self.assertEqual(result.result["output"], "reviewed: Propose a safe patch")
        self.assertEqual(result.result["execution"], "text-only")
        self.assertEqual(self.store.list_task_events(task_id)[-1].kind,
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
            subtasks=[SubtaskSpec("implement", "Propose an approved patch", ("coding",), requires_approval=False)],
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

    def test_activation_change_during_handler_discards_generated_result(self):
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
        activations = AgentActivationRegistry(
            str(Path(self.tmp.name) / "revocation-activations.sqlite"), catalog,
            {"code-review": TrustedHandlerBinding(
                lambda _: (
                    activations.deactivate(
                        actor_id="admin", agent_id="code-review",
                        expected_version="1.0.0", expected_digest=approved["digest"],
                    ),
                    "must-be-discarded",
                )[1],
                frozenset({"coding"}), frozenset(),
            )},
        )
        activations.activate(
            actor_id="admin", agent_id="code-review", version="1.0.0",
            expected_digest=approved["digest"],
        )
        result = self.worker(
            {"code-review": lambda _: "untrusted-worker-override"},
            activation_registry=activations,
        ).run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "failed")
        self.assertEqual(result.error_code, "specialist_handler_failed")
        self.assertIsNone(result.result)

    def test_activation_revocation_at_result_commit_boundary_discards_output(self):
        task_id = self.create_task()
        catalog = AgentManifestStore(str(Path(self.tmp.name) / "commit-fence-catalog.sqlite"))
        submitted = catalog.submit(owner_id="owner", manifest={
            "agent_id": "code-review", "name": "Code review", "version": "1.0.0",
            "capabilities": ["coding"], "action": "emit", "permissions": [],
        })
        approved = catalog.review(
            reviewer_id="admin", agent_id="code-review", version="1.0.0",
            expected_digest=submitted["digest"], approve=True,
        )
        activations = AgentActivationRegistry(
            str(Path(self.tmp.name) / "commit-fence-activations.sqlite"), catalog,
            {"code-review": TrustedHandlerBinding(
                lambda _: "generated-but-not-committed",
                frozenset({"coding"}), frozenset(),
            )},
        )
        active = activations.activate(
            actor_id="admin", agent_id="code-review", version="1.0.0",
            expected_digest=approved["digest"],
        )
        original_check = activations.is_active_pin
        checks = {"count": 0}

        def revoke_between_checks(**pin):
            checks["count"] += 1
            if checks["count"] == 2:
                activations.deactivate(
                    actor_id="admin", agent_id="code-review",
                    expected_version="1.0.0", expected_digest=approved["digest"],
                )
            return original_check(**pin)

        activations.is_active_pin = revoke_between_checks
        result = self.worker(
            {"code-review": lambda _: "untrusted-worker-override"},
            activation_registry=activations,
        ).run_once()
        self.assertEqual(result.task_id, task_id)
        self.assertEqual(result.state, "failed")
        self.assertEqual(result.error_code, "specialist_handler_failed")
        self.assertIsNone(result.result)
        self.assertEqual(checks["count"], 2)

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
        events = self.store.list_task_events(task_id)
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
        # The worker service is deliberately not authorized to read the owner's
        # event stream; inspect the durable store directly in this unit test.
        self.assertEqual(self.store.list_task_events(task_id)[-1].kind, "task.failed")

    def test_provider_handlers_are_bounded_and_role_specific(self):
        provider = FakeProvider(output="x" * 20_000)
        handlers = build_provider_specialist_handlers(provider)
        self.assertEqual(set(handlers), {"research", "coding", "testing", "reporting"})
        result = handlers["coding"]("Review this change")
        self.assertEqual(len(result), 12_000)
        self.assertIn("Do not claim files were changed", provider.prompts[0])
        with self.assertRaises(ValueError):
            handlers["research"]("x" * 2_001)

    def test_hybrid_compatibility_specialists_remain_local_without_trusted_consent(self):
        from providers.hybrid import HybridProvider
        local = FakeProvider(output="local result")
        cloud = FakeProvider(output="cloud result")
        hybrid = HybridProvider(local, cloud, cloud_tasks=("research",))
        handlers = build_provider_specialist_handlers(hybrid)

        # A task allowlist alone is not user consent or a trusted authorization
        # decision. The compatibility handler must never export prompts.
        self.assertEqual(handlers["research"]("Research this"), "local result")
        self.assertEqual(handlers["coding"]("Review this"), "local result")
        self.assertEqual(len(cloud.prompts), 0)
        self.assertEqual(len(local.prompts), 2)

    def test_hybrid_classified_cloud_route_requires_trusted_gateway(self):
        from providers.hybrid import HybridProvider
        local = FakeProvider(output="local result")
        cloud = FakeProvider(output="cloud result")
        hybrid = HybridProvider(local, cloud, cloud_tasks=("research",))

        with self.assertRaisesRegex(PermissionError, "trusted_cloud_authorization_unavailable"):
            hybrid.generate_classified(
                "research", "Research this", data_classification="public",
                cloud_consent=True, cloud_consent_id="owner-approved-reference",
            )
        self.assertEqual(len(cloud.prompts), 0)

    def test_specialist_compatibility_handlers_remain_local_without_request_bound_cloud_consent(self):
        from providers.hybrid import HybridProvider
        local = FakeProvider(output="local result")
        cloud = FakeProvider(output="cloud result")
        hybrid = HybridProvider(local, cloud, cloud_tasks=("research",))
        handlers = build_provider_specialist_handlers(hybrid)

        # Specialist compatibility handlers use generate_for(), which is
        # deliberately local-only. A task allowlist is not user consent and
        # cannot substitute for the request-bound authorization gateway.
        self.assertEqual(handlers["research"]("Research this"), "local result")
        self.assertEqual(handlers["coding"]("Review this"), "local result")
        self.assertEqual(len(cloud.prompts), 0)
        self.assertEqual(len(local.prompts), 2)

    def test_provider_unavailable_fails_closed(self):
        handlers = build_provider_specialist_handlers(FakeProvider(available=False))
        with self.assertRaises(RuntimeError):
            handlers["reporting"]("Summarize the supplied facts")

    def test_selected_provider_manager_is_wired_to_registered_agent_roles(self):
        class Manager:
            def create_selected_adapter(self, *, allow_cloud=False):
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
            def create_selected_adapter(self, *, allow_cloud=False):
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
            def create_selected_adapter(self, *, allow_cloud=False):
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
            def create_selected_adapter(self, *, allow_cloud=False):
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

    def test_parallel_worker_pool_preserves_workload_credentials(self):
        from core.workload_identity import WorkloadCredentialClaims
        from itertools import count

        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key="parallel-authenticated-plan",
            subtasks=[
                SubtaskSpec("first", "First protected review", ("coding",), requires_approval=False),
                SubtaskSpec("second", "Second protected review", ("coding",), requires_approval=False),
            ],
        )
        plan = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        issued = []
        serial = count()

        def credential_provider(action, task_id, worker_id):
            token = f"{action}|{task_id}|{worker_id}|{next(serial)}"
            issued.append((action, task_id, worker_id))
            return token

        class Verifier:
            def verify(self, token, *, expected_audience, expected_task_id,
                       expected_lease_generation, now):
                action, task_id, worker_id, token_id = token.split("|")
                if task_id != expected_task_id:
                    raise PermissionError("task mismatch")
                return WorkloadCredentialClaims(
                    issuer="test-issuer", subject=worker_id, tenant_id="test-tenant",
                    agent_id="specialist-worker", audience=expected_audience,
                    issued_at=now, not_before=now, expires_at=now + 60,
                    token_id=token_id, task_id=task_id,
                    lease_generation=expected_lease_generation,
                    scopes=frozenset({action}),
                )

        secured_runtime = TaskRuntime(
            self.store, authorize=self.runtime.authorize,
            workload_credential_verifier=Verifier(), workload_audience="yuki-tests",
        )
        worker = SpecialistTaskWorker(
            secured_runtime, worker_id="worker-authenticated",
            service_actor_id="worker-service",
            handlers={"code-review": lambda text: "reviewed: " + text},
            lease_seconds=10, heartbeat_interval_seconds=1,
            workload_credential_provider=credential_provider,
        )
        results = worker.run_concurrently(max_workers=2, max_tasks=2)
        self.assertEqual(len(results), 2)
        self.assertTrue(all(result.state == "succeeded" for result in results))
        self.assertTrue(any(action == "task:complete" for action, _, _ in issued))
        self.assertTrue(all(worker_id.startswith("worker-authenticated.pool-")
                            for _, _, worker_id in issued))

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


    def test_observed_provider_handler_rejects_actual_nul_byte_before_call(self):
        health = ProviderHealthStore(str(Path(self.tmp.name) / "nul-health.sqlite3"))
        health.record_probe(provider_id="provider-a", available=True)
        calls = []
        observed = observe_provider_handler(
            lambda request: calls.append(request) or "ok",
            health_store=health, provider_id="provider-a", agent_id="research-agent",
        )
        with self.assertRaises(ValueError):
            observed("valid-prefix\x00invalid-suffix")
        self.assertEqual(calls, [])
        self.assertEqual(health.agent_metrics("research-agent")["outcome_count"], 0)

    def test_observed_provider_handler_accepts_ordinary_text(self):
        health = ProviderHealthStore(str(Path(self.tmp.name) / "ordinary-health.sqlite3"))
        health.record_probe(provider_id="provider-a", available=True)
        observed = observe_provider_handler(
            lambda request: "handled:" + request,
            health_store=health, provider_id="provider-a", agent_id="research-agent",
        )
        self.assertEqual(observed("ordinary request"), "handled:ordinary request")
        self.assertEqual(health.agent_metrics("research-agent")["outcome_count"], 1)

    def test_provider_health_gate_records_success_and_latency(self):
        health = ProviderHealthStore(
            str(Path(self.tmp.name) / "provider-health.sqlite3"),
            failure_threshold=2,
        )
        health.record_probe(provider_id="provider-a", available=True)

        class Manager:
            def create_selected_adapter(self, *, allow_cloud=False):
                return FakeProvider(output="healthy result")

        handlers = build_handlers_from_provider_manager(
            Manager(), {"research-agent": "research"},
            provider_health_store=health,
            provider_ids={"research-agent": "provider-a"},
        )
        self.assertEqual(handlers["research-agent"]("Research this"), "healthy result")
        metrics = health.agent_metrics("research-agent")
        self.assertEqual(metrics["outcome_count"], 1)
        self.assertEqual(metrics["success_rate"], 1.0)
        self.assertGreaterEqual(metrics["median_latency_ms"], 0)

    def test_provider_health_gate_blocks_stale_or_unavailable_provider(self):
        health = ProviderHealthStore(str(Path(self.tmp.name) / "provider-down.sqlite3"))
        health.record_probe(provider_id="provider-a", available=False)
        called = []

        class Manager:
            def create_selected_adapter(self, *, allow_cloud=False):
                return FakeProvider(output="must not run", available=False)

        handlers = build_handlers_from_provider_manager(
            Manager(), {"research-agent": "research"},
            provider_health_store=health,
            provider_ids={"research-agent": "provider-a"},
        )
        with self.assertRaisesRegex(RuntimeError, "live probe failed"):
            handlers["research-agent"]("Research this")
        self.assertEqual(called, [])
        self.assertEqual(health.agent_metrics("research-agent")["outcome_count"], 1)

    def test_provider_health_gate_records_failure_and_opens_circuit(self):
        health = ProviderHealthStore(
            str(Path(self.tmp.name) / "provider-failure.sqlite3"),
            failure_threshold=1,
        )
        health.record_probe(provider_id="provider-a", available=True)

        class Manager:
            def create_selected_adapter(self, *, allow_cloud=False):
                return FakeProvider(available=False)

        handlers = build_handlers_from_provider_manager(
            Manager(), {"research-agent": "research"},
            provider_health_store=health,
            provider_ids={"research-agent": "provider-a"},
        )
        with self.assertRaises(RuntimeError):
            handlers["research-agent"]("Research this")
        self.assertFalse(health.provider_available("provider-a"))
        metrics = health.agent_metrics("research-agent")
        self.assertEqual(metrics["outcome_count"], 1)
        self.assertEqual(metrics["success_rate"], 0.0)

    def test_default_specialist_handler_follows_live_selection_not_startup_name(self):
        first = FakeProvider(output="initial")
        selected = FakeProvider(output="after-switch")
        class SwitchingManager:
            def __init__(self):
                self.current_name = "openai"
                self.adapter = selected
                self.selected_calls = 0
                self.routed_calls = 0
            def current(self):
                return type("Selection", (), {"name": self.current_name})()
            def create_selected_adapter(self, *, allow_cloud=False):
                self.selected_calls += 1
                return self.adapter
            def create_routed_adapter(self, **_kwargs):
                self.routed_calls += 1
                raise AssertionError("default route must not pin startup provider")
        manager = SwitchingManager()
        handlers = build_handlers_from_provider_manager(
            manager, {"research-agent": "research"},
        )
        manager.current_name = "ollama"
        manager.adapter = selected
        self.assertEqual(handlers["research-agent"]("new selection"), "after-switch")
        self.assertEqual(manager.selected_calls, 1)
        self.assertEqual(manager.routed_calls, 0)

    def test_observed_handler_records_resolved_provider_identity(self):
        health = ProviderHealthStore(str(Path(self.tmp.name) / "dynamic-health.sqlite3"))
        health.record_probe(provider_id="ollama", available=True)
        observed = observe_provider_handler(
            lambda request: "handled:" + request,
            health_store=health, provider_id="selected-provider",
            provider_id_resolver=lambda: "ollama", agent_id="research-agent",
        )
        self.assertEqual(observed("ordinary request"), "handled:ordinary request")
        snapshot = health.snapshot()
        self.assertEqual(len(snapshot), 1)
        self.assertEqual(snapshot[0]["provider_id"], "ollama")
        self.assertEqual(snapshot[0]["outcome_count"], 1)

    def test_observed_handler_attributes_outcome_to_provider_used_for_generation(self):
        health = ProviderHealthStore(str(Path(self.tmp.name) / "generation-identity-health.sqlite3"))
        health.record_probe(provider_id="openai", available=True)
        active = {"id": "openai"}
        observed = observe_provider_handler(
            lambda request: (active.__setitem__("id", "ollama") or "generated"),
            health_store=health,
            provider_id="selected-provider",
            provider_id_resolver=lambda: "openai",
            probe=lambda: True,
            probe_provider_id_resolver=lambda: "ollama",
            outcome_provider_id_resolver=lambda: active["id"],
            reset_provider_context=lambda: active.__setitem__("id", "openai"),
            agent_id="research-agent",
        )
        self.assertEqual(observed("request"), "generated")
        by_provider = {item["provider_id"]: item for item in health.snapshot()}
        self.assertEqual(by_provider["ollama"]["outcome_count"], 1)
        self.assertEqual(by_provider["openai"]["outcome_count"], 0)

    def test_observed_handler_fails_closed_when_provider_identity_is_invalid(self):
        health = ProviderHealthStore(str(Path(self.tmp.name) / "invalid-provider-id.sqlite3"))
        calls = []
        probes = []
        observed = observe_provider_handler(
            lambda request: calls.append(request) or "must not run",
            health_store=health,
            provider_id="provider-a",
            provider_id_resolver=lambda: "invalid provider id",
            probe=lambda: probes.append(True) or True,
            agent_id="research-agent",
        )
        with self.assertRaisesRegex(RuntimeError, "provider identity unavailable"):
            observed("ordinary request")
        self.assertEqual(calls, [])
        self.assertEqual(probes, [])
        self.assertEqual(health.snapshot(), ())

    def test_observed_handler_tracks_provider_identity_across_selection_changes(self):
        health = ProviderHealthStore(str(Path(self.tmp.name) / "provider-switch-health.sqlite3"))
        active = {"id": "openai"}
        health.record_probe(provider_id="openai", available=True)
        health.record_probe(provider_id="ollama", available=True)
        observed = observe_provider_handler(
            lambda request: "handled:" + request,
            health_store=health,
            provider_id="selected-provider",
            provider_id_resolver=lambda: active["id"],
            agent_id="research-agent",
        )
        self.assertEqual(observed("first"), "handled:first")
        active["id"] = "ollama"
        self.assertEqual(observed("second"), "handled:second")
        by_provider = {item["provider_id"]: item for item in health.snapshot()}
        self.assertEqual(set(by_provider), {"openai", "ollama"})
        self.assertEqual(by_provider["openai"]["outcome_count"], 1)
        self.assertEqual(by_provider["ollama"]["outcome_count"], 1)

    def test_manager_handlers_refresh_health_before_each_provider_call(self):
        health = ProviderHealthStore(str(Path(self.tmp.name) / "fresh-probe.sqlite3"))
        provider = FakeProvider(output="fresh result", available=True)

        class Manager:
            def create_selected_adapter(self, *, allow_cloud=False):
                return provider

        handlers = build_handlers_from_provider_manager(
            Manager(), {"research-agent": "research"},
            provider_health_store=health,
            provider_ids={"research-agent": "selected-provider"},
        )
        self.assertEqual(handlers["research-agent"]("fresh request"), "fresh result")
        self.assertTrue(health.provider_available("selected-provider"))
        self.assertEqual(health.agent_metrics("research-agent")["outcome_count"], 1)

    def test_manager_handlers_refresh_and_reject_provider_that_went_down(self):
        health = ProviderHealthStore(str(Path(self.tmp.name) / "probe-down.sqlite3"))
        health.record_probe(provider_id="selected-provider", available=True)
        provider = FakeProvider(output="must not execute", available=False)

        class Manager:
            def create_selected_adapter(self, *, allow_cloud=False):
                return provider

        handlers = build_handlers_from_provider_manager(
            Manager(), {"research-agent": "research"},
            provider_health_store=health,
            provider_ids={"research-agent": "selected-provider"},
        )
        with self.assertRaisesRegex(RuntimeError, "live probe failed"):
            handlers["research-agent"]("request")
        self.assertFalse(health.provider_available("selected-provider"))
        metrics = health.agent_metrics("research-agent")
        self.assertEqual(metrics["outcome_count"], 1)
        self.assertEqual(metrics["success_rate"], 0.0)

    def test_provider_health_configuration_must_be_complete(self):
        health = ProviderHealthStore(str(Path(self.tmp.name) / "provider-config.sqlite3"))

        class Manager:
            def create_selected_adapter(self, *, allow_cloud=False):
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
                provider_ids={"other-agent": "provider-a"},
            )


if __name__ == "__main__":
    unittest.main()

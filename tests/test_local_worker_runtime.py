import tempfile
import unittest
from time import monotonic, sleep
from pathlib import Path

from automation.agent_coordinator import SubtaskSpec
from core.planner import Planner

from automation.specialist_catalog import specialist_catalog

from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.hosted_specialist_runtime import build_hosted_specialist_runtime

from automation.local_worker_runtime import (
    LOCAL_OPERATOR_ACTOR,
    WORKER_SERVICE_ACTOR,
    build_local_worker_runtime,
)


class FakeProvider:
    def is_available(self):
        return True

    def generate(self, prompt):
        return "bounded specialist output"


class LocalWorkerRuntimeTests(unittest.TestCase):
    def test_worker_uses_shared_hosted_activation_and_health_stores(self):
        class Manager:
            def __init__(self):
                self.provider = FakeProvider()
            def current_provider(self):
                return self.provider

        with tempfile.TemporaryDirectory() as directory:
            manager = Manager()
            hosted = build_hosted_specialist_runtime(
                directory, provider_manager=manager,
            )
            built = build_local_worker_runtime(
                directory,
                provider_manager=manager,
                activation_registry=hosted.activation_registry,
                agent_health_store=hosted.health_store,
                provider_health_store=hosted.provider_health_store,
            )
            self.assertIs(built.activation_registry, hosted.activation_registry)
            self.assertIs(built.supervisor.worker.activation_registry, hosted.activation_registry)
            self.assertIs(built.agent_health_store, hosted.health_store)
            self.assertIs(built.supervisor.agent_health_store, hosted.health_store)
            self.assertIs(built.provider_health_store, hosted.provider_health_store)
            self.assertEqual(
                set(built.supervisor.worker.handlers),
                set(hosted.activation_registry.handler_bindings),
            )
            for agent_id, binding in hosted.activation_registry.handler_bindings.items():
                self.assertIs(built.supervisor.worker.handlers[agent_id], binding.handler)
            self.assertIsNone(hosted.activation_registry.resolve(agent_id="research"))
            built.close()

    def test_factory_wires_optional_approved_activation_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = AgentManifestStore(str(root / "manifests.sqlite3"))
            registry = AgentActivationRegistry(
                str(root / "activation.sqlite3"), catalog, {},
            )
            built = build_local_worker_runtime(
                root, FakeProvider(), activation_registry=registry,
            )
            self.assertIs(built.activation_registry, registry)
            self.assertIs(built.supervisor.worker.activation_registry, registry)
            built.close()

    def test_factory_composes_local_activation_with_exact_observed_handlers(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = AgentManifestStore(str(Path(directory) / "manifests.sqlite3"))
            built = build_local_worker_runtime(
                directory, FakeProvider(), agent_manifest_store=catalog,
            )
            registry = built.activation_registry
            self.assertIsNotNone(registry)
            self.assertIs(registry.catalog, catalog)
            self.assertEqual(len(registry.handler_bindings), 104)
            for agent_id, binding in registry.handler_bindings.items():
                self.assertIs(binding.handler, built.supervisor.worker.handlers[agent_id])
            self.assertIsNone(registry.resolve(agent_id="yuki_market_research"))
            built.close()

    def test_factory_rejects_conflicting_activation_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = AgentManifestStore(str(Path(directory) / "manifests.sqlite3"))
            registry = AgentActivationRegistry(str(Path(directory) / "activation.sqlite3"), catalog, {})
            with self.assertRaisesRegex(ValueError, "not both"):
                build_local_worker_runtime(
                    directory, FakeProvider(), activation_registry=registry,
                    agent_manifest_store=catalog,
                )

    def test_factory_requires_shared_health_store_for_prebound_activation_handlers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog = AgentManifestStore(str(root / "manifests.sqlite3"))
            registry = AgentActivationRegistry(
                str(root / "activation.sqlite3"), catalog,
                {
                    "research": TrustedHandlerBinding(
                        lambda request: "unobserved result",
                        frozenset({"research"}), frozenset(),
                    ),
                },
            )
            with self.assertRaisesRegex(
                ValueError, "non-empty activation_registry requires its shared provider_health_store",
            ):
                build_local_worker_runtime(
                    root, FakeProvider(), activation_registry=registry,
                )

    def test_factory_rejects_invalid_activation_registry(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(TypeError, "activation_registry"):
                build_local_worker_runtime(
                    directory, FakeProvider(), activation_registry=object(),
                )

    def test_factory_exposes_explicit_owner_scoped_learning_reconciliation(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            result = built.learning_reconciliation_worker.run_once(
                [LOCAL_OPERATOR_ACTOR], batch_size=10,
            )
            self.assertEqual(
                result, {"owners": 1, "scanned": 0, "recorded": 0, "skipped": 0},
            )
            built.close()
            self.assertTrue(built.learning_reconciliation_worker.closed)

    def test_learning_reconciliation_supervisor_is_opt_in_and_stops_before_runtime_close(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            self.assertEqual(
                built.learning_reconciliation_supervisor.health()["state"],
                "stopped",
            )
            built.start_learning_reconciliation()
            deadline = monotonic() + 3.0
            while monotonic() < deadline:
                if built.learning_reconciliation_supervisor.health()["runs"] >= 1:
                    break
                sleep(0.01)
            self.assertGreaterEqual(
                built.learning_reconciliation_supervisor.health()["runs"], 1,
            )
            built.close()
            self.assertEqual(
                built.learning_reconciliation_supervisor.health()["state"],
                "closed",
            )

    def test_learning_reconciliation_rejects_other_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            with self.assertRaisesRegex(
                RuntimeError, "owner_not_authorized",
            ):
                built.learning_reconciliation_worker.run_once(["another-owner"])
            built.close()

    def test_factory_shares_runtime_and_builds_all_specialists(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(Path(directory), FakeProvider())
            self.assertIs(built.supervisor.runtime, built.runtime)
            self.assertEqual(built.operator_actor_id, LOCAL_OPERATOR_ACTOR)
            self.assertEqual(
                set(built.supervisor.worker.handlers),
                {"research", "coding", "testing", "reporting"}
                | {item.agent_id for item in specialist_catalog()},
            )
            self.assertTrue((Path(directory) / "yuki_tasks.sqlite3").exists())
            self.assertTrue((Path(directory) / "recurring-automations.sqlite3").exists())
            self.assertIsNotNone(built.recurring_automation_store)
            self.assertIs(built.runtime.learning_service, built.learning_service)
            self.assertEqual(
                built.learning_service.get_consent(LOCAL_OPERATOR_ACTOR),
                {"local_learning": False, "model_training": False},
            )
            self.assertTrue(built.runtime._allowed(
                LOCAL_OPERATOR_ACTOR, "task:learning:reconcile", "",
            ))


    def test_factory_creates_and_wires_agent_health_store(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            self.assertIs(built.supervisor.agent_health_store, built.agent_health_store)
            self.assertFalse(hasattr(built.runtime, "agent_health_store"))
            self.assertTrue((Path(directory) / "agent-health.sqlite3").is_file())
            self.assertTrue((Path(directory) / "provider-health.sqlite3").is_file())
            self.assertIsNotNone(built.provider_health_store)
            self.assertFalse(built.provider_health_store.provider_available("local-research"))

    def test_factory_records_provider_probe_and_specialist_outcome(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            self.assertEqual(
                built.supervisor.worker.handlers["research"]("inspect this"),
                "bounded specialist output",
            )
            self.assertTrue(built.provider_health_store.provider_available("local-research"))
            metrics = built.provider_health_store.agent_metrics("research")
            self.assertEqual(metrics["outcome_count"], 1)
            self.assertEqual(metrics["success_rate"], 1.0)

    def test_factory_blocks_specialist_when_provider_probe_fails(self):
        class OfflineProvider(FakeProvider):
            def is_available(self):
                return False

        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, OfflineProvider())
            with self.assertRaisesRegex(RuntimeError, "live probe failed"):
                built.supervisor.worker.handlers["research"]("inspect this")
            self.assertFalse(built.provider_health_store.provider_available("local-research"))
            metrics = built.provider_health_store.agent_metrics("research")
            self.assertEqual(metrics["outcome_count"], 1)
            self.assertEqual(metrics["success_rate"], 0.0)

    def test_factory_accepts_shared_agent_health_store(self):
        from automation.agent_health import AgentHealthStore
        with tempfile.TemporaryDirectory() as directory:
            store = AgentHealthStore(str(Path(directory) / "shared-health.sqlite3"))
            built = build_local_worker_runtime(directory, FakeProvider(), agent_health_store=store)
            self.assertIs(built.agent_health_store, store)

    def test_factory_accepts_shared_provider_health_store(self):
        from automation.provider_health import ProviderHealthStore
        with tempfile.TemporaryDirectory() as directory:
            store = ProviderHealthStore(str(Path(directory) / "shared-provider-health.sqlite3"))
            built = build_local_worker_runtime(
                directory, FakeProvider(), provider_health_store=store,
            )
            self.assertIs(built.provider_health_store, store)

    def test_factory_binds_owner_and_approval_to_trusted_host_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(
                directory, FakeProvider(), owner_actor_id="desktop-account-42",
                approval_session_id="authenticated-session-abc",
            )
            self.assertEqual(built.operator_actor_id, "desktop-account-42")
            self.assertEqual(built.approval_session_id, "authenticated-session-abc")
            self.assertTrue(built.runtime._allowed(
                "desktop-account-42", "task:approve", "task-1",
            ))
            self.assertFalse(built.runtime._allowed(
                LOCAL_OPERATOR_ACTOR, "task:approve", "task-1",
            ))
            self.assertEqual(
                built.runtime.learning_owner_resolver(None), "desktop-account-42",
            )
            self.assertEqual(
                built.learning_service.get_consent("desktop-account-42"),
                {"local_learning": False, "model_training": False},
            )

    def test_factory_rejects_invalid_trusted_owner_or_session(self):
        with tempfile.TemporaryDirectory() as directory:
            for owner in ("", "  ", "x" * 201, "bad\nowner"):
                with self.subTest(owner=owner):
                    with self.assertRaises(ValueError):
                        build_local_worker_runtime(
                            directory, FakeProvider(), owner_actor_id=owner,
                        )
            with self.assertRaises(ValueError):
                build_local_worker_runtime(
                    directory, FakeProvider(), approval_session_id="bad\x00session",
                )

    def test_local_learning_shares_owner_erasure_fence(self):
        from core.owner_erasure_fence import OwnerErasureFence, OwnerErasureTombstoned

        with tempfile.TemporaryDirectory() as directory:
            fence = OwnerErasureFence(Path(directory) / "owner-erasure.sqlite3")
            built = build_local_worker_runtime(
                directory, FakeProvider(), owner_actor_id="desktop-account-42",
                erasure_fence=fence,
            )
            built.learning_service.set_consent(
                "desktop-account-42", local_learning=True,
                model_training=False, confirm=True,
            )
            self.assertTrue(built.learning_service.record_task_outcome(
                "desktop-account-42", "success",
            ))
            fence.create_tombstone(
                owner_id="desktop-account-42", request_id="local-learning-erasure",
            )
            with self.assertRaises(OwnerErasureTombstoned):
                built.learning_service.get_consent("desktop-account-42")
            with self.assertRaises(OwnerErasureTombstoned):
                built.learning_service.record_task_outcome(
                    "desktop-account-42", "failure",
                )
            built.learning_service.delete_owner("desktop-account-42")
            self.assertEqual(
                built.learning_service.experience_store_for_owner(
                    "desktop-account-42",
                ).summary()["total"],
                0,
            )

    def test_local_learning_requires_explicit_owner_consent(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            self.assertFalse(built.learning_service.get_consent(LOCAL_OPERATOR_ACTOR)["local_learning"])
            enabled = built.learning_service.set_consent(
                LOCAL_OPERATOR_ACTOR,
                local_learning=True,
                model_training=False,
                confirm=True,
            )
            self.assertEqual(enabled, {"local_learning": True, "model_training": False})
            self.assertEqual(
                built.learning_service.get_consent(LOCAL_OPERATOR_ACTOR),
                {"local_learning": True, "model_training": False},
            )
            self.assertEqual(
                built.runtime.learning_owner_resolver(None),
                LOCAL_OPERATOR_ACTOR,
            )

    def test_local_runtime_accepts_per_specialist_provider_preferences(self):
        class RoutedManager:
            def __init__(self):
                self.selected = FakeProvider()
                self.calls = []
            def create_selected_adapter(self):
                return self.selected
            def create_routed_adapter(self, *, required, preference, allow_cloud):
                self.calls.append((required, preference, allow_cloud))
                return FakeProvider()

        manager = RoutedManager()
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(
                directory,
                provider_manager=manager,
                provider_preferences={
                    "research": ("ollama",),
                    "coding": ("openai",),
                },
                allow_cloud=True,
            )
            self.assertEqual(
                set(built.supervisor.worker.handlers),
                {"research", "coding", "testing", "reporting"}
                | {item.agent_id for item in specialist_catalog()},
            )
            self.assertEqual(manager.calls, [
                (("text",), ("ollama",), True),
                (("text",), ("openai",), True),
            ])

    def test_local_runtime_requires_cloud_opt_in_for_selected_cloud_provider(self):
        from yuki_providers import ProviderManager
        manager = ProviderManager(
            config={"provider": "openai"},
            environ={"OPENAI_API_KEY": "test-only-key"},
        )
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(LookupError):
                build_local_worker_runtime(directory, provider_manager=manager)
            built = build_local_worker_runtime(
                directory, provider_manager=manager, allow_cloud=True,
            )
            self.assertEqual(
                set(built.supervisor.worker.handlers),
                {"research", "coding", "testing", "reporting"}
                | {item.agent_id for item in specialist_catalog()},
            )

    def test_local_runtime_rejects_ambiguous_provider_configuration(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                build_local_worker_runtime(directory)
            with self.assertRaises(ValueError):
                build_local_worker_runtime(
                    directory, FakeProvider(), provider_manager=object(),
                )
            with self.assertRaises(ValueError):
                build_local_worker_runtime(
                    directory, FakeProvider(), provider_preferences={"research": ("ollama",)},
                )

    def test_operator_approval_is_allowed_and_session_is_ephemeral(self):
        with tempfile.TemporaryDirectory() as directory:
            first = build_local_worker_runtime(directory, FakeProvider())
            second = build_local_worker_runtime(directory, FakeProvider())
            self.assertTrue(first.runtime._allowed(
                LOCAL_OPERATOR_ACTOR, "task:approve", "task-1",
            ))
            self.assertNotEqual(first.approval_session_id, second.approval_session_id)
            self.assertGreaterEqual(len(first.approval_session_id), 32)

    def test_local_operator_can_cancel_a_plan_through_authorized_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            plan = built.coordinator.submit(
                actor_id=LOCAL_OPERATOR_ACTOR,
                idempotency_key="local-plan-cancel",
                subtasks=[SubtaskSpec("research", "Collect public sources", ("research",))],
            )
            plan = built.coordinator.advance(
                actor_id=LOCAL_OPERATOR_ACTOR, plan_id=plan.plan_id,
            )
            task_id = plan.subtasks[0].task_id
            cancelled = built.coordinator.cancel_plan(
                actor_id=LOCAL_OPERATOR_ACTOR, plan_id=plan.plan_id,
            )
            self.assertEqual(cancelled.subtasks[0].status, "cancelled")
            self.assertEqual(
                built.runtime.get(actor_id=LOCAL_OPERATOR_ACTOR, task_id=task_id).state,
                "cancelled",
            )

    def test_operator_can_list_but_unknown_actor_is_denied(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            self.assertEqual(
                built.runtime.list_task_summaries(actor_id=LOCAL_OPERATOR_ACTOR),
                [],
            )
            with self.assertRaises(PermissionError):
                built.runtime.list_task_summaries(actor_id="untrusted-user")

    def test_worker_service_is_not_granted_operator_listing(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            with self.assertRaises(PermissionError):
                built.runtime.list_task_summaries(actor_id=WORKER_SERVICE_ACTOR)

    def test_coordinator_dispatches_to_matching_provider_specialist_but_requires_approval(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            plan = built.coordinator.submit(
                actor_id=LOCAL_OPERATOR_ACTOR,
                idempotency_key="local-coordinator-test",
                subtasks=[
                    SubtaskSpec(
                        subtask_id="research-brief",
                        description="Summarize the supplied requirements",
                        required_capabilities=("research",),
                    )
                ],
            )
            plan = built.coordinator.advance(
                actor_id=LOCAL_OPERATOR_ACTOR, plan_id=plan.plan_id,
            )
            subtask = plan.subtasks[0]
            self.assertEqual(subtask.agent_id, "research")
            self.assertIsNotNone(subtask.task_id)
            task = built.runtime.get(
                actor_id=LOCAL_OPERATOR_ACTOR, task_id=subtask.task_id,
            )
            self.assertEqual(task.state, "queued")
            self.assertIsNone(built.supervisor.worker.run_once())
            self.assertEqual(
                built.runtime.get(
                    actor_id=LOCAL_OPERATOR_ACTOR, task_id=subtask.task_id,
                ).state,
                "queued",
            )


    def test_natural_language_plan_routes_into_local_specialist_dag(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            proposed = Planner(max_steps=10).decompose(
                "Research and build a secure app, then test and report results"
            )
            plan = built.coordinator.submit(
                actor_id=LOCAL_OPERATOR_ACTOR,
                idempotency_key="planner-integration",
                subtasks=[
                    SubtaskSpec(
                        subtask_id=item.task_id,
                        description=item.description,
                        required_capabilities=item.required_capabilities,
                        depends_on=item.depends_on,
                        requires_approval=item.requires_approval,
                    )
                    for item in proposed
                ],
            )
            plan = built.coordinator.advance(
                actor_id=LOCAL_OPERATOR_ACTOR, plan_id=plan.plan_id,
            )
            by_id = {item.subtask_id: item for item in plan.subtasks}
            self.assertEqual(by_id["research"].agent_id, "research")
            self.assertIsNotNone(by_id["research"].task_id)
            self.assertIsNone(by_id["implementation"].task_id)
            self.assertIsNone(by_id["verification"].task_id)
            self.assertIsNone(by_id["summary"].task_id)
            self.assertEqual(by_id["implementation"].depends_on, ("research",))

    def test_local_supervisor_uses_bounded_parallelism(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider(), max_workers=3)
            self.assertEqual(built.supervisor.max_workers, 3)
            with self.assertRaises(ValueError):
                build_local_worker_runtime(directory, FakeProvider(), max_workers=5)

    def test_close_releases_worker_owned_provider_resources_once(self):
        class ClosableProvider(FakeProvider):
            def __init__(self):
                self.close_calls = 0
            def close(self):
                self.close_calls += 1

        provider = ClosableProvider()
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, provider)
            built.close()
            built.close()
        self.assertEqual(provider.close_calls, 1)

    def test_cycle_limit_is_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                build_local_worker_runtime(
                    directory, FakeProvider(), max_tasks_per_cycle=11,
                )


if __name__ == "__main__":
    unittest.main()

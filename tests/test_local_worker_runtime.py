import tempfile
import unittest
import threading
from unittest.mock import patch
from pathlib import Path

from automation.agent_coordinator import SubtaskSpec
from core.planner import Planner

from automation.local_worker_runtime import (
    LocalWorkerController,
    LOCAL_OPERATOR_ACTOR,
    WORKER_SERVICE_ACTOR,
    build_local_worker_runtime,
)


class FakeProvider:
    def probe(self):
        return True

    def is_available(self):
        return True

    def generate(self, prompt):
        return "bounded specialist output"


class LocalWorkerRuntimeTests(unittest.TestCase):
    def test_factory_shares_runtime_and_builds_all_specialists(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(Path(directory), FakeProvider())
            self.assertIs(built.supervisor.runtime, built.runtime)
            self.assertEqual(built.operator_actor_id, LOCAL_OPERATOR_ACTOR)
            self.assertEqual(
                set(built.supervisor.worker.handlers),
                {"research", "coding", "testing", "reporting"},
            )
            self.assertTrue((Path(directory) / "yuki_tasks.sqlite3").exists())
            self.assertTrue((Path(directory) / "yuki_agent_health.sqlite3").exists())
            self.assertTrue((Path(directory) / "yuki_provider_health.sqlite3").exists())
            self.assertIs(built.supervisor.agent_health_store, built.health)
            self.assertEqual(built.health.snapshot(), ())
            self.assertEqual(built.controller.status()["status"], "stopped")
            self.assertTrue(built.controller.start())
            self.assertFalse(built.controller.start())
            self.assertTrue(built.controller.stop(timeout_seconds=2.0))
            self.assertEqual(built.controller.status()["status"], "stopped")

    def test_direct_provider_execution_requires_explicit_fresh_health_probe(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            handler = built.supervisor.worker.handlers["research"]
            with self.assertRaisesRegex(RuntimeError, "health gate is closed"):
                handler("Collect public sources")
            self.assertTrue(built.probe_provider_health())
            self.assertEqual(handler("Collect public sources"), "bounded specialist output")
            snapshot = built.provider_health.snapshot()
            self.assertEqual(len(snapshot), 1)
            self.assertTrue(snapshot[0]["available"])
            self.assertEqual(snapshot[0]["outcome_count"], 1)
            self.assertEqual(snapshot[0]["success_rate"], 1.0)

    def test_provider_probe_failure_fails_closed(self):
        class UnavailableProvider(FakeProvider):
            def probe(self):
                return False

            def is_available(self):
                return False

        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, UnavailableProvider())
            self.assertFalse(built.probe_provider_health())
            with self.assertRaisesRegex(RuntimeError, "health gate is closed"):
                built.supervisor.worker.handlers["research"]("Collect public sources")

    def test_health_aware_dispatch_preserves_offline_durable_plans(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(
                directory, FakeProvider(), health_aware_routing=True,
            )
            plan = built.coordinator.submit(
                actor_id=LOCAL_OPERATOR_ACTOR,
                idempotency_key="offline-health-aware-plan",
                subtasks=[SubtaskSpec("research", "Collect public sources", ("research",))],
            )
            self.assertIsNone(plan.subtasks[0].task_id)
            with self.assertRaisesRegex(ValueError, "no healthy specialist"):
                built.coordinator.advance(
                    actor_id=LOCAL_OPERATOR_ACTOR, plan_id=plan.plan_id,
                )
            self.assertEqual(
                built.coordinator.get_plan(
                    actor_id=LOCAL_OPERATOR_ACTOR, plan_id=plan.plan_id,
                ).subtasks[0].status,
                "pending",
            )
            self.assertTrue(built.probe_provider_health())
            advanced = built.coordinator.advance(
                actor_id=LOCAL_OPERATOR_ACTOR, plan_id=plan.plan_id,
            )
            self.assertIsNotNone(advanced.subtasks[0].task_id)
            self.assertEqual(advanced.subtasks[0].status, "queued")
            self.assertEqual(built.controller.status()["status"], "stopped")

    def test_dynamic_specialist_alias_manifest_activation_dispatch_and_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(
                Path(directory), FakeProvider(),
                trusted_specialist_handler_roles={"translator": "research"},
                specialist_reviewer_id="independent-reviewer",
                specialist_reviewer_token="r" * 40,
            )
            self.assertTrue(built.probe_provider_health())
            submitted = built.manifest_store.submit(
                owner_id="manifest-submitter",
                manifest={
                    "agent_id": "translator", "name": "Translator",
                    "version": "1.0.0", "capabilities": ["research"],
                    "action": "emit", "permissions": [],
                },
            )
            approved = built.manifest_store.review(
                reviewer_id="independent-reviewer", reviewer_token="r" * 40,
                agent_id="translator",
                version="1.0.0", expected_digest=submitted["digest"],
                approve=True,
            )
            built.activate_specialist(
                actor_id=LOCAL_OPERATOR_ACTOR, agent_id="translator",
                version="1.0.0", expected_digest=approved["digest"],
            )
            plan = built.coordinator.submit(
                actor_id=LOCAL_OPERATOR_ACTOR,
                idempotency_key="dynamic-translator-end-to-end",
                subtasks=[
                    SubtaskSpec(
                        "translate", "Translate supplied text into French",
                        ("research",), requires_approval=False,
                    )
                ],
            )
            plan = built.coordinator.advance(
                actor_id=LOCAL_OPERATOR_ACTOR, plan_id=plan.plan_id,
            )
            task_id = plan.subtasks[0].task_id
            self.assertIsNotNone(task_id)
            result = built.supervisor.worker.run_once()
            self.assertEqual(result.task_id, task_id)
            self.assertEqual(result.state, "succeeded")
            self.assertEqual(result.result["specialist"], "translator")
            self.assertEqual(result.result["output"], "bounded specialist output")
            self.assertEqual(
                result.result["provenance"]["evidence_basis"],
                "supplied_material_only",
            )
            self.assertFalse(result.result["provenance"]["verified_externally"])
            self.assertEqual(result.result["execution"], "text-only")
            self.assertIsNotNone(
                built.manifest_store.get(
                    agent_id="translator", version="1.0.0",
                )
            )
            self.assertEqual(
                built.activation_registry.get_active(agent_id="translator")["digest"],
                approved["digest"],
            )

    def test_revocation_during_handler_execution_prevents_stale_completion(self):
        from automation.agent_activation import TrustedHandlerBinding

        entered = threading.Event()
        release = threading.Event()

        def blocking_handler(_):
            entered.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test handler release timed out")
            return "result produced after revocation"

        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(
                directory, FakeProvider(),
                specialist_reviewer_id="reviewer",
                specialist_reviewer_token="r" * 40,
                trusted_specialist_handlers={
                    "translator": TrustedHandlerBinding(
                        blocking_handler, frozenset({"translate"}), frozenset(),
                    )
                },
            )
            submitted = built.manifest_store.submit(
                owner_id="manifest-owner",
                manifest={
                    "agent_id": "translator", "name": "Translator",
                    "version": "1.0.0", "capabilities": ["translate"],
                    "action": "emit", "permissions": [],
                },
            )
            approved = built.manifest_store.review(
                reviewer_id="reviewer", reviewer_token="r" * 40,
                agent_id="translator", version="1.0.0",
                expected_digest=submitted["digest"], approve=True,
            )
            built.activate_specialist(
                actor_id=LOCAL_OPERATOR_ACTOR, agent_id="translator",
                version="1.0.0", expected_digest=approved["digest"],
            )
            plan = built.coordinator.submit(
                actor_id=LOCAL_OPERATOR_ACTOR,
                idempotency_key="revoke-during-handler",
                subtasks=[
                    SubtaskSpec(
                        "translate", "Translate supplied text",
                        ("translate",), requires_approval=False,
                    )
                ],
            )
            plan = built.coordinator.advance(
                actor_id=LOCAL_OPERATOR_ACTOR, plan_id=plan.plan_id,
            )
            task_id = plan.subtasks[0].task_id
            result_holder = []
            worker_thread = threading.Thread(
                target=lambda: result_holder.append(built.supervisor.worker.run_once()),
            )
            worker_thread.start()
            self.assertTrue(entered.wait(timeout=3))
            built.revoke_specialist(
                actor_id=LOCAL_OPERATOR_ACTOR, reviewer_id="reviewer",
                reviewer_token="r" * 40, agent_id="translator",
                version="1.0.0", expected_digest=approved["digest"],
            )
            release.set()
            worker_thread.join(timeout=5)
            self.assertFalse(worker_thread.is_alive())
            self.assertEqual(len(result_holder), 1)
            self.assertEqual(result_holder[0].task_id, task_id)
            self.assertEqual(result_holder[0].state, "failed")
            self.assertIsNone(result_holder[0].result)

    def test_controller_stop_is_idempotent_when_not_running(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            self.assertTrue(built.controller.stop())
            with self.assertRaises(ValueError):
                built.controller.stop(timeout_seconds=0)

    def test_controller_reports_supervisor_authorization_failure(self):
        class StoppedSupervisor:
            def run_forever(self, *, stop_event):
                return type("Health", (), {
                    "stopped_reason": "authorization_failed",
                    "last_error_code": "authorization_denied",
                })()

        controller = LocalWorkerController(StoppedSupervisor())
        self.assertTrue(controller.start())
        self.assertTrue(controller.stop(timeout_seconds=2.0))
        status = controller.status()
        self.assertEqual(status["status"], "failed")
        self.assertFalse(status["thread_alive"])
        self.assertEqual(status["last_error_code"], "worker_authorization_failed")
        self.assertEqual(status["stopped_reason"], "authorization_failed")

    def test_controller_reports_consecutive_worker_errors(self):
        class StoppedSupervisor:
            def run_forever(self, *, stop_event):
                return type("Health", (), {
                    "stopped_reason": "consecutive_error_limit",
                    "last_error_code": "worker_cycle_failed",
                })()

        controller = LocalWorkerController(StoppedSupervisor())
        self.assertTrue(controller.start())
        self.assertTrue(controller.stop(timeout_seconds=2.0))
        status = controller.status()
        self.assertEqual(status["status"], "failed")
        self.assertEqual(status["last_error_code"], "worker_error_limit_reached")
        self.assertEqual(status["stopped_reason"], "consecutive_error_limit")

    def test_controller_reports_clean_supervisor_stop(self):
        class StoppedSupervisor:
            def run_forever(self, *, stop_event):
                return type("Health", (), {
                    "stopped_reason": "stop_requested",
                    "last_error_code": None,
                })()

        controller = LocalWorkerController(StoppedSupervisor())
        self.assertTrue(controller.start())
        self.assertTrue(controller.stop(timeout_seconds=2.0))
        self.assertEqual(controller.status()["status"], "stopped")
        self.assertIsNone(controller.status()["last_error_code"])
        self.assertEqual(controller.status()["stopped_reason"], "stop_requested")

    def test_controller_reports_thread_start_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            with patch("threading.Thread.start", side_effect=RuntimeError("host thread limit")):
                with self.assertRaisesRegex(RuntimeError, "worker thread could not be started"):
                    built.controller.start()
            status = built.controller.status()
            self.assertEqual(status["status"], "failed")
            self.assertFalse(status["thread_alive"])
            self.assertEqual(status["last_error_code"], "worker_thread_start_failed")

    def test_local_runtime_accepts_per_specialist_provider_preferences(self):
        class RoutedManager:
            def __init__(self):
                self.selected = FakeProvider()
                self.calls = []
                self.probed = []
            def probe_provider(self, provider_id):
                self.probed.append(provider_id)
                return True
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
                {"research", "coding", "testing", "reporting"},
            )
            self.assertEqual(manager.calls, [
                (("text",), ("ollama",), True),
                (("text",), ("openai",), True),
            ])
            self.assertFalse(
                built.provider_health.provider_available("ollama")
            )
            self.assertTrue(built.probe_provider_health())
            self.assertEqual(manager.probed, ["ollama", "openai"])
            for agent_id, provider_id in (("research", "ollama"), ("coding", "openai")):
                self.assertTrue(built.provider_health.provider_available(provider_id))
                handler = built.supervisor.worker.handlers[agent_id]
                self.assertEqual(handler("bounded request"), "bounded specialist output")

    def test_local_runtime_requires_cloud_opt_in_for_selected_cloud_provider(self):
        from yuki_providers import ProviderManager
        manager = ProviderManager(environ={"YUKI_PROVIDER": "openai", "OPENAI_API_KEY": "test-only-key"})
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(LookupError):
                build_local_worker_runtime(directory, provider_manager=manager)
            built = build_local_worker_runtime(
                directory, provider_manager=manager, allow_cloud=True,
            )
            self.assertEqual(
                set(built.supervisor.worker.handlers),
                {"research", "coding", "testing", "reporting"},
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

    def test_local_operator_can_manage_specialist_registration_and_enabled_state(self):
        from automation.agent_coordinator import SpecialistAgent

        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            registered = SpecialistAgent(
                "translator", "Translation Specialist",
                frozenset({"translate"}), "emit",
            )
            built.coordinator.register_agent(
                actor_id=LOCAL_OPERATOR_ACTOR, agent=registered,
            )
            disabled = built.coordinator.set_agent_enabled(
                actor_id=LOCAL_OPERATOR_ACTOR,
                agent_id="translator",
                enabled=False,
            )
            self.assertFalse(disabled.enabled)
            enabled = built.coordinator.set_agent_enabled(
                actor_id=LOCAL_OPERATOR_ACTOR,
                agent_id="translator",
                enabled=True,
            )
            self.assertTrue(enabled.enabled)
            listed = built.coordinator.list_agents(actor_id=LOCAL_OPERATOR_ACTOR)
            self.assertIn("translator", {item["agent_id"] for item in listed})

    def test_host_role_binding_exposes_only_bounded_builtin_capabilities(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(
                directory, FakeProvider(),
                trusted_specialist_handler_roles={"translator": "research"},
            )
            binding = built.activation_registry.handler_bindings["translator"]
            self.assertEqual(
                binding.capabilities, frozenset({"research", "research-analyst"}),
            )
            self.assertEqual(binding.permissions, frozenset())
            self.assertIs(
                binding.handler, built.supervisor.worker.handlers["research"],
            )
            self.assertEqual(
                built.provider_by_agent["translator"],
                built.provider_by_agent["research"],
            )
            self.assertNotIn("translator", built.supervisor.worker.handlers)

    def test_host_role_binding_rejects_unknown_roles_and_reserved_ids(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "role_not_allowed"):
                build_local_worker_runtime(
                    directory, FakeProvider(),
                    trusted_specialist_handler_roles={"translator": "shell"},
                )
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "reserved"):
                build_local_worker_runtime(
                    directory, FakeProvider(),
                    trusted_specialist_handler_roles={"research": "research"},
                )

    def test_local_runtime_activates_only_reviewed_host_bound_specialists(self):
        from automation.agent_activation import TrustedHandlerBinding

        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(
                directory, FakeProvider(),
                specialist_reviewer_id="reviewer", specialist_reviewer_token="r" * 40,
                trusted_specialist_handlers={
                    "translator": TrustedHandlerBinding(
                        lambda _: "trusted translation",
                        frozenset({"translate"}), frozenset(),
                    )
                },
            )
            submitted = built.manifest_store.submit(
                owner_id="manifest-owner",
                manifest={
                    "agent_id": "translator", "name": "Translation Specialist",
                    "version": "1.0.0", "capabilities": ["translate"],
                    "action": "emit", "permissions": [],
                },
            )
            approved = built.manifest_store.review(
                reviewer_id="reviewer", reviewer_token="r" * 40, agent_id="translator", version="1.0.0",
                expected_digest=submitted["digest"], approve=True,
            )
            activated = built.activate_specialist(
                actor_id=LOCAL_OPERATOR_ACTOR, agent_id="translator",
                version="1.0.0", expected_digest=approved["digest"],
            )
            self.assertEqual(activated["state"], "active")
            self.assertIsNotNone(built.activation_registry.resolve(agent_id="translator"))
            self.assertIn("translator", {
                item["agent_id"] for item in built.coordinator.list_agents(
                    actor_id=LOCAL_OPERATOR_ACTOR,
                )
            })
            deactivated = built.deactivate_specialist(
                actor_id=LOCAL_OPERATOR_ACTOR, agent_id="translator",
            )
            self.assertEqual(deactivated["state"], "inactive")
            self.assertIsNone(built.activation_registry.resolve(agent_id="translator"))
            self.assertFalse(
                next(item for item in built.coordinator.list_agents(
                    actor_id=LOCAL_OPERATOR_ACTOR,
                ) if item["agent_id"] == "translator")["enabled"]
            )

    def test_local_runtime_can_reactivate_a_deactivated_specialist(self):
        from automation.agent_activation import TrustedHandlerBinding

        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(
                directory, FakeProvider(),
                specialist_reviewer_id="reviewer", specialist_reviewer_token="r" * 40,
                trusted_specialist_handlers={
                    "translator": TrustedHandlerBinding(
                        lambda _: "trusted translation",
                        frozenset({"translate"}), frozenset(),
                    )
                },
            )
            submitted = built.manifest_store.submit(
                owner_id="manifest-owner",
                manifest={
                    "agent_id": "translator", "name": "Translation Specialist",
                    "version": "1.0.0", "capabilities": ["translate"],
                    "action": "emit", "permissions": [],
                },
            )
            approved = built.manifest_store.review(
                reviewer_id="reviewer", reviewer_token="r" * 40, agent_id="translator", version="1.0.0",
                expected_digest=submitted["digest"], approve=True,
            )
            kwargs = dict(
                actor_id=LOCAL_OPERATOR_ACTOR, agent_id="translator",
                version="1.0.0", expected_digest=approved["digest"],
            )
            built.activate_specialist(**kwargs)
            built.deactivate_specialist(
                actor_id=LOCAL_OPERATOR_ACTOR, agent_id="translator",
            )
            self.assertEqual(built.activate_specialist(**kwargs)["state"], "active")
            self.assertTrue(next(
                item for item in built.coordinator.list_agents(
                    actor_id=LOCAL_OPERATOR_ACTOR,
                ) if item["agent_id"] == "translator"
            )["enabled"])

    def test_manifest_revocation_disables_active_routing_pin(self):
        from automation.agent_activation import TrustedHandlerBinding

        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(
                directory, FakeProvider(),
                specialist_reviewer_id="reviewer", specialist_reviewer_token="r" * 40,
                trusted_specialist_handlers={
                    "translator": TrustedHandlerBinding(
                        lambda _: "trusted translation",
                        frozenset({"translate"}), frozenset(),
                    )
                },
            )
            submitted = built.manifest_store.submit(
                owner_id="manifest-owner",
                manifest={
                    "agent_id": "translator", "name": "Translator",
                    "version": "1.0.0", "capabilities": ["translate"],
                    "action": "emit", "permissions": [],
                },
            )
            approved = built.manifest_store.review(
                reviewer_id="reviewer", reviewer_token="r" * 40,
                agent_id="translator", version="1.0.0",
                expected_digest=submitted["digest"], approve=True,
            )
            built.activate_specialist(
                actor_id=LOCAL_OPERATOR_ACTOR, agent_id="translator",
                version="1.0.0", expected_digest=approved["digest"],
            )
            with self.assertRaises(PermissionError):
                built.revoke_specialist(
                    actor_id="untrusted", reviewer_id="reviewer",
                    reviewer_token="r" * 40, agent_id="translator",
                    version="1.0.0", expected_digest=approved["digest"],
                )
            revoked = built.revoke_specialist(
                actor_id=LOCAL_OPERATOR_ACTOR, reviewer_id="reviewer",
                reviewer_token="r" * 40, agent_id="translator",
                version="1.0.0", expected_digest=approved["digest"],
            )
            self.assertEqual(revoked["state"], "revoked")
            self.assertTrue(revoked["routing_deactivated"])
            self.assertIsNone(built.activation_registry.get_active(agent_id="translator"))
            self.assertIsNone(built.activation_registry.resolve(agent_id="translator"))
            self.assertFalse(next(
                item for item in built.coordinator.list_agents(
                    actor_id=LOCAL_OPERATOR_ACTOR,
                ) if item["agent_id"] == "translator"
            )["enabled"])
    def test_host_bindings_cannot_shadow_builtin_handlers(self):
        from automation.agent_activation import TrustedHandlerBinding

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(ValueError, "cannot_override_builtin"):
                build_local_worker_runtime(
                    directory, FakeProvider(),
                    trusted_specialist_handlers={
                        "research": TrustedHandlerBinding(
                            lambda _: "shadow", frozenset({"research"}), frozenset(),
                        )
                    },
                )

    def test_local_runtime_activation_rejects_untrusted_actor_and_unbound_manifest(self):
        from automation.agent_activation import TrustedHandlerBinding

        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(
                directory, FakeProvider(),
                specialist_reviewer_id="reviewer", specialist_reviewer_token="r" * 40,
                trusted_specialist_handlers={
                    "translator": TrustedHandlerBinding(
                        lambda _: "trusted", frozenset({"translate"}), frozenset(),
                    )
                },
            )
            submitted = built.manifest_store.submit(
                owner_id="manifest-owner",
                manifest={
                    "agent_id": "translator", "name": "Translation Specialist",
                    "version": "1.0.0", "capabilities": ["translate"],
                    "action": "emit", "permissions": [],
                },
            )
            approved = built.manifest_store.review(
                reviewer_id="reviewer", reviewer_token="r" * 40, agent_id="translator", version="1.0.0",
                expected_digest=submitted["digest"], approve=True,
            )
            with self.assertRaises(PermissionError):
                built.activate_specialist(
                    actor_id="untrusted", agent_id="translator", version="1.0.0",
                    expected_digest=approved["digest"],
                )
            unbound = built.manifest_store.submit(
                owner_id="manifest-owner",
                manifest={
                    "agent_id": "summarizer", "name": "Summarizer",
                    "version": "1.0.0", "capabilities": ["summarize"],
                    "action": "emit", "permissions": [],
                },
            )
            approved_unbound = built.manifest_store.review(
                reviewer_id="reviewer", reviewer_token="r" * 40, agent_id="summarizer", version="1.0.0",
                expected_digest=unbound["digest"], approve=True,
            )
            with self.assertRaisesRegex(Exception, "trusted_handler_not_configured"):
                built.activate_specialist(
                    actor_id=LOCAL_OPERATOR_ACTOR, agent_id="summarizer",
                    version="1.0.0", expected_digest=approved_unbound["digest"],
                )

    def test_untrusted_actor_cannot_manage_specialist_registry(self):
        from automation.agent_coordinator import SpecialistAgent

        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(directory, FakeProvider())
            with self.assertRaises(PermissionError):
                built.coordinator.register_agent(
                    actor_id="untrusted-user",
                    agent=SpecialistAgent(
                        "translator", "Translation Specialist",
                        frozenset({"translate"}), "emit",
                    ),
                )
            with self.assertRaises(PermissionError):
                built.coordinator.set_agent_enabled(
                    actor_id="untrusted-user",
                    agent_id="research",
                    enabled=False,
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

    def test_cycle_limit_is_bounded(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                build_local_worker_runtime(
                    directory, FakeProvider(), max_tasks_per_cycle=11,
                )


    def test_worker_service_is_cross_owner_only_for_lease_fenced_actions(self):
        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(Path(directory), FakeProvider())
            owner_hash = built.runtime.store.owner_digest(built.operator_actor_id)
            task = built.runtime.store.create(
                idempotency_key="owner-scoped-worker-test",
                workflow_name="specialist-test",
                definition=[{
                    "name": "emit",
                    "action": "emit",
                    "argument": "bounded input",
                    "requires_approval": True,
                }],
                owner_hash=owner_hash,
            )
            self.assertTrue(built.runtime._task_allowed(
                WORKER_SERVICE_ACTOR, "task:complete", task.run_id,
            ))
            self.assertTrue(built.runtime._task_allowed(
                WORKER_SERVICE_ACTOR, "task:lease:renew", task.run_id,
            ))
            self.assertFalse(built.runtime._task_allowed(
                "untrusted-actor", "task:complete", task.run_id,
            ))
            self.assertFalse(built.runtime._allowed(
                WORKER_SERVICE_ACTOR, "task:read:any", task.run_id,
            ))
            self.assertFalse(built.runtime._allowed(
                WORKER_SERVICE_ACTOR, "task:cancel:any", task.run_id,
            ))


    def test_direct_manifest_revocation_shares_specialist_execution_fence(self):
        import threading
        from automation.agent_activation import TrustedHandlerBinding

        with tempfile.TemporaryDirectory() as directory:
            built = build_local_worker_runtime(
                directory, FakeProvider(),
                specialist_reviewer_id="reviewer",
                specialist_reviewer_token="r" * 40,
                trusted_specialist_handlers={
                    "translator": TrustedHandlerBinding(
                        lambda _: "trusted", frozenset({"translate"}), frozenset(),
                    )
                },
            )
            submitted = built.manifest_store.submit(
                owner_id="manifest-owner",
                manifest={
                    "agent_id": "translator", "name": "Translator",
                    "version": "1.0.0", "capabilities": ["translate"],
                    "action": "emit", "permissions": [],
                },
            )
            approved = built.manifest_store.review(
                reviewer_id="reviewer", reviewer_token="r" * 40,
                agent_id="translator", version="1.0.0",
                expected_digest=submitted["digest"], approve=True,
            )
            self.assertIs(
                built.manifest_store._execution_lock,
                built.activation_registry._execution_lock,
            )
            started = threading.Event()
            completed = threading.Event()

            def revoke_directly():
                started.set()
                built.manifest_store.revoke(
                    reviewer_id="reviewer", reviewer_token="r" * 40,
                    agent_id="translator", version="1.0.0",
                    expected_digest=approved["digest"],
                )
                completed.set()

            with built.activation_registry.execution_guard():
                thread = threading.Thread(target=revoke_directly)
                thread.start()
                self.assertTrue(started.wait(1.0))
                self.assertFalse(completed.wait(0.05))
            thread.join(1.0)
            self.assertFalse(thread.is_alive())
            self.assertTrue(completed.is_set())


if __name__ == "__main__":
    unittest.main()


def test_local_worker_runtime_documents_borrowed_provider_lifecycle():
    import ast
    from pathlib import Path

    source = Path(__file__).resolve().parents[1].joinpath(
        "automation/local_worker_runtime.py"
    ).read_text(encoding="utf-8")
    module = ast.parse(source)
    runtime = next(
        node for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == "LocalWorkerRuntime"
    )
    builder = next(
        node for node in module.body
        if isinstance(node, ast.FunctionDef) and node.name == "build_local_worker_runtime"
    )
    assert "borrowed dependency" in ast.get_docstring(builder)
    assert "does not close" in ast.get_docstring(runtime)
    assert "stop" in ast.get_docstring(runtime)

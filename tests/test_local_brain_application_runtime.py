import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from automation.local_worker_runtime import LocalWorkerRuntime
from core.brain_runtime import BrainRuntime
from core.authorization import Principal
from automation.specialist_catalog import SpecialistIntentPlanner
from core.local_brain_application_runtime import (
    LocalBrainApplicationRuntime,
    build_local_brain_application_runtime,
)


class LocalBrainApplicationRuntimeTests(unittest.TestCase):
    def _workers(self):
        return LocalWorkerRuntime(
            runtime=object(), supervisor=object(),
            coordinator=SimpleNamespace(submit=Mock(), advance=Mock(), get_plan=Mock()),
            operator_actor_id="local-operator", approval_session_id="approval-session",
            learning_service=object(),
            agent_health_store=Mock(),
            provider_health_store=Mock(),
            activation_registry=None,
            learning_reconciliation_worker=Mock(),
            learning_reconciliation_supervisor=Mock(),
            recurring_automation_store=Mock(),
        )

    def test_factory_composes_manager_backed_workers_and_brain(self):
        manager = Mock()
        manager.current_provider.return_value = Mock()
        provider_runtime = Mock()
        provider_runtime.manager = manager
        provider_runtime.closed = False
        workers = self._workers()
        planner = Mock()
        specialist_planner = Mock()
        hosted = SimpleNamespace(
            activation_registry=object(), health_store=object(),
            provider_health_store=object(),
        )
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.local_brain_application_runtime.build_provider_application_runtime",
            return_value=provider_runtime,
        ) as build_provider, patch(
            "core.local_brain_application_runtime.build_hosted_specialist_runtime",
            return_value=hosted,
        ) as build_hosted, patch(
            "core.local_brain_application_runtime.build_local_worker_runtime",
            return_value=workers,
        ) as build_workers, patch(
            "core.local_brain_application_runtime.Planner", return_value=planner,
        ), patch(
            "core.local_brain_application_runtime.SpecialistIntentPlanner",
            return_value=specialist_planner,
        ):
            runtime = build_local_brain_application_runtime(
                {"workspace": directory, "max_agent_steps": 4},
                owner_actor_id="local-test-owner",
            )
        self.assertIsInstance(runtime, LocalBrainApplicationRuntime)
        self.assertIs(runtime.provider, manager.current_provider.return_value)
        self.assertIs(runtime.workers, workers)
        self.assertIs(runtime.brain._planner, specialist_planner)
        build_provider.assert_called_once()
        self.assertEqual(build_provider.call_args.kwargs["state_path"].name,
                         "provider-selection.json")
        build_workers.assert_called_once()
        self.assertEqual(build_workers.call_args.kwargs["owner_actor_id"], "local-test-owner")
        build_hosted.assert_called_once_with(Path(directory), provider_manager=manager)
        self.assertIs(build_workers.call_args.kwargs["activation_registry"], hosted.activation_registry)
        self.assertIs(build_workers.call_args.kwargs["agent_health_store"], hosted.health_store)
        self.assertIs(build_workers.call_args.kwargs["provider_health_store"], hosted.provider_health_store)
        self.assertEqual(
            build_workers.call_args.kwargs["erasure_fence"].database_path,
            str(__import__("pathlib").Path(directory) / "owner-erasure.sqlite3"),
        )


    def test_factory_passes_cloud_authorization_gateway_and_policy_to_provider_runtime(self):
        gateway, revision = object(), "policy-v1"
        principal = Principal(principal_id="owner-1", kind="human", permissions=frozenset({"provider:cloud_generate"}))
        provider_runtime = Mock()
        provider_runtime.manager.current_provider.return_value = Mock()
        provider_runtime.closed = False
        workers = self._workers()
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.local_brain_application_runtime.build_provider_application_runtime",
            return_value=provider_runtime,
        ) as build_provider, patch(
            "core.local_brain_application_runtime.build_local_worker_runtime",
            return_value=workers,
        ):
            build_local_brain_application_runtime(
                {"workspace": directory, "max_agent_steps": 4},
                cloud_authorization_gateway=gateway,
                cloud_principal=principal,
                cloud_policy_revision=revision,
            )
        kwargs = build_provider.call_args.kwargs
        self.assertIs(kwargs["cloud_authorization_gateway"], gateway)
        self.assertIs(kwargs["cloud_principal"], principal)
        self.assertEqual(kwargs["cloud_policy_revision"], revision)

    def test_factory_composes_specialist_intent_planner(self):
        provider_runtime = Mock()
        provider_runtime.manager.current_provider.return_value = Mock()
        provider_runtime.closed = False
        workers = self._workers()
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.local_brain_application_runtime.build_provider_application_runtime",
            return_value=provider_runtime,
        ), patch(
            "core.local_brain_application_runtime.build_local_worker_runtime",
            return_value=workers,
        ):
            runtime = build_local_brain_application_runtime(
                {"workspace": directory, "max_agent_steps": 4},
            )
        self.assertIsInstance(runtime.brain._planner, SpecialistIntentPlanner)
        tasks = runtime.brain._planner.decompose("Research the market size")
        research = next(task for task in tasks if task.task_id == "research")
        self.assertEqual(research.required_capabilities, ("market_research",))

    def test_factory_rejects_invalid_step_limit_before_provider_startup(self):
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.local_brain_application_runtime.build_provider_application_runtime"
        ) as build_provider:
            with self.assertRaisesRegex(ValueError, "1 to 10"):
                build_local_brain_application_runtime(
                    {"workspace": directory, "max_agent_steps": 11})
        build_provider.assert_not_called()

    def test_close_delegates_to_provider_owner(self):
        provider_runtime = Mock()
        provider_runtime.closed = False
        workers = self._workers()
        brain = BrainRuntime(Mock(), workers)
        runtime = LocalBrainApplicationRuntime(provider_runtime, workers, brain)
        runtime.close()
        provider_runtime.close.assert_called_once_with()

    def test_close_stops_worker_before_closing_provider_runtime(self):
        order = []
        class WorkerResources:
            def close(self):
                order.append("worker")
        class ProviderResources:
            closed = False
            def close(self):
                order.append("provider")
        workers = LocalWorkerRuntime(
            runtime=object(), supervisor=SimpleNamespace(worker=WorkerResources()),
            coordinator=SimpleNamespace(submit=Mock(), advance=Mock(), get_plan=Mock()),
            operator_actor_id="local-operator", approval_session_id="approval-session",
            learning_service=object(),
            agent_health_store=Mock(),
            provider_health_store=Mock(),
            activation_registry=None,
            learning_reconciliation_worker=Mock(),
            learning_reconciliation_supervisor=Mock(),
            recurring_automation_store=Mock(),
        )
        runtime = LocalBrainApplicationRuntime(
            ProviderResources(), workers, BrainRuntime(Mock(), workers),
        )
        runtime.close()
        runtime.close()
        self.assertEqual(order, ["worker", "provider"])
        self.assertTrue(runtime.closed)

    def test_close_failure_keeps_provider_open_and_can_be_retried(self):
        calls = []
        class WorkerResources:
            fail = True
            def close(self):
                calls.append("worker")
                if self.fail:
                    raise RuntimeError("temporary worker cleanup failure")
        class ProviderResources:
            closed = False
            def close(self):
                calls.append("provider")
        worker = WorkerResources()
        workers = LocalWorkerRuntime(
            runtime=object(), supervisor=SimpleNamespace(worker=worker),
            coordinator=SimpleNamespace(submit=Mock(), advance=Mock(), get_plan=Mock()),
            operator_actor_id="local-operator", approval_session_id="approval-session",
            learning_service=object(),
            agent_health_store=Mock(),
            provider_health_store=Mock(),
            activation_registry=None,
            learning_reconciliation_worker=Mock(),
            learning_reconciliation_supervisor=Mock(),
            recurring_automation_store=Mock(),
        )
        runtime = LocalBrainApplicationRuntime(
            ProviderResources(), workers, BrainRuntime(Mock(), workers),
        )
        with self.assertRaises(Exception):
            runtime.close()
        self.assertEqual(calls, ["worker"])
        self.assertFalse(runtime.closed)
        worker.fail = False
        runtime.close()
        self.assertEqual(calls, ["worker", "worker", "provider"])
        self.assertTrue(runtime.closed)

    def test_provider_is_unavailable_after_runtime_closes(self):
        provider_runtime = Mock()
        provider_runtime.closed = True
        manager = Mock()
        provider_runtime.manager = manager
        runtime = LocalBrainApplicationRuntime(
            provider_runtime, self._workers(), BrainRuntime(Mock(), self._workers()))
        with self.assertRaisesRegex(RuntimeError, "local_brain_application_runtime_closed"):
            _ = runtime.provider
        manager.current_provider.assert_not_called()

    def test_worker_startup_failure_closes_provider_runtime(self):
        provider_runtime = Mock()
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.local_brain_application_runtime.build_provider_application_runtime",
            return_value=provider_runtime,
        ), patch(
            "core.local_brain_application_runtime.build_local_worker_runtime",
            side_effect=RuntimeError("worker startup failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "worker startup failed"):
                build_local_brain_application_runtime(
                    {"workspace": directory, "max_agent_steps": 3})
        provider_runtime.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()

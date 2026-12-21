import tempfile
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from automation.local_worker_runtime import LocalWorkerRuntime
from automation.specialist_catalog import SpecialistIntentPlanner
from core.brain_runtime import BrainRuntime
from core.local_brain_application_runtime import (
    LocalBrainApplicationRuntime,
    build_local_brain_application_runtime,
)


class LocalBrainApplicationRuntimeTests(unittest.TestCase):
    def _workers(self):
        return LocalWorkerRuntime(
            runtime=object(),
            supervisor=Mock(),
            coordinator=SimpleNamespace(
                submit=Mock(), advance=Mock(), get_plan=Mock()
            ),
            operator_actor_id="local-operator",
            approval_session_id="approval-session",
        )

    def test_factory_composes_provider_workers_and_brain(self):
        provider = Mock()
        provider_runtime = Mock()
        provider_runtime.adapter.provider = provider
        provider_runtime.manager = Mock()
        provider_runtime.closed = False
        workers = self._workers()
        planner = Mock()
        hosted_specialists = SimpleNamespace(
            activation_registry=object(), health_store=object(),
            provider_health_store=object(),
        )
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.local_brain_application_runtime.build_provider_application_runtime",
            return_value=provider_runtime,
        ) as build_provider, patch(
            "core.local_brain_application_runtime.build_local_worker_runtime",
            return_value=workers,
        ) as build_workers, patch(
            "core.local_brain_application_runtime.build_hosted_specialist_runtime",
            return_value=hosted_specialists,
        ) as build_hosted, patch(
            "core.local_brain_application_runtime.Planner",
            return_value=planner,
        ):
            runtime = build_local_brain_application_runtime(
                {"workspace": directory, "max_agent_steps": 4},
            )

        self.assertIsInstance(runtime, LocalBrainApplicationRuntime)
        self.assertIs(runtime.provider, provider)
        self.assertIs(runtime.workers, workers)
        self.assertIs(runtime.brain._planner.planner, planner)
        build_provider.assert_called_once()
        self.assertEqual(build_provider.call_args.kwargs["state_path"].name,
                         "provider-selection.json")
        build_hosted.assert_called_once_with(
            Path(directory), provider_runtime.adapter,
            provider_manager=provider_runtime.manager,
        )
        build_workers.assert_called_once_with(
            Path(directory),
            provider_manager=provider_runtime.manager,
            activation_registry=hosted_specialists.activation_registry,
            agent_health_store=hosted_specialists.health_store,
            provider_health_store=hosted_specialists.provider_health_store,
            allow_cloud=False,
        )

    def test_brain_planner_is_wrapped_with_specialist_capability_routing(self):
        from core.planner import Planner

        planner = SpecialistIntentPlanner(Planner(max_steps=5))
        tasks = planner.decompose("Research the market size and customer demand")
        research = next(task for task in tasks if task.task_id == "research")
        self.assertEqual(research.required_capabilities, ("customer_research",))

    def test_factory_passes_explicit_cloud_opt_in_to_local_workers(self):
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.local_brain_application_runtime.build_provider_application_runtime",
        ) as build_provider, patch(
            "core.local_brain_application_runtime.build_hosted_specialist_runtime",
            return_value=SimpleNamespace(
                activation_registry=object(), health_store=object(),
                provider_health_store=object(),
            ),
        ), patch(
            "core.local_brain_application_runtime.build_local_worker_runtime",
            return_value=self._workers(),
        ) as build_workers, patch(
            "core.local_brain_application_runtime.Planner",
            return_value=Mock(),
        ):
            provider_runtime = Mock()
            provider_runtime.adapter.provider = Mock()
            provider_runtime.manager = Mock()
            provider_runtime.close = Mock()
            build_provider.return_value = provider_runtime
            build_local_brain_application_runtime(
                {"workspace": directory, "max_agent_steps": 4},
                allow_cloud=True,
            )
        self.assertIs(build_workers.call_args.kwargs["allow_cloud"], True)

    def test_factory_rejects_step_limit_above_planner_bound(self):
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.local_brain_application_runtime.build_provider_application_runtime"
        ) as build_provider:
            with self.assertRaisesRegex(ValueError, "1 to 10"):
                build_local_brain_application_runtime(
                    {"workspace": directory, "max_agent_steps": 11}
                )
        build_provider.assert_not_called()

    def test_close_delegates_to_provider_owner(self):
        provider_runtime = Mock()
        provider_runtime.closed = False
        workers = self._workers()
        runtime = LocalBrainApplicationRuntime(
            provider_runtime, workers,
            BrainRuntime(Mock(), self._workers()),
        )
        runtime.close()
        workers.supervisor.close.assert_called_once_with()
        provider_runtime.close.assert_called_once_with()
        self.assertTrue(runtime.closed)

    def test_all_service_access_is_rejected_after_application_close(self):
        provider_runtime = Mock()
        provider_runtime.closed = False
        workers = self._workers()
        runtime = LocalBrainApplicationRuntime(
            provider_runtime, workers, BrainRuntime(Mock(), workers),
        )
        runtime.close()
        for access in (
            lambda: runtime.provider,
            lambda: runtime.provider_runtime,
            lambda: runtime.workers,
            lambda: runtime.brain,
        ):
            with self.subTest(access=access):
                with self.assertRaisesRegex(
                    RuntimeError, "local_brain_application_runtime_closed"
                ):
                    access()

    def test_provider_is_unavailable_after_provider_runtime_closes(self):
        provider_runtime = Mock()
        provider_runtime.closed = True
        runtime = LocalBrainApplicationRuntime(
            provider_runtime, self._workers(),
            BrainRuntime(Mock(), self._workers()),
        )
        with self.assertRaisesRegex(RuntimeError, "local_brain_application_runtime_closed"):
            _ = runtime.provider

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
                    {"workspace": directory, "max_agent_steps": 3}
                )
        provider_runtime.close.assert_called_once_with()

    def test_brain_composition_failure_closes_workers_before_provider(self):
        events = []
        provider_runtime = Mock()
        provider_runtime.manager = Mock()
        provider_runtime.adapter = Mock()
        provider_runtime.close.side_effect = lambda: events.append("provider")
        workers = self._workers()
        workers.supervisor.close.side_effect = lambda: events.append("workers")
        hosted = SimpleNamespace(
            activation_registry=object(), health_store=object(),
            provider_health_store=object(),
        )
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.local_brain_application_runtime.build_provider_application_runtime",
            return_value=provider_runtime,
        ), patch(
            "core.local_brain_application_runtime.build_hosted_specialist_runtime",
            return_value=hosted,
        ), patch(
            "core.local_brain_application_runtime.build_local_worker_runtime",
            return_value=workers,
        ), patch(
            "core.local_brain_application_runtime.Planner",
            side_effect=RuntimeError("planner composition failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "planner composition failed"):
                build_local_brain_application_runtime(
                    {"workspace": directory, "max_agent_steps": 3}
                )
        self.assertEqual(events, ["workers", "provider"])
        workers.supervisor.close.assert_called_once_with()
        provider_runtime.close.assert_called_once_with()

    def test_factory_passes_trusted_cloud_authorization_context_to_provider_runtime(self):
        gateway, principal, revision = object(), object(), "policy-v1"
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.local_brain_application_runtime.build_provider_application_runtime",
        ) as build_provider, patch(
            "core.local_brain_application_runtime.build_local_worker_runtime",
            return_value=self._workers(),
        ), patch(
            "core.local_brain_application_runtime.build_hosted_specialist_runtime",
            return_value=SimpleNamespace(
                activation_registry=object(), health_store=object(),
                provider_health_store=object(),
            ),
        ), patch("core.local_brain_application_runtime.Planner", return_value=Mock()):
            provider_runtime = Mock()
            provider_runtime.adapter.provider = Mock()
            provider_runtime.manager = Mock()
            build_provider.return_value = provider_runtime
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

    def test_application_wrapper_failure_closes_workers_before_provider(self):
        events = []
        provider_runtime = Mock()
        provider_runtime.manager = Mock()
        provider_runtime.adapter = Mock()
        provider_runtime.close.side_effect = lambda: events.append("provider")
        workers = self._workers()
        workers.supervisor.close.side_effect = lambda: events.append("workers")
        hosted = SimpleNamespace(
            activation_registry=object(), health_store=object(),
            provider_health_store=object(),
        )
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.local_brain_application_runtime.build_provider_application_runtime",
            return_value=provider_runtime,
        ), patch(
            "core.local_brain_application_runtime.build_hosted_specialist_runtime",
            return_value=hosted,
        ), patch(
            "core.local_brain_application_runtime.build_local_worker_runtime",
            return_value=workers,
        ), patch(
            "core.local_brain_application_runtime.LocalBrainApplicationRuntime",
            side_effect=RuntimeError("application wrapper failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "application wrapper failed"):
                build_local_brain_application_runtime(
                    {"workspace": directory, "max_agent_steps": 3}
                )
        self.assertEqual(events, ["workers", "provider"])
        workers.supervisor.close.assert_called_once_with()
        provider_runtime.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()

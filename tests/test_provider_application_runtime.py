import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.authorization import Principal
from core.provider_application_runtime import (
    ProviderApplicationRuntime,
    build_provider_application_runtime,
)


class ProviderApplicationRuntimeTests(unittest.TestCase):
    def test_factory_builds_bounded_tool_denied_loop_and_manager(self):
        provider = Mock()
        manager = Mock()
        adapter = Mock(provider=provider, stream_model=Mock())
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.provider_application_runtime.create_provider", return_value=provider
        ), patch(
            "core.provider_application_runtime.ProviderAgentAdapter", return_value=adapter
        ), patch(
            "core.provider_application_runtime.ProviderRuntimeManager", return_value=manager
        ):
            runtime = build_provider_application_runtime(
                {"provider": "test"}, state_path=Path(directory) / "selection.json",
                environ={})
        self.assertIsInstance(runtime, ProviderApplicationRuntime)
        self.assertIs(runtime.adapter, adapter)
        self.assertIs(runtime.agent_loop.model, adapter)
        self.assertEqual(runtime.agent_loop.max_model_turns, 8)
        self.assertEqual(runtime.agent_loop.max_tool_calls, 1)
        self.assertEqual(runtime.agent_loop.max_duration_seconds, 120)
        runtime.close()
        manager.close.assert_called_once_with()
        provider.close.assert_called_once_with()

    def test_runtime_delegates_catalog_selection_and_close(self):
        manager = Mock()
        runtime = ProviderApplicationRuntime(manager, object(), object())
        self.assertEqual(runtime.catalog(), manager.catalog.return_value)
        self.assertEqual(runtime.select("openai"), manager.select.return_value)
        runtime.close()
        runtime.close()
        manager.close.assert_called_once_with()
        self.assertTrue(runtime.closed)
        with self.assertRaisesRegex(RuntimeError, "provider_application_runtime_closed"):
            runtime.catalog()

    def test_cloud_authority_reaches_initial_and_switched_hybrid_providers(self):
        gateway, revision = object(), "policy-v1"
        principal = Principal(principal_id="owner-1", kind="human", permissions=frozenset({"provider:cloud_generate"}))
        provider = Mock()
        manager = Mock()
        adapter = Mock(provider=provider, stream_model=Mock())
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.provider_application_runtime.create_provider", return_value=provider
        ) as create, patch(
            "core.provider_application_runtime.ProviderAgentAdapter", return_value=adapter
        ), patch(
            "core.provider_application_runtime.ProviderRuntimeManager", return_value=manager
        ) as manager_type:
            runtime = build_provider_application_runtime(
                {"provider": "hybrid"},
                state_path=Path(directory) / "selection.json",
                environ={},
                cloud_authorization_gateway=gateway,
                cloud_principal=principal,
                cloud_policy_revision=revision,
            )
            create.assert_called_once_with(
                {"provider": "hybrid"}, environ={},
                cloud_authorization_gateway=gateway,
                cloud_principal=principal,
                cloud_policy_revision=revision,
            )
            manager_type.call_args.kwargs["provider_factory"](
                {"provider": "hybrid"}, environ={}
            )
            self.assertEqual(create.call_count, 2)
            self.assertEqual(create.call_args.kwargs["cloud_authorization_gateway"], gateway)
            self.assertIs(create.call_args.kwargs["cloud_principal"], principal)
            self.assertEqual(create.call_args.kwargs["cloud_policy_revision"], revision)
            runtime.close()

    def test_non_hybrid_provider_switch_does_not_receive_cloud_authority(self):
        provider = Mock()
        manager = Mock()
        adapter = Mock(provider=provider, stream_model=Mock())
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.provider_application_runtime.create_provider", return_value=provider
        ) as create, patch(
            "core.provider_application_runtime.ProviderAgentAdapter", return_value=adapter
        ), patch(
            "core.provider_application_runtime.ProviderRuntimeManager", return_value=manager
        ) as manager_type:
            runtime = build_provider_application_runtime(
                {"provider": "hybrid"},
                state_path=Path(directory) / "selection.json",
                environ={},
                cloud_authorization_gateway=object(),
                cloud_principal=Principal(principal_id="owner-1", kind="human", permissions=frozenset({"provider:cloud_generate"})),
                cloud_policy_revision="policy-v1",
            )
            switched_factory = manager_type.call_args.kwargs["provider_factory"]
            switched_factory({"provider": "openai"}, environ={})
            self.assertEqual(create.call_args.kwargs, {"environ": {}})
            runtime.close()

    def test_cloud_authority_is_rejected_for_non_hybrid_initial_provider(self):
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.provider_application_runtime.create_provider"
        ) as create:
            with self.assertRaisesRegex(ValueError, "only valid for the hybrid provider"):
                build_provider_application_runtime(
                    {"provider": "openai"},
                    state_path=Path(directory) / "selection.json",
                    environ={},
                    cloud_authorization_gateway=object(),
                    cloud_principal=Principal(
                        principal_id="owner-1",
                        kind="human",
                        permissions=frozenset({"provider:cloud_generate"}),
                    ),
                    cloud_policy_revision="policy-v1",
                )
        create.assert_not_called()

    def test_manager_construction_failure_closes_initial_provider(self):
        provider = Mock()
        adapter = SimpleNamespace(provider=provider, stream_model=Mock())
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.provider_application_runtime.create_provider", return_value=provider
        ), patch(
            "core.provider_application_runtime.ProviderAgentAdapter", return_value=adapter
        ), patch(
            "core.provider_application_runtime.ProviderRuntimeManager",
            side_effect=RuntimeError("manager startup failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "manager startup failed"):
                build_provider_application_runtime(
                    {"provider": "test"}, state_path=Path(directory) / "selection.json",
                    environ={})
        provider.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()

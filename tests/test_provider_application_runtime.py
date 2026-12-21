import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.guarded_tool_runtime import GuardedToolRuntime
from core.provider_application_runtime import DenyAllTools
from core.structured_tool_protocol import StructuredToolProtocol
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
                environ={},
            )
        self.assertIsInstance(runtime, ProviderApplicationRuntime)
        self.assertIs(runtime.adapter, adapter)
        self.assertIs(runtime.agent_loop.model, adapter)
        self.assertEqual(runtime.agent_loop.max_model_turns, 8)
        self.assertEqual(runtime.agent_loop.max_tool_calls, 1)
        self.assertEqual(runtime.agent_loop.max_duration_seconds, 120)
        default_protocol = runtime.agent_loop.tool_protocol
        self.assertIsInstance(default_protocol, StructuredToolProtocol)
        self.assertEqual(default_protocol._runtime._tools, {})
        self.assertIsInstance(default_protocol._runtime._policy, DenyAllTools)
        self.assertFalse(default_protocol._runtime._policy.authorize_tool("knowledge.search"))
        runtime.close()
        manager.close.assert_called_once_with()
        provider.close.assert_called_once_with()

    def test_factory_uses_explicit_host_protocol_when_supplied(self):
        protocol = StructuredToolProtocol(GuardedToolRuntime({}, DenyAllTools()))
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
                {"provider": "test"},
                state_path=Path(directory) / "selection.json",
                environ={},
                tool_protocol=protocol,
            )
        self.assertIs(runtime.agent_loop.tool_protocol, protocol)
        runtime.close()

    def test_factory_rejects_untrusted_protocol_shape(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaisesRegex(TypeError, "StructuredToolProtocol"):
                build_provider_application_runtime(
                    {"provider": "test"},
                    state_path=Path(directory) / "selection.json",
                    environ={},
                    tool_protocol=object(),
                )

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

    def test_factory_retains_failed_startup_cleanup_for_retry(self):
        provider = Mock()
        manager = Mock()
        manager.close.side_effect = [RuntimeError("temporary close failure"), None]
        adapter = SimpleNamespace(provider=provider, stream_model=Mock())
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.provider_application_runtime.create_provider", return_value=provider
        ), patch(
            "core.provider_application_runtime.ProviderAgentAdapter", return_value=adapter
        ), patch(
            "core.provider_application_runtime.ProviderRuntimeManager", return_value=manager
        ), patch(
            "core.provider_application_runtime.AgentExecutionLoop",
            side_effect=RuntimeError("agent loop startup failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "agent loop startup failed") as caught:
                build_provider_application_runtime(
                    {"provider": "test"},
                    state_path=Path(directory) / "selection.json",
                    environ={},
                )

        lifecycle = caught.exception.yuki_cleanup_lifecycle
        self.assertFalse(lifecycle.closed)
        # The manager's first close failed, but the initial provider was still
        # closed and is not closed a second time during the retry.
        provider.close.assert_called_once_with()
        manager.close.assert_called_once_with()
        lifecycle.close()
        self.assertTrue(lifecycle.closed)
        manager.close.assert_has_calls([unittest.mock.call(), unittest.mock.call()])
        provider.close.assert_called_once_with()

    def test_cloud_authorization_context_reaches_initial_and_switched_hybrid_providers(self):
        gateway, principal, revision = object(), object(), "policy-v1"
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
                {"provider": "hybrid"}, state_path=Path(directory) / "selection.json",
                environ={}, cloud_authorization_gateway=gateway,
                cloud_principal=principal, cloud_policy_revision=revision,
            )
            create.assert_called_once_with(
                {"provider": "hybrid"}, environ={},
                cloud_authorization_gateway=gateway, cloud_principal=principal,
                cloud_policy_revision=revision,
            )
            switched_factory = manager_type.call_args.kwargs["provider_factory"]
            switched_factory({"provider": "hybrid"}, environ={})
            self.assertEqual(create.call_count, 2)
            self.assertEqual(create.call_args.kwargs["cloud_authorization_gateway"], gateway)
            self.assertEqual(create.call_args.kwargs["cloud_principal"], principal)
            self.assertEqual(create.call_args.kwargs["cloud_policy_revision"], revision)
            switched_factory({"provider": "offline"}, environ={})
            self.assertEqual(create.call_count, 3)
            self.assertEqual(create.call_args.kwargs, {"environ": {}})
            runtime.close()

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
                    environ={},
                )
        provider.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()

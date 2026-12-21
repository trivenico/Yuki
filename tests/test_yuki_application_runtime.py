import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from companion.memory import MemoryConsentStore
from core.owner_memory_service import OwnerMemoryService
from core.agent_execution_loop import AgentExecutionLoop
from core.resource_lifecycle import ResourceShutdownError
from core.yuki_application_runtime import (
    YukiApplicationRuntime,
    build_yuki_application_runtime,
)


class YukiApplicationRuntimeTests(unittest.TestCase):
    def test_factory_secures_missing_workspace_components_before_brain_startup(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory) / "private-parent" / "workspace"
            workspace_alias = Path(directory) / "unused" / ".." / "private-parent" / "workspace"
            startup_error = RuntimeError("stop after workspace setup")
            with patch(
                "core.yuki_application_runtime.build_local_brain_application_runtime",
                side_effect=startup_error,
            ) as build_brain:
                with self.assertRaisesRegex(RuntimeError, "stop after workspace setup"):
                    build_yuki_application_runtime({
                        "workspace": str(workspace_alias),
                        "max_agent_steps": 4,
                    })

            build_brain.assert_called_once()
            self.assertEqual(build_brain.call_args.kwargs["workspace"], workspace.resolve())
            self.assertTrue(workspace.is_dir())
            if os.name == "posix":
                self.assertEqual(workspace.stat().st_mode & 0o777, 0o700)
                self.assertEqual(workspace.parent.stat().st_mode & 0o777, 0o700)

    def _brain_runtime(self, events=None):
        events = events if events is not None else []
        provider = SimpleNamespace(generate_chat=Mock(return_value={"text": "hello", "tool_calls": {"tool_calls": []}}))
        return SimpleNamespace(
            provider=provider,
            brain=Mock(),
            workers=Mock(),
            close=Mock(side_effect=lambda: events.append("brain")),
        )

    def test_factory_composes_brain_and_conversations_with_shared_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            brain = self._brain_runtime()
            conversation = SimpleNamespace(
                owner_id="local-test-owner",
                conversations=Mock(),
                close=Mock(),
            )
            with patch(
                "core.yuki_application_runtime.build_local_brain_application_runtime",
                return_value=brain,
            ) as build_brain, patch(
                "core.yuki_application_runtime.load_or_create_local_owner_id",
                return_value="local-test-owner",
            ), patch(
                "core.yuki_application_runtime.build_conversation_application_runtime",
                return_value=conversation,
            ) as build_conversation:
                runtime = build_yuki_application_runtime({
                    "workspace": directory,
                    "max_agent_steps": 4,
                })

            self.assertIsInstance(runtime, YukiApplicationRuntime)
            self.assertIs(runtime.brain, brain.brain)
            self.assertIs(runtime.workers, brain.workers)
            self.assertIs(runtime.provider, brain.provider)
            self.assertIs(runtime.conversations, conversation.conversations)
            self.assertEqual(runtime.owner_id, "local-test-owner")
            build_brain.assert_called_once()
            kwargs = build_conversation.call_args.kwargs
            self.assertIsInstance(kwargs["agent_loop"], AgentExecutionLoop)
            self.assertEqual(kwargs["owner_id"], "local-test-owner")
            self.assertTrue(callable(kwargs["memory_for_owner"]))
            self.assertIs(kwargs["memory_for_owner"].__self__, runtime.memory_service)
            self.assertIsInstance(runtime.memory_service, OwnerMemoryService)
            self.assertEqual(
                runtime.memory_service.legacy_path.resolve(),
                (Path(directory) / "yuki_memory.json").resolve(),
            )
            self.assertIsInstance(runtime.memory_consent_store, MemoryConsentStore)

    def test_skills_are_optional_and_owned_by_shared_application_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            brain = self._brain_runtime()
            conversation = SimpleNamespace(
                owner_id="local-test-owner", conversations=Mock(), close=Mock(),
            )
            with patch(
                "core.yuki_application_runtime.build_local_brain_application_runtime",
                return_value=brain,
            ), patch(
                "core.yuki_application_runtime.load_or_create_local_owner_id",
                return_value="local-test-owner",
            ), patch(
                "core.yuki_application_runtime.build_conversation_application_runtime",
                return_value=conversation,
            ), patch("skills.registry.SkillRegistry.defaults") as defaults, patch(
                "core.agent.YukiCoreAgent"
            ) as agent_type:
                registry = Mock()
                registry.trusted_builtin_instances = {}
                defaults.return_value = registry
                agent = Mock()
                agent_type.return_value = agent
                approver = lambda _request: True
                runtime = build_yuki_application_runtime(
                    {"workspace": directory, "max_agent_steps": 4},
                    include_skills=True,
                    skill_approver=approver,
                )

            self.assertIs(runtime.agent, agent)
            self.assertIsNotNone(runtime.approved_skill_runtime)
            self.assertIsNotNone(runtime.skill_approval_audit)
            self.assertIsNotNone(runtime.external_skill_catalog)
            self.assertEqual(runtime.external_skill_catalog.list(), [])
            self.assertTrue(runtime.skill_approval_audit.verify_chain())
            defaults.assert_called_once()
            agent_type.assert_called_once()
            kwargs = agent_type.call_args.kwargs
            self.assertIs(kwargs["registry"], registry)
            from core.approved_skill_runtime import ApprovedSkillRuntime
            self.assertIsInstance(kwargs["approved_skill_runtime"], ApprovedSkillRuntime)
            self.assertIs(
                kwargs["approved_skill_runtime"].registry, registry
            )
            gate = kwargs["permission_gate"]
            self.assertTrue(gate.request("skill:test", "test approval", "low"))

    def test_skills_are_not_loaded_for_non_interactive_runtime_by_default(self):
        with tempfile.TemporaryDirectory() as directory:
            brain = self._brain_runtime()
            conversation = SimpleNamespace(
                owner_id="local-test-owner", conversations=Mock(), close=Mock(),
            )
            with patch(
                "core.yuki_application_runtime.build_local_brain_application_runtime",
                return_value=brain,
            ), patch(
                "core.yuki_application_runtime.load_or_create_local_owner_id",
                return_value="local-test-owner",
            ), patch(
                "core.yuki_application_runtime.build_conversation_application_runtime",
                return_value=conversation,
            ), patch("skills.registry.SkillRegistry.defaults") as defaults:
                runtime = build_yuki_application_runtime({
                    "workspace": directory, "max_agent_steps": 4,
                })
            self.assertIsNone(runtime.agent)
            defaults.assert_not_called()

    def test_conversation_startup_failure_rolls_back_brain_provider_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            brain = self._brain_runtime()
            with patch(
                "core.yuki_application_runtime.build_local_brain_application_runtime",
                return_value=brain,
            ), patch(
                "core.yuki_application_runtime.load_or_create_local_owner_id",
                return_value="local-test-owner",
            ), patch(
                "core.yuki_application_runtime.build_conversation_application_runtime",
                side_effect=RuntimeError("conversation startup failed"),
            ):
                with self.assertRaisesRegex(RuntimeError, "conversation startup failed"):
                    build_yuki_application_runtime({
                        "workspace": directory,
                        "max_agent_steps": 4,
                    })
            brain.close.assert_called_once_with()

    def test_application_wrapper_failure_closes_conversation_then_brain(self):
        with tempfile.TemporaryDirectory() as directory:
            events = []
            brain = self._brain_runtime(events)
            conversation = SimpleNamespace(
                owner_id="local-test-owner",
                conversations=Mock(),
                close=Mock(side_effect=lambda: events.append("conversation")),
            )
            with patch(
                "core.yuki_application_runtime.build_local_brain_application_runtime",
                return_value=brain,
            ), patch(
                "core.yuki_application_runtime.load_or_create_local_owner_id",
                return_value="local-test-owner",
            ), patch(
                "core.yuki_application_runtime.build_conversation_application_runtime",
                return_value=conversation,
            ), patch(
                "core.yuki_application_runtime.YukiApplicationRuntime",
                side_effect=RuntimeError("outer composition failed"),
            ):
                with self.assertRaisesRegex(RuntimeError, "outer composition failed"):
                    build_yuki_application_runtime({
                        "workspace": directory,
                        "max_agent_steps": 4,
                    })
            self.assertEqual(events, ["conversation", "brain"])
            conversation.close.assert_called_once_with()
            brain.close.assert_called_once_with()

    def test_startup_rollback_retains_failed_conversation_and_brain_for_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            events = []

            def flaky(name):
                calls = {"count": 0}
                def close():
                    calls["count"] += 1
                    events.append(name)
                    if calls["count"] == 1:
                        raise OSError(name + " temporary close failure")
                return close, calls

            brain_close, brain_calls = flaky("brain")
            conversation_close, conversation_calls = flaky("conversation")
            brain = self._brain_runtime()
            brain.close = Mock(side_effect=brain_close)
            conversation = SimpleNamespace(
                owner_id="local-test-owner", conversations=Mock(),
                close=Mock(side_effect=conversation_close),
            )
            startup_error = RuntimeError("outer composition failed")
            with patch(
                "core.yuki_application_runtime.build_local_brain_application_runtime",
                return_value=brain,
            ), patch(
                "core.yuki_application_runtime.load_or_create_local_owner_id",
                return_value="local-test-owner",
            ), patch(
                "core.yuki_application_runtime.build_conversation_application_runtime",
                return_value=conversation,
            ), patch(
                "core.yuki_application_runtime.YukiApplicationRuntime",
                side_effect=startup_error,
            ):
                with self.assertRaisesRegex(RuntimeError, "outer composition failed") as caught:
                    build_yuki_application_runtime({"workspace": directory, "max_agent_steps": 4})
            self.assertIs(caught.exception, startup_error)
            lifecycle = getattr(startup_error, "yuki_cleanup_lifecycle", None)
            self.assertIsNotNone(lifecycle)
            # A failed borrower close must retain the provider dependency.
            self.assertEqual(events, ["conversation"])
            with self.assertRaises(ResourceShutdownError):
                lifecycle.close()
            self.assertEqual(events, ["conversation", "conversation", "brain"])
            # The provider dependency remains owned until its own close succeeds.
            lifecycle.close()
            self.assertEqual(events, ["conversation", "conversation", "brain", "brain"])
            self.assertEqual((conversation_calls["count"], brain_calls["count"]), (2, 2))

    def test_close_releases_conversation_store_before_brain_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            events = []
            brain = self._brain_runtime(events)
            conversation = SimpleNamespace(
                owner_id="local-test-owner",
                conversations=Mock(),
                close=Mock(side_effect=lambda: events.append("conversation")),
            )
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            memory_service = OwnerMemoryService(
                Path(directory) / "owner-memory", consent,
            )
            runtime = YukiApplicationRuntime(
                brain, conversation, consent, memory_service,
            )
            runtime.close()
            runtime.close()
            self.assertEqual(events, ["conversation", "brain"])
            self.assertTrue(runtime.closed)
            conversation.close.assert_called_once_with()
            brain.close.assert_called_once_with()

    def test_closed_application_runtime_rejects_service_access(self):
        with tempfile.TemporaryDirectory() as directory:
            brain = self._brain_runtime()
            conversation = SimpleNamespace(
                owner_id="local-test-owner",
                conversations=Mock(),
                close=Mock(),
            )
            consent = MemoryConsentStore(Path(directory) / "consent.json")
            memory_service = OwnerMemoryService(
                Path(directory) / "owner-memory", consent,
            )
            runtime = YukiApplicationRuntime(
                brain, conversation, consent, memory_service,
            )
            runtime.close()

            for accessor in (
                lambda: runtime.brain,
                lambda: runtime.workers,
                lambda: runtime.provider,
                lambda: runtime.conversations,
                lambda: runtime.owner_id,
            ):
                with self.assertRaisesRegex(RuntimeError, "yuki_application_runtime_closed"):
                    accessor()

    def test_application_runtime_passes_trusted_cloud_authorization_to_brain(self):
        gateway, principal, revision = object(), object(), "policy-v1"
        brain = Mock()
        brain.provider = Mock()
        brain.workers = Mock()
        conversation = Mock()
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.yuki_application_runtime.build_local_brain_application_runtime",
            return_value=brain,
        ) as build_brain, patch(
            "core.yuki_application_runtime.build_conversation_application_runtime",
            return_value=conversation,
        ):
            build_yuki_application_runtime(
                {"workspace": directory, "max_agent_steps": 4},
                cloud_authorization_gateway=gateway,
                cloud_principal=principal,
                cloud_policy_revision=revision,
            )
        kwargs = build_brain.call_args.kwargs
        self.assertIs(kwargs["cloud_authorization_gateway"], gateway)
        self.assertIs(kwargs["cloud_principal"], principal)
        self.assertEqual(kwargs["cloud_policy_revision"], revision)

    def test_invalid_turn_bound_fails_before_brain_startup(self):
        with tempfile.TemporaryDirectory() as directory, patch(
            "core.yuki_application_runtime.build_local_brain_application_runtime"
        ) as build_brain:
            with self.assertRaisesRegex(ValueError, "1 to 10"):
                build_yuki_application_runtime({
                    "workspace": directory,
                    "max_agent_steps": 11,
                })
            build_brain.assert_not_called()


if __name__ == "__main__":
    unittest.main()

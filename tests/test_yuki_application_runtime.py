import tempfile
import hashlib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from companion.memory import MemoryConsentStore, OwnerMemoryContextFactory
from core.agent_execution_loop import AgentExecutionLoop
from core.yuki_application_runtime import (
    YukiApplicationRuntime,
    build_yuki_application_runtime,
)


class YukiApplicationRuntimeTests(unittest.TestCase):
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
            self.assertIsInstance(kwargs["memory_for_owner"], OwnerMemoryContextFactory)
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
            # The constructor mock does not execute YukiCoreAgent.__init__; verify
            # the real injection contract through the captured constructor kwargs below.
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
            # Invocation records identify the skill without storing its name or
            # arguments in clear text; the owner is hashed by the audit store.
            kwargs["approved_skill_runtime"].audit("weather.lookup", "completed")
            event = runtime.skill_approval_audit.list_events(limit=1)[0]
            self.assertEqual(event["event_type"], "executed")
            self.assertEqual(
                event["skill_id"],
                "skill:" + hashlib.sha256(b"weather.lookup").hexdigest(),
            )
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

    def test_close_releases_conversation_store_before_brain_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            events = []
            brain = self._brain_runtime(events)
            conversation = SimpleNamespace(
                owner_id="local-test-owner",
                conversations=Mock(),
                close=Mock(side_effect=lambda: events.append("conversation")),
            )
            runtime = YukiApplicationRuntime(
                brain,
                conversation,
                MemoryConsentStore(Path(directory) / "consent.json"),
            )
            runtime.close()
            runtime.close()
            self.assertEqual(events, ["conversation", "brain"])
            self.assertTrue(runtime.closed)
            conversation.close.assert_called_once_with()
            brain.close.assert_called_once_with()

    def test_composition_failure_closes_conversation_before_borrowed_provider(self):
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
                side_effect=RuntimeError("composition failed"),
            ):
                with self.assertRaisesRegex(RuntimeError, "composition failed"):
                    build_yuki_application_runtime({
                        "workspace": directory,
                        "max_agent_steps": 4,
                    })
            self.assertEqual(events, ["conversation", "brain"])
            conversation.close.assert_called_once_with()
            brain.close.assert_called_once_with()

    def test_conversation_cleanup_failure_retains_borrowed_provider(self):
        with tempfile.TemporaryDirectory() as directory:
            brain = self._brain_runtime()
            conversation = SimpleNamespace(
                owner_id="local-test-owner",
                conversations=Mock(),
                close=Mock(side_effect=RuntimeError("store close failed")),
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
                side_effect=RuntimeError("composition failed"),
            ):
                with self.assertRaisesRegex(RuntimeError, "conversation cleanup failed"):
                    build_yuki_application_runtime({
                        "workspace": directory,
                        "max_agent_steps": 4,
                    })
            conversation.close.assert_called_once_with()
            brain.close.assert_not_called()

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


    def test_conversation_close_failure_keeps_shared_provider_alive_for_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            events = []
            brain = self._brain_runtime(events)
            attempts = {"count": 0}

            def close_conversation():
                attempts["count"] += 1
                events.append("conversation")
                if attempts["count"] == 1:
                    raise OSError("temporary storage close failure")

            conversation = SimpleNamespace(
                owner_id="local-test-owner",
                conversations=Mock(),
                close=Mock(side_effect=close_conversation),
            )
            runtime = YukiApplicationRuntime(
                brain,
                conversation,
                MemoryConsentStore(Path(directory) / "consent.json"),
            )
            from core.resource_lifecycle import ResourceShutdownError
            with self.assertRaises(ResourceShutdownError):
                runtime.close()
            self.assertFalse(runtime.closed)
            brain.close.assert_not_called()
            self.assertEqual(events, ["conversation"])

            runtime.close()
            self.assertTrue(runtime.closed)
            self.assertEqual(events, ["conversation", "conversation", "brain"])
            self.assertEqual(conversation.close.call_count, 2)
            brain.close.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()

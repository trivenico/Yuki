import os
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from core.local_cli_runtime import build_local_conversation_runtime
from core.local_owner_identity import load_or_create_local_owner_id
from core.conversation_store import ConversationStore
from providers.offline import OfflineProvider


class FakeProvider:
    def __init__(self):
        self.calls = []
        self.close_count = 0

    def close(self):
        self.close_count += 1

    def generate_chat(self, *, messages, tools, tool_choice):
        self.calls.append((messages, tools, tool_choice))
        return {"text": "Persistent answer", "tool_calls": {"tool_calls": []}}


class LocalOwnerIdentityTests(unittest.TestCase):
    def test_identity_is_stable_and_private(self):
        with tempfile.TemporaryDirectory() as directory:
            first = load_or_create_local_owner_id(directory)
            second = load_or_create_local_owner_id(directory)
            self.assertEqual(first, second)
            self.assertTrue(first.startswith("local-"))
            if os.name != "nt":
                mode = (Path(directory) / "local-owner-id").stat().st_mode & 0o777
                self.assertEqual(mode, 0o600)

    def test_invalid_existing_identity_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "local-owner-id").write_text("not-an-owner\n", encoding="ascii")
            identity_path = Path(directory) / "local-owner-id"
            if os.name != "nt":
                identity_path.chmod(0o600)
            with self.assertRaisesRegex(RuntimeError, "invalid"):
                load_or_create_local_owner_id(directory)


class LocalCliRuntimeTests(unittest.TestCase):
    def test_invalid_agent_step_limit_is_rejected_before_provider_initialization(self):
        with tempfile.TemporaryDirectory() as directory:
            initialized = []
            with self.assertRaisesRegex(ValueError, "max_agent_steps"):
                build_local_conversation_runtime(
                    {"max_agent_steps": True, "workspace": directory},
                    provider_factory=lambda config: initialized.append(True),
                    owner_id_factory=lambda: "local-test-owner-identity-000000000000",
                )
            self.assertEqual(initialized, [])

    def test_invalid_owner_identity_is_rejected_before_provider_initialization(self):
        initialized = []
        with self.assertRaisesRegex(ValueError, "owner identity"):
            build_local_conversation_runtime(
                {},
                provider_factory=lambda config: initialized.append(True),
                owner_id_factory=lambda: " ",
            )
        self.assertEqual(initialized, [])


    def test_provider_cleanup_failure_does_not_mask_agent_setup_error(self):
        provider = FakeProvider()
        def fail_close():
            provider.close_count += 1
            raise OSError("provider cleanup failed")
        provider.close = fail_close
        with self.assertRaisesRegex(RuntimeError, "agent setup failed"):
            with patch(
                "core.local_cli_runtime.ProviderAgentAdapter",
                side_effect=RuntimeError("agent setup failed"),
            ):
                build_local_conversation_runtime(
                    {},
                    provider_factory=lambda config: provider,
                    owner_id_factory=lambda: "local-test-owner-identity-000000000000",
                )
        self.assertEqual(provider.close_count, 1)

    def test_offline_provider_runs_persistent_conversation_without_model(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = OfflineProvider()
            runtime = build_local_conversation_runtime(
                {"max_agent_steps": 1},
                provider_factory=lambda config: provider,
                store_factory=lambda config: ConversationStore(Path(directory) / "offline.sqlite3"),
                owner_id_factory=lambda: "local-test-owner-identity-000000000000",
            )
            try:
                conversation = runtime.conversations.create(owner_id=runtime.owner_id)
                result = runtime.conversations.reply(
                    owner_id=runtime.owner_id,
                    conversation_id=conversation["conversation_id"],
                    user_text="hello",
                    request_id="offline-request-one",
                    expected_version=conversation["version"],
                    tools=[],
                )
                self.assertEqual(result["status"], "completed")
                self.assertIn("Hello", result["answer"])
                self.assertIn("deterministic offline mode", result["answer"])
            finally:
                runtime.close()

    def test_runtime_uses_guarded_agent_loop_and_persists_conversation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            provider = FakeProvider()
            store_path = root / "conversations.sqlite3"
            runtime = build_local_conversation_runtime(
                {"max_agent_steps": 3},
                provider_factory=lambda config: provider,
                store_factory=lambda config: ConversationStore(store_path),
                owner_id_factory=lambda: "local-test-owner-identity-000000000000",
            )
            try:
                conversation = runtime.conversations.create(owner_id=runtime.owner_id)
                first = runtime.conversations.reply(
                    owner_id=runtime.owner_id,
                    conversation_id=conversation["conversation_id"],
                    user_text="Remember this conversation",
                    request_id="request-one",
                    expected_version=conversation["version"],
                    tools=[],
                )
                self.assertEqual(first["answer"], "Persistent answer")
                self.assertEqual(first["version"], 2)
                history = runtime.conversations.history(
                    owner_id=runtime.owner_id,
                    conversation_id=conversation["conversation_id"],
                )
                self.assertEqual([item["role"] for item in history], ["user", "assistant"])
                self.assertEqual(provider.calls[0][1], [])
            finally:
                runtime.close()
            self.assertEqual(provider.close_count, 1)

            reopened = ConversationStore(store_path)
            try:
                persisted = reopened.list_conversations(owner_id="local-test-owner-identity-000000000000")
                self.assertEqual(len(persisted), 1)
                self.assertEqual(persisted[0]["version"], 2)
            finally:
                pass


if __name__ == "__main__":
    unittest.main()

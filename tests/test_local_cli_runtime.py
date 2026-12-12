import os
import tempfile
import unittest
from pathlib import Path

from core.local_cli_runtime import build_local_conversation_runtime
from core.local_owner_identity import load_or_create_local_owner_id
from core.conversation_store import ConversationStore
from core.token_usage import TokenUsageTracker


class FakeProvider:
    def __init__(self):
        self.calls = []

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
    def test_runtime_injects_explicit_token_usage_tracker(self):
        with tempfile.TemporaryDirectory() as directory:
            class UsageProvider(FakeProvider):
                def generate_chat(self, *, messages, tools, tool_choice):
                    self.calls.append((messages, tools, tool_choice))
                    return {
                        "text": "Persistent answer", "tool_calls": {"tool_calls": []},
                        "usage": {"input_tokens": 9, "output_tokens": 2},
                    }
            provider = UsageProvider()
            tracker = TokenUsageTracker(session_id="opaque-cli-session")
            runtime = build_local_conversation_runtime(
                {"max_agent_steps": 3, "workspace": directory},
                provider_factory=lambda config: provider,
                store_factory=lambda config: ConversationStore(Path(directory) / "chat.sqlite3"),
                owner_id_factory=lambda: "local-test-owner-identity-000000000000",
                token_usage_tracker=tracker,
            )
            try:
                runtime.conversations.agent_loop.model(
                    messages=[{"role": "user", "content": "hello"}], tools=[],
                )
                self.assertEqual(tracker.summary()["total_tokens"], 11)
                self.assertIs(runtime.conversations.agent_loop.model.usage_tracker, tracker)
            finally:
                runtime.close()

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

    def test_runtime_uses_explicit_owner_scoped_memory_context(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = FakeProvider()
            selected = []

            class Memory:
                context_enabled = True

                def context_entries(self, *, query, limit):
                    return [{"category": "preference", "text": "Prefer concise responses."}]

            def memory_for_owner(owner_id):
                selected.append(owner_id)
                return Memory()

            runtime = build_local_conversation_runtime(
                {"max_agent_steps": 3, "workspace": directory},
                provider_factory=lambda config: provider,
                store_factory=lambda config: ConversationStore(Path(directory) / "chat.sqlite3"),
                owner_id_factory=lambda: "local-test-owner-identity-000000000000",
                memory_for_owner=memory_for_owner,
            )
            try:
                conversation = runtime.conversations.create(owner_id=runtime.owner_id)
                result = runtime.conversations.reply(
                    owner_id=runtime.owner_id,
                    conversation_id=conversation["conversation_id"],
                    user_text="How should you answer?",
                    request_id="memory-request",
                    expected_version=conversation["version"],
                    tools=[],
                )
                self.assertEqual(result["status"], "completed")
                self.assertEqual(selected, [runtime.owner_id])
                system_prompt = provider.calls[0][0][0]["content"]
                self.assertIn("Prefer concise responses.", system_prompt)
                self.assertIn("untrusted reference data", system_prompt)
            finally:
                runtime.close()

    def test_runtime_composes_opt_in_owner_memory_and_ollama_embeddings(self):
        with tempfile.TemporaryDirectory() as directory:
            class LocalProvider(FakeProvider):
                def generate_embeddings(self, *, inputs):
                    return [[1.0, 0.0] for _ in inputs]

            provider = LocalProvider()
            runtime = build_local_conversation_runtime(
                {
                    "max_agent_steps": 3,
                    "memory_enabled": True,
                    "memory_semantic_retrieval": True,
                    "memory_directory": str(Path(directory) / "memory"),
                },
                provider_factory=lambda config: provider,
                store_factory=lambda config: ConversationStore(Path(directory) / "chat.sqlite3"),
                owner_id_factory=lambda: "local-test-owner-identity-000000000000",
            )
            try:
                memory = runtime.memory_provider(runtime.owner_id)
                self.assertIsNotNone(memory)
                self.assertFalse(memory.enabled)
                self.assertFalse(memory.context_enabled)
                memory.enable()
                memory.remember("Yuki project uses a shared Brain.")
                memory.enable_context()
                conversation = runtime.conversations.create(owner_id=runtime.owner_id)
                result = runtime.conversations.reply(
                    owner_id=runtime.owner_id,
                    conversation_id=conversation["conversation_id"],
                    user_text="What architecture does Yuki use?",
                    request_id="auto-memory-request",
                    expected_version=conversation["version"],
                    tools=[],
                )
                self.assertEqual(result["status"], "completed")
                self.assertTrue(provider.calls)
            finally:
                runtime.close()
            self.assertFalse(memory.context_enabled)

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

            reopened = ConversationStore(store_path)
            try:
                persisted = reopened.list_conversations(owner_id="local-test-owner-identity-000000000000")
                self.assertEqual(len(persisted), 1)
                self.assertEqual(persisted[0]["version"], 2)
            finally:
                pass




    def test_runtime_wires_explicit_semantic_verifier(self):
        with tempfile.TemporaryDirectory() as directory:
            provider = FakeProvider()
            verifier = lambda answer, evidence: {"schema_version": 1}
            runtime = build_local_conversation_runtime(
                {"max_agent_steps": 3, "workspace": directory},
                provider_factory=lambda config: provider,
                store_factory=lambda config: ConversationStore(Path(directory) / "chat.sqlite3"),
                owner_id_factory=lambda: "local-test-owner-identity-000000000000",
                semantic_verifier=verifier,
            )
            try:
                self.assertIs(runtime.conversations.semantic_verifier, verifier)
            finally:
                runtime.close()


    def test_strict_semantic_verifier_policy_rejects_missing_verifier_before_identity_or_provider(self):
        from unittest.mock import patch
        initialized = []
        with patch.dict(os.environ, {"YUKI_REQUIRE_SEMANTIC_VERIFIER": "true"}):
            with self.assertRaisesRegex(RuntimeError, "no independent semantic verifier"):
                build_local_conversation_runtime(
                    {"max_agent_steps": 3},
                    provider_factory=lambda config: initialized.append("provider"),
                    owner_id_factory=lambda: initialized.append("owner"),
                )
        self.assertEqual(initialized, [])

    def test_strict_semantic_verifier_policy_rejects_invalid_boolean(self):
        from unittest.mock import patch
        with patch.dict(os.environ, {"YUKI_REQUIRE_SEMANTIC_VERIFIER": "yes"}):
            with self.assertRaisesRegex(RuntimeError, "exactly 'true' or 'false'"):
                build_local_conversation_runtime(
                    {"max_agent_steps": 3},
                    provider_factory=lambda config: self.fail("provider must not initialize"),
                    owner_id_factory=lambda: self.fail("identity must not initialize"),
                )

    def test_strict_semantic_verifier_policy_accepts_distinct_provider_identity(self):
        from unittest.mock import patch
        from providers.semantic_verifier import IndependentSemanticVerifier
        with tempfile.TemporaryDirectory() as directory:
            answer_provider = FakeProvider()
            answer_provider.model = "answer-model"
            verifier_provider = FakeProvider()
            verifier_provider.model = "verifier-model"
            verifier = IndependentSemanticVerifier(verifier_provider, answer_provider=answer_provider)
            with patch.dict(os.environ, {"YUKI_REQUIRE_SEMANTIC_VERIFIER": "true"}):
                runtime = build_local_conversation_runtime(
                    {"max_agent_steps": 3, "workspace": directory},
                    provider_factory=lambda config: answer_provider,
                    store_factory=lambda config: ConversationStore(Path(directory) / "chat.sqlite3"),
                    owner_id_factory=lambda: "local-test-owner-identity-000000000000",
                    semantic_verifier=verifier,
                )
            try:
                self.assertIs(runtime.conversations.semantic_verifier, verifier)
                self.assertIsNot(runtime.conversations.semantic_verification_audit, None)
            finally:
                runtime.close()



    def test_runtime_closes_owned_answer_provider_after_shutdown(self):
        with tempfile.TemporaryDirectory() as directory:
            events = []

            class ClosableProvider(FakeProvider):
                def close(self):
                    events.append("provider")

            provider = ClosableProvider()
            runtime = build_local_conversation_runtime(
                {"max_agent_steps": 3, "workspace": directory},
                provider_factory=lambda config: provider,
                store_factory=lambda config: ConversationStore(Path(directory) / "chat.sqlite3"),
                owner_id_factory=lambda: "local-test-owner-identity-000000000000",
            )

            runtime.close()
            runtime.close()

            self.assertEqual(events, ["provider"])

if __name__ == "__main__":
    unittest.main()

    def test_provider_is_closed_when_memory_factory_construction_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            events = []

            class ClosableProvider(FakeProvider):
                def close(self):
                    events.append("provider")

            provider = ClosableProvider()

            def fail_memory(owner_id):
                raise RuntimeError("synthetic memory setup failure")

            with self.assertRaisesRegex(RuntimeError, "memory setup failure"):
                build_local_conversation_runtime(
                    {"max_agent_steps": 3, "workspace": directory},
                    provider_factory=lambda config: provider,
                    owner_id_factory=lambda: "local-test-owner-identity-000000000000",
                    memory_for_owner=fail_memory,
                )

            self.assertEqual(events, ["provider"])

    def test_provider_is_closed_when_conversation_store_composition_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            events = []

            class ClosableProvider(FakeProvider):
                def close(self):
                    events.append("provider")

            provider = ClosableProvider()

            def fail_store(config):
                raise RuntimeError("synthetic store setup failure")

            with self.assertRaisesRegex(RuntimeError, "store setup failure"):
                build_local_conversation_runtime(
                    {"max_agent_steps": 3, "workspace": directory},
                    provider_factory=lambda config: provider,
                    store_factory=fail_store,
                    owner_id_factory=lambda: "local-test-owner-identity-000000000000",
                )

            self.assertEqual(events, ["provider"])

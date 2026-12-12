import json
import os
import tempfile
import unittest
from pathlib import Path

from yuki_cli import run_cli


class FakeProvider:
    def __init__(self, available=True, answer="hello"):
        self.available = available
        self.answer = answer
        self.prompts = []

    def is_available(self):
        return self.available

    def generate(self, prompt):
        self.prompts.append(prompt)
        return self.answer


class FakeReport:
    def to_dict(self):
        return {"operating_system": "TestOS", "capabilities": {}}


class YukiCliTests(unittest.TestCase):
    def test_chat_uses_persistent_runtime_and_closes_it(self):
        class Conversations:
            def __init__(self):
                self.items = []
                self.history_calls = 0
                self.reply_calls = 0

            def list(self, *, owner_id, limit):
                return list(self.items[:limit])

            def create(self, *, owner_id, title="New conversation"):
                item = {"conversation_id": "conversation-1234567890", "title": title, "version": 0}
                self.items.insert(0, item)
                return item

            def history(self, *, owner_id, conversation_id, limit=100):
                self.history_calls += 1
                return [
                    {"role": "user", "content": "hello"},
                    {
                        "role": "assistant", "content": "saved answer",
                        "verification": {
                            "citation_integrity": "passed",
                            "independent_verifier": "unavailable",
                            "semantic_entailment": "not_proven",
                            "reason": "verifier_not_configured",
                        },
                    },
                ]

            def reply(self, **kwargs):
                self.reply_calls += 1
                return {
                    "answer": "saved \\x1b[31manswer\\x1b[0m", "version": 2, "status": "completed",
                    "verification": {
                        "citation_integrity": "passed",
                        "independent_verifier": "unavailable",
                        "semantic_entailment": "not_proven",
                        "reason": "verifier_not_configured",
                    },
                }

        class Runtime:
            def __init__(self):
                self.owner_id = "local-test-owner"
                self.conversations = Conversations()
                self.closed = False

            def close(self):
                self.closed = True

        runtime = Runtime()
        output = []
        inputs = iter(["hello", "/history", "/quit"])
        code = run_cli(
            ["chat"],
            config_loader=lambda: {},
            conversation_runtime_factory=lambda config: runtime,
            input_fn=lambda prompt: next(inputs),
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertTrue(runtime.closed)
        self.assertEqual(runtime.conversations.reply_calls, 1)
        self.assertEqual(runtime.conversations.history_calls, 1)
        self.assertIn("Yuki> saved answer", output)
        self.assertTrue(any("citation_integrity=passed" in line for line in output))
        self.assertTrue(any("independent_verifier=unavailable" in line for line in output))
        self.assertTrue(any("semantic_entailment=not_proven" in line for line in output))
        self.assertTrue(any("verifier_not_configured" in line for line in output))

    def test_chat_recovers_control_after_generation_keyboard_interrupt(self):
        class Conversations:
            def __init__(self):
                self.items = []
                self.reply_calls = 0

            def list(self, *, owner_id, limit):
                return list(self.items[:limit])

            def create(self, *, owner_id, title="New conversation"):
                item = {"conversation_id": "conversation-interrupt-12345",
                        "title": title, "version": 0}
                self.items.insert(0, item)
                return item

            def reply(self, **kwargs):
                self.reply_calls += 1
                raise KeyboardInterrupt()

        class Runtime:
            owner_id = "local-test-owner"

            def __init__(self):
                self.conversations = Conversations()
                self.closed = False

            def close(self):
                self.closed = True

        runtime = Runtime()
        output = []
        inputs = iter(["hello", "/quit"])
        code = run_cli(
            ["chat"],
            config_loader=lambda: {},
            conversation_runtime_factory=lambda config: runtime,
            input_fn=lambda prompt: next(inputs),
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertTrue(runtime.closed)
        self.assertEqual(runtime.conversations.reply_calls, 1)
        self.assertTrue(any("Generation interrupted" in line for line in output))

    def test_ask_shortcut_is_disabled_before_provider_initialization(self):
        output = []
        def forbidden_provider_factory(config):
            raise AssertionError("direct provider shortcut must not initialize provider")
        code = run_cli(
            ["ask", "hello"],
            config_loader=lambda: {},
            provider_factory=forbidden_provider_factory,
            output_fn=output.append,
        )
        self.assertEqual(code, 5)
        self.assertIn("bypasses conversation grounding and verification", output[0])
        self.assertIn("yuki chat", output[0].lower())

    def test_provider_test_sends_explicit_fixed_probe_and_hides_response(self):
        provider = FakeProvider(answer="YUKI_CONNECTION_OK")
        output = []
        code = run_cli(
            ["provider-test"],
            config_loader=lambda: {},
            provider_factory=lambda config: provider,
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertEqual(provider.prompts, ["Reply with exactly: YUKI_CONNECTION_OK"])
        report = json.loads(output[0])
        self.assertEqual(report["status"], "connection_verified")
        self.assertTrue(report["verified"])
        self.assertNotIn("YUKI_CONNECTION_OK", output[0])

    def test_provider_test_reports_failure_without_leaking_provider_error(self):
        class FailingProvider(FakeProvider):
            def generate(self, prompt):
                raise RuntimeError("private API response and secret")

        output = []
        code = run_cli(
            ["provider-test"],
            config_loader=lambda: {},
            provider_factory=lambda config: FailingProvider(),
            output_fn=output.append,
        )
        self.assertEqual(code, 4)
        report = json.loads(output[0])
        self.assertEqual(report["status"], "request_failed")
        self.assertEqual(report["error_type"], "RuntimeError")
        self.assertNotIn("private API response", output[0])
        self.assertNotIn("secret", output[0])

    def test_provider_test_does_not_send_request_when_unavailable(self):
        provider = FakeProvider(available=False)
        output = []
        code = run_cli(
            ["provider-test"],
            config_loader=lambda: {},
            provider_factory=lambda config: provider,
            output_fn=output.append,
        )
        self.assertEqual(code, 3)
        self.assertEqual(provider.prompts, [])
        self.assertEqual(json.loads(output[0])["status"], "unavailable")

    def test_provider_status_reports_unavailable_with_nonzero_exit(self):
        provider = FakeProvider(available=False)
        output = []
        code = run_cli(
            ["provider-status"],
            config_loader=lambda: {},
            provider_factory=lambda config: provider,
            output_fn=output.append,
        )
        self.assertEqual(code, 3)
        report = json.loads(output[0])
        self.assertEqual(report["status"], "unavailable")

    def test_provider_status_does_not_claim_api_key_presence_proves_connection(self):
        class ConfiguredProvider(FakeProvider):
            availability_scope = "api_key_present_only"

        output = []
        code = run_cli(
            ["provider-status"],
            config_loader=lambda: {},
            provider_factory=lambda config: ConfiguredProvider(available=True),
            output_fn=output.append,
        )
        self.assertEqual(code, 3)
        report = json.loads(output[0])
        self.assertEqual(report["status"], "configured_connection_unverified")
        self.assertEqual(report["availability_scope"], "api_key_present_only")

    def test_provider_status_does_not_claim_gemini_executable_proves_authentication(self):
        class InstalledGemini(FakeProvider):
            availability_scope = "executable_installed_only"

        output = []
        code = run_cli(
            ["provider-status"],
            config_loader=lambda: {},
            provider_factory=lambda config: InstalledGemini(available=True),
            output_fn=output.append,
        )
        self.assertEqual(code, 3)
        report = json.loads(output[0])
        self.assertEqual(report["status"], "installed_authentication_unverified")
        self.assertEqual(report["availability_scope"], "executable_installed_only")

    def test_doctor_is_json_and_does_not_initialize_provider(self):
        output = []
        def forbidden_provider_factory(config):
            raise AssertionError("doctor must not initialize a provider")
        code = run_cli(
            ["doctor"],
            provider_factory=forbidden_provider_factory,
            readiness_builder=FakeReport,
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output[0])["operating_system"], "TestOS")



    def test_verification_summary_fails_closed_for_legacy_missing_metadata(self):
        from yuki_cli import _verification_summary
        summary = _verification_summary(None)
        self.assertIn("provenance unavailable", summary)
        self.assertIn("no verification claim is made", summary)

    def test_verification_summary_does_not_upgrade_semantic_entailment(self):
        from yuki_cli import _verification_summary
        summary = _verification_summary({
            "citation_integrity": "passed",
            "independent_verifier": "accepted",
            "semantic_entailment": "not_proven",
            "reason": "independent_verifier_accepted",
        })
        self.assertIn("independent_verifier=accepted", summary)
        self.assertIn("semantic_entailment=not_proven", summary)


    def test_default_cli_runtime_configures_distinct_verifier_from_environment(self):
        from unittest.mock import patch
        from yuki_cli import _build_cli_conversation_runtime

        class ChatProvider:
            def __init__(self, model):
                self.model = model
                self.base_url = ""
                self.closed = False
            def generate_chat(self, *, messages, tools, tool_choice):
                return {"text": "{}", "tool_calls": {"tool_calls": []}}
            def close(self):
                self.closed = True

        answer = ChatProvider("answer-model")
        verifier = ChatProvider("verifier-model")
        def factory(config, environ=None):
            if config["provider"] == "openai":
                return verifier
            return answer

        with tempfile.TemporaryDirectory() as directory:
            env = {
                "YUKI_REQUIRE_SEMANTIC_VERIFIER": "true",
                "YUKI_VERIFIER_PROVIDER": "openai",
                "YUKI_VERIFIER_MODEL": "verifier-model",
            }
            with patch.dict(os.environ, env, clear=False):
                runtime = _build_cli_conversation_runtime(
                    {"provider": "answer", "workspace": directory},
                    provider_factory=factory,
                )
            try:
                self.assertIs(runtime.conversations.semantic_verifier.provider, verifier)
                self.assertIsNot(runtime.conversations.semantic_verifier.provider, answer)
            finally:
                runtime.close()
            self.assertTrue(verifier.closed)



if __name__ == "__main__":
    unittest.main()
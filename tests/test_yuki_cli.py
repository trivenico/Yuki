import json
import unittest
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

from yuki_cli import build_parser, run_cli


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

    def test_web_command_dispatches_without_provider_initialization(self):
        launcher = Mock(return_value=0)
        with patch.dict(sys.modules, {"api.launcher": SimpleNamespace(main=launcher)}):
            code = run_cli(
                ["web"],
                config_loader=lambda: (_ for _ in ()).throw(
                    AssertionError("web startup owns its API composition")
                ),
                provider_factory=lambda config: (_ for _ in ()).throw(
                    AssertionError("web command must not create CLI provider")
                ),
            )
        self.assertEqual(code, 0)
        launcher.assert_called_once_with()

    def test_desktop_command_dispatches_without_provider_initialization(self):
        launcher = Mock(return_value=0)
        with patch.dict(sys.modules, {"ui.desktop.launch": SimpleNamespace(run=launcher)}):
            code = run_cli(
                ["desktop"],
                config_loader=lambda: (_ for _ in ()).throw(
                    AssertionError("desktop startup owns its composition")
                ),
                provider_factory=lambda config: (_ for _ in ()).throw(
                    AssertionError("desktop command must not create CLI provider")
                ),
            )
        self.assertEqual(code, 0)
        launcher.assert_called_once_with()

    def test_web_and_desktop_are_visible_in_cli_help(self):
        parser = build_parser()
        self.assertIn("web", parser._subparsers._group_actions[0].choices)
        self.assertIn("desktop", parser._subparsers._group_actions[0].choices)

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
                return [{"role": "user", "content": "hello"}]

            def reply(self, **kwargs):
                self.reply_calls += 1
                return {"answer": "saved answer", "version": 2, "status": "completed"}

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

    def test_ask_uses_configured_provider_and_returns_answer(self):
        provider = FakeProvider(answer="real answer")
        output = []
        code = run_cli(
            ["ask", "hello"],
            config_loader=lambda: {"provider": "fake"},
            provider_factory=lambda config: provider,
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertEqual(output, ["real answer"])
        self.assertEqual(provider.prompts, ["hello"])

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

    def test_ask_returns_nonzero_when_provider_generation_fails(self):
        class FailingProvider(FakeProvider):
            def generate(self, prompt):
                raise RuntimeError("private payload")

        output = []
        code = run_cli(
            ["ask", "hello"],
            config_loader=lambda: {},
            provider_factory=lambda config: FailingProvider(),
            output_fn=output.append,
        )
        self.assertEqual(code, 4)
        self.assertNotIn("private payload", output[0])

    def test_ask_returns_unavailable_exit_code(self):
        output = []
        code = run_cli(
            ["ask", "hello"],
            config_loader=lambda: {},
            provider_factory=lambda config: FakeProvider(available=False),
            output_fn=output.append,
        )
        self.assertEqual(code, 3)
        self.assertIn("unavailable", output[0].lower())

    def test_provider_initialization_failure_is_sanitized(self):
        output = []
        code = run_cli(
            ["ask", "hello"],
            config_loader=lambda: {},
            provider_factory=lambda config: (_ for _ in ()).throw(RuntimeError("secret payload")),
            output_fn=output.append,
        )
        self.assertEqual(code, 2)
        self.assertNotIn("secret payload", output[0])


    def test_doctor_includes_provider_setup_without_live_request(self):
        output = []
        code = run_cli(
            ["doctor"],
            config_loader=lambda: {"provider": "openai", "openai_model": "gpt-4.1-mini"},
            readiness_builder=lambda: FakeReport(),
            provider_readiness_builder=lambda _config: {
                "provider": "openai", "status": "needs_setup", "verified": False,
                "detail": "Set OPENAI_API_KEY and select an OpenAI model.",
            },
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        report = json.loads(output[0])
        self.assertEqual(report["provider"]["provider"], "openai")
        self.assertEqual(report["provider"]["status"], "needs_setup")
        self.assertFalse(report["provider"]["verified"])
        self.assertEqual(report["readiness_gate"]["mode"], "informational")

    def test_doctor_strict_fails_when_provider_needs_setup(self):
        output = []
        code = run_cli(
            ["doctor", "--strict"],
            config_loader=lambda: {"provider": "openai"},
            readiness_builder=lambda: FakeReport(),
            provider_readiness_builder=lambda _config: {
                "provider": "openai", "status": "needs_setup", "verified": False,
                "detail": "Provider credentials are missing.",
            },
            output_fn=output.append,
        )
        self.assertEqual(code, 2)
        report = json.loads(output[0])
        self.assertEqual(report["readiness_gate"]["mode"], "strict")
        self.assertFalse(report["readiness_gate"]["passed"])
        self.assertEqual(report["readiness_gate"]["blocking_reasons"], ["provider_setup_required"])

    def test_doctor_informational_mode_does_not_fail_for_missing_provider_setup(self):
        output = []
        code = run_cli(
            ["doctor"],
            config_loader=lambda: {"provider": "openai"},
            readiness_builder=lambda: FakeReport(),
            provider_readiness_builder=lambda _config: {
                "provider": "openai", "status": "needs_setup", "verified": False,
                "detail": "Provider credentials are missing.",
            },
            output_fn=output.append,
        )
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(output[0])["readiness_gate"]["passed"])

    def test_doctor_returns_nonzero_for_invalid_provider_configuration(self):
        output = []
        code = run_cli(
            ["doctor"],
            config_loader=lambda: {"provider": "unsupported"},
            readiness_builder=lambda: FakeReport(),
            provider_readiness_builder=lambda _config: {
                "provider": "unsupported", "status": "invalid_configuration",
                "verified": False, "detail": "The selected provider is not supported.",
            },
            output_fn=output.append,
        )
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(output[0])["provider"]["status"], "invalid_configuration")

    def test_doctor_reports_configuration_error_without_exposing_details(self):
        output = []
        code = run_cli(
            ["doctor"],
            config_loader=lambda: (_ for _ in ()).throw(RuntimeError("private config details")),
            readiness_builder=lambda: FakeReport(),
            output_fn=output.append,
        )
        self.assertEqual(code, 2)
        report = json.loads(output[0])
        self.assertEqual(report["provider"]["status"], "configuration_error")
        self.assertNotIn("private config details", output[0])

    def test_doctor_parser_exposes_strict_flag(self):
        args = build_parser().parse_args(["doctor", "--strict"])
        self.assertTrue(args.strict)



if __name__ == "__main__":
    unittest.main()

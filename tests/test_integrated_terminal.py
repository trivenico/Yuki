import unittest
from types import SimpleNamespace
from unittest.mock import patch

from integrated_terminal import _build_terminal_application, _close_owned_provider, _ask_approval


class TerminalProviderLifecycleTests(unittest.TestCase):
    def test_terminal_composition_enables_persistent_skill_governance(self):
        config = {"workspace": "/tmp/yuki-test"}
        composed = SimpleNamespace(agent=object())
        with patch(
            "integrated_terminal.build_yuki_application_runtime",
            return_value=composed,
        ) as build_runtime:
            result = _build_terminal_application(config)
        self.assertIs(result, composed)
        build_runtime.assert_called_once_with(
            config,
            include_skills=True,
            skill_approver=_ask_approval,
        )

    def test_closes_owned_provider_once(self):
        class Provider:
            def __init__(self):
                self.close_calls = 0

            def close(self):
                self.close_calls += 1

        provider = Provider()
        _close_owned_provider(provider)
        self.assertEqual(provider.close_calls, 1)

    def test_closes_shared_provider_runtime(self):
        class Runtime:
            def __init__(self):
                self.close_calls = 0
            def close(self):
                self.close_calls += 1

        runtime = Runtime()
        _close_owned_provider(runtime)
        self.assertEqual(runtime.close_calls, 1)

    def test_provider_without_close_is_supported(self):
        _close_owned_provider(object())

    def test_cleanup_failure_is_sanitized_and_does_not_escape(self):
        class Provider:
            def close(self):
                raise OSError("private endpoint and credential details")

        output = []
        _close_owned_provider(Provider(), output.append)
        self.assertEqual(output, ["Yuki: Provider cleanup failed."])
        self.assertNotIn("private endpoint", output[0])

    def test_broken_output_callback_does_not_escape_cleanup(self):
        class Provider:
            def close(self):
                raise OSError("cleanup failed")

        def broken_output(_message):
            raise BrokenPipeError("terminal output closed")

        _close_owned_provider(Provider(), broken_output)


if __name__ == "__main__":
    unittest.main()

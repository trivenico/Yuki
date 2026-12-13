import unittest

from integrated_terminal import _build_planner, _close_owned_provider


class TerminalProviderLifecycleTests(unittest.TestCase):
    def test_builds_bounded_planner_from_runtime_configuration(self):
        planner = _build_planner({"max_agent_steps": 3})
        self.assertEqual(planner.max_steps, 3)

    def test_rejects_invalid_planner_limit_during_runtime_composition(self):
        for invalid in (0, 11, True, "3"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                _build_planner({"max_agent_steps": invalid})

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

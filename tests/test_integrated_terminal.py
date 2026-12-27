import unittest

from integrated_terminal import _close_owned_provider


class TerminalProviderLifecycleTests(unittest.TestCase):
    def test_plain_text_is_forwarded_to_ai_without_tool_dispatch(self):
        from integrated_terminal import _respond_to_plain_text

        class FakeAI:
            def __init__(self):
                self.prompts = []

            def ask(self, prompt):
                self.prompts.append(prompt)
                return "A conversational answer."

        ai = FakeAI()
        output = []
        _respond_to_plain_text(ai, "Explain Python decorators", output.append)
        self.assertEqual(ai.prompts, ["Explain Python decorators"])
        self.assertEqual(output, ["Yuki > A conversational answer."])

    def test_plain_text_empty_input_is_ignored(self):
        from integrated_terminal import _respond_to_plain_text

        class FakeAI:
            def ask(self, _prompt):
                raise AssertionError("empty input must not call the provider")

        output = []
        _respond_to_plain_text(FakeAI(), "  ", output.append)
        self.assertEqual(output, [])

    def test_closes_owned_provider_once(self):
        class Provider:
            def __init__(self):
                self.close_calls = 0

            def close(self):
                self.close_calls += 1

        provider = Provider()
        _close_owned_provider(provider)
        self.assertEqual(provider.close_calls, 1)

    def test_provider_without_close_is_supported(self):
        self.assertTrue(_close_owned_provider(object()))

    def test_cleanup_failure_is_sanitized_and_does_not_escape(self):
        class Provider:
            def close(self):
                raise OSError("private endpoint and credential details")

        output = []
        closed = _close_owned_provider(Provider(), output.append)
        self.assertFalse(closed)
        self.assertEqual(output, ["Yuki: Provider cleanup failed; resource retained for safe recovery."])
        self.assertNotIn("private endpoint", output[0])

    def test_broken_output_callback_does_not_escape_cleanup(self):
        class Provider:
            def close(self):
                raise OSError("cleanup failed")

        def broken_output(_message):
            raise BrokenPipeError("terminal output closed")

        _close_owned_provider(Provider(), broken_output)


    def test_terminal_closes_workers_before_provider(self):
        from integrated_terminal import _close_terminal_resources

        events = []

        class Workers:
            def close(self):
                events.append("workers")

        class Provider:
            def close(self):
                events.append("provider")

        _close_terminal_resources(Workers(), Provider())
        self.assertEqual(events, ["workers", "provider"])

    def test_terminal_retains_provider_if_worker_cleanup_fails(self):
        from integrated_terminal import _close_terminal_resources

        class Workers:
            def close(self):
                raise RuntimeError("private worker detail")

        class Provider:
            def __init__(self):
                self.close_calls = 0

            def close(self):
                self.close_calls += 1

        provider = Provider()
        output = []
        closed = _close_terminal_resources(Workers(), provider, output.append)
        self.assertFalse(closed)
        self.assertEqual(provider.close_calls, 0)
        self.assertEqual(
            output,
            ["Yuki: Specialist worker cleanup failed; provider retained for safe recovery."],
        )

    def test_terminal_reports_provider_close_failure(self):
        from integrated_terminal import _close_terminal_resources

        class Workers:
            def close(self):
                pass

        class Provider:
            def close(self):
                raise OSError("private provider detail")

        output = []
        closed = _close_terminal_resources(Workers(), Provider(), output.append)
        self.assertFalse(closed)
        self.assertEqual(
            output,
            ["Yuki: Provider cleanup failed; resource retained for safe recovery."],
        )

    def test_terminal_cleanup_suppresses_broken_output_callback(self):
        from integrated_terminal import _close_terminal_resources

        class Workers:
            def close(self):
                raise RuntimeError("cleanup failed")

        class Provider:
            def close(self):
                raise RuntimeError("provider cleanup failed")

        def broken_output(_message):
            raise BrokenPipeError("terminal closed")

        _close_terminal_resources(Workers(), Provider(), broken_output)

    def test_terminal_stops_voice_before_workers_and_provider(self):
        from integrated_terminal import _stop_terminal_voice, _close_terminal_resources

        events = []

        class TTS:
            def stop(self):
                events.append("voice")

        class Workers:
            def close(self):
                events.append("workers")

        class Provider:
            def close(self):
                events.append("provider")

        _stop_terminal_voice(TTS())
        _close_terminal_resources(Workers(), Provider())
        self.assertEqual(events, ["voice", "workers", "provider"])

    def test_voice_cleanup_failure_is_sanitized_and_does_not_escape(self):
        from integrated_terminal import _stop_terminal_voice

        class TTS:
            def stop(self):
                raise RuntimeError("private audio device detail")

        output = []
        _stop_terminal_voice(TTS(), output.append)
        self.assertEqual(output, ["Yuki: Voice playback cleanup failed."])
        self.assertNotIn("private audio device", output[0])

    def test_startup_failure_closes_provider_after_provider_creation(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from integrated_terminal import _build_terminal_brain_components

        class Provider:
            def __init__(self):
                self.close_calls = 0

            def close(self):
                self.close_calls += 1

        provider = Provider()
        config = {"max_agent_steps": 4}
        with (
            patch("integrated_terminal.create_provider", return_value=provider),
            patch(
                "integrated_terminal.YukiAgent",
                return_value=SimpleNamespace(provider=provider),
            ),
            patch("integrated_terminal.ApprovedTaskAgent", return_value=object()),
            patch(
                "integrated_terminal.build_local_worker_runtime",
                side_effect=RuntimeError("worker startup failed"),
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "worker startup failed"):
                _build_terminal_brain_components(config, object(), object())

        self.assertEqual(provider.close_calls, 1)

    def test_worker_runtime_closes_before_provider_when_planner_startup_fails(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from integrated_terminal import _build_terminal_brain_components

        events = []

        class Provider:
            def close(self):
                events.append("provider")

        class Workers:
            def close(self):
                events.append("workers")

        provider = Provider()
        workers = Workers()
        config = {"max_agent_steps": 4}
        with (
            patch("integrated_terminal.create_provider", return_value=provider),
            patch("integrated_terminal.YukiAgent", return_value=SimpleNamespace(provider=provider)),
            patch("integrated_terminal.ApprovedTaskAgent", return_value=object()),
            patch("integrated_terminal.build_local_worker_runtime", return_value=workers),
            patch("integrated_terminal.Planner", side_effect=RuntimeError("planner startup failed")),
        ):
            with self.assertRaisesRegex(RuntimeError, "planner startup failed"):
                _build_terminal_brain_components(config, object(), object())

        self.assertEqual(events, ["workers", "provider"])

    def test_worker_runtime_closes_before_provider_when_brain_startup_fails(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from integrated_terminal import _build_terminal_brain_components

        events = []

        class Provider:
            def close(self):
                events.append("provider")

        class Workers:
            def close(self):
                events.append("workers")

        provider = Provider()
        workers = Workers()
        config = {"max_agent_steps": 4}
        with (
            patch("integrated_terminal.create_provider", return_value=provider),
            patch("integrated_terminal.YukiAgent", return_value=SimpleNamespace(provider=provider)),
            patch("integrated_terminal.ApprovedTaskAgent", return_value=object()),
            patch("integrated_terminal.build_local_worker_runtime", return_value=workers),
            patch("integrated_terminal.Planner", return_value=object()),
            patch("integrated_terminal.BrainRuntime", side_effect=RuntimeError("Brain startup failed")),
        ):
            with self.assertRaisesRegex(RuntimeError, "Brain startup failed"):
                _build_terminal_brain_components(config, object(), object())

        self.assertEqual(events, ["workers", "provider"])


if __name__ == "__main__":
    unittest.main()

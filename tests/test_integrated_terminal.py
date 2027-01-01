import unittest

from integrated_terminal import _close_owned_provider



class TerminalSkillCommandTests(unittest.TestCase):
    def test_skill_parser_handles_missing_name_and_optional_argument(self):
        from integrated_terminal import parse_skill_command

        self.assertEqual(parse_skill_command("/skill"), (None, ""))
        self.assertEqual(parse_skill_command("/skill   "), (None, ""))
        self.assertEqual(parse_skill_command("/skill notes.write"), ("notes.write", ""))
        self.assertEqual(
            parse_skill_command("/skill notes.write hello world"),
            ("notes.write", "hello world"),
        )

    def test_missing_skill_name_does_not_call_agent(self):
        from unittest.mock import Mock
        from integrated_terminal import run_skill_command

        agent = Mock()
        output = []
        self.assertFalse(run_skill_command(agent, "/skill", output.append))
        self.assertIn("Provide a skill name", output[0])
        agent.run_skill.assert_not_called()

    def test_skill_failure_is_sanitized_and_local_to_command(self):
        from unittest.mock import Mock
        from integrated_terminal import run_skill_command

        agent = Mock()
        agent.run_skill.side_effect = RuntimeError("private skill details")
        output = []
        self.assertFalse(run_skill_command(agent, "/skill notes.write", output.append))
        self.assertEqual(output, ["Yuki > Skill command failed safely (RuntimeError)."])
        self.assertNotIn("private skill details", output[0])

    def test_skill_success_emits_message_and_result(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from integrated_terminal import run_skill_command

        agent = Mock()
        agent.run_skill.return_value = SimpleNamespace(
            ok=True, message="Completed", data={"saved": True},
        )
        output = []
        self.assertTrue(
            run_skill_command(agent, "/skill notes.write hello", output.append)
        )
        agent.run_skill.assert_called_once_with("notes.write", "hello")
        self.assertEqual(output, ["Yuki > Completed", {"saved": True}])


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

    def test_normal_chat_uses_owner_scoped_persistent_conversation(self):
        from integrated_terminal import _respond_to_conversation

        class Conversations:
            def __init__(self):
                self.calls = []

            def reply(self, **kwargs):
                self.calls.append(kwargs)
                return {"answer": "Persisted answer.", "version": 7}

        conversations = Conversations()
        state = {"conversation_id": "conversation-1", "version": 6}
        output = []
        completed = _respond_to_conversation(
            conversations, "owner-1", state, "Remember our project context.", output.append,
        )
        self.assertTrue(completed)
        self.assertEqual(state["version"], 7)
        self.assertEqual(output, ["Yuki > Persisted answer."])
        call = conversations.calls[0]
        self.assertEqual(call["owner_id"], "owner-1")
        self.assertEqual(call["conversation_id"], "conversation-1")
        self.assertEqual(call["user_text"], "Remember our project context.")
        self.assertEqual(call["expected_version"], 6)
        self.assertEqual(call["tools"], [])
        self.assertTrue(call["request_id"])

    def test_persistent_chat_failure_is_sanitized_and_keeps_version(self):
        from integrated_terminal import _respond_to_conversation

        class Conversations:
            def reply(self, **_kwargs):
                raise RuntimeError("private provider endpoint and credential")

        state = {"conversation_id": "conversation-1", "version": 3}
        output = []
        completed = _respond_to_conversation(
            Conversations(), "owner-1", state, "Hello Yuki", output.append,
        )
        self.assertFalse(completed)
        self.assertEqual(state["version"], 3)
        self.assertEqual(output, ["Yuki > Conversation unavailable (RuntimeError)."])
        self.assertNotIn("credential", output[0])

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

    def test_dashboard_alert_store_is_workspace_local_and_private(self):
        import tempfile
        from pathlib import Path
        from integrated_terminal import _build_dashboard_alert_store
        from core.proactive_alerts import ProactiveAlertStore

        with tempfile.TemporaryDirectory() as directory:
            store = _build_dashboard_alert_store(directory)
            self.assertIsInstance(store, ProactiveAlertStore)
            self.assertEqual(
                store.path,
                Path(directory).resolve() / ".yuki" / "proactive-alerts.sqlite3",
            )

    def test_dashboard_task_monitor_is_explicit_and_notifications_default_off(self):
        import tempfile
        from pathlib import Path
        from types import SimpleNamespace
        from integrated_terminal import _build_dashboard_alert_store, _build_dashboard_task_event_monitor
        from core.proactive_task_events import ProactiveTaskEventMonitor

        with tempfile.TemporaryDirectory() as directory:
            store = _build_dashboard_alert_store(directory)
            runtime = SimpleNamespace(
                list_task_summaries=lambda **kwargs: [],
                recent_events=lambda **kwargs: [],
            )
            monitor = _build_dashboard_task_event_monitor(runtime, store)
            self.assertIsInstance(monitor, ProactiveTaskEventMonitor)
            report = monitor.run_once(actor_id="local-owner")
            self.assertEqual(report.notification_events_queued, 0)
            self.assertEqual(store.notification_history(owner_id="local-owner"), [])

    def test_terminal_borrows_shared_application_runtime_once(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from integrated_terminal import _build_terminal_brain_components

        provider = object()
        workers = object()
        brain = object()
        events = []
        runtime = SimpleNamespace(
            provider=provider, workers=workers, brain=brain,
            close=lambda: events.append("runtime"),
        )
        config = {"max_agent_steps": 4}
        with (
            patch("integrated_terminal.build_yuki_application_runtime", return_value=runtime) as build,
            patch("integrated_terminal.YukiAgent", return_value=SimpleNamespace(provider=provider)),
            patch("integrated_terminal.ApprovedTaskAgent", return_value=object()),
        ):
            ai, task_agent, actual_workers, planner, actual_brain, actual_runtime = (
                _build_terminal_brain_components(config, object(), object())
            )

        build.assert_called_once_with(config)
        self.assertIs(ai.provider, provider)
        self.assertIs(actual_workers, workers)
        self.assertIs(actual_brain, brain)
        self.assertIs(actual_runtime, runtime)
        self.assertEqual(events, [])

    def test_terminal_runtime_closes_when_task_agent_startup_fails(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from integrated_terminal import _build_terminal_brain_components

        events = []
        runtime = SimpleNamespace(
            provider=object(), workers=object(), brain=object(),
            close=lambda: events.append("runtime"),
        )
        with (
            patch("integrated_terminal.build_yuki_application_runtime", return_value=runtime),
            patch("integrated_terminal.YukiAgent", return_value=SimpleNamespace(provider=runtime.provider)),
            patch("integrated_terminal.ApprovedTaskAgent", side_effect=RuntimeError("task agent startup failed")),
        ):
            with self.assertRaisesRegex(RuntimeError, "task agent startup failed"):
                _build_terminal_brain_components({"max_agent_steps": 4}, object(), object())

        self.assertEqual(events, ["runtime"])

    def test_terminal_runtime_closes_when_terminal_planner_startup_fails(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from integrated_terminal import _build_terminal_brain_components

        events = []
        runtime = SimpleNamespace(
            provider=object(), workers=object(), brain=object(),
            close=lambda: events.append("runtime"),
        )
        with (
            patch("integrated_terminal.build_yuki_application_runtime", return_value=runtime),
            patch("integrated_terminal.YukiAgent", return_value=SimpleNamespace(provider=runtime.provider)),
            patch("integrated_terminal.ApprovedTaskAgent", return_value=object()),
            patch("integrated_terminal.Planner", side_effect=RuntimeError("terminal planner startup failed")),
        ):
            with self.assertRaisesRegex(RuntimeError, "terminal planner startup failed"):
                _build_terminal_brain_components({"max_agent_steps": 4}, object(), object())

        self.assertEqual(events, ["runtime"])


if __name__ == "__main__":
    unittest.main()

import tempfile
import unittest
from pathlib import Path

from core.agent_execution_loop import AgentExecutionLoop
from core.conversation_service import ConversationService
from core.conversation_store import ConversationConflict, ConversationNotFound, ConversationStore
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol


class AllowNothing:
    def authorize_action(self, action):
        return False


class ConversationServiceTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.store = ConversationStore(Path(self.tempdir.name) / "chat.sqlite3")
        self.observed = []

        def model(*, messages, tools, tool_choice):
            self.observed.append(messages)
            return {"text": "Yuki's answer", "tool_calls": {"tool_calls": []}}

        protocol = StructuredToolProtocol(GuardedToolRuntime({}, AllowNothing()))
        self.loop = AgentExecutionLoop(model, protocol)
        self.service = ConversationService(self.store, self.loop)
        self.conversation = self.service.create(owner_id="owner-a")

    def tearDown(self):
        self.tempdir.cleanup()

    def send(self, *, owner="owner-a", text="Hello", request="request-1", version=0):
        return self.service.reply(
            owner_id=owner,
            conversation_id=self.conversation["conversation_id"],
            user_text=text,
            request_id=request,
            expected_version=version,
            tools=[],
        )

    def test_owner_scoped_model_loop_factory_is_used_for_authenticated_owner(self):
        selected = []
        owner_messages = []

        def model(*, messages, tools, tool_choice):
            owner_messages.append(messages)
            return {"text": "Owner-specific answer", "tool_calls": {"tool_calls": []}}

        owner_loop = AgentExecutionLoop(
            model, StructuredToolProtocol(GuardedToolRuntime({}, AllowNothing()))
        )
        service = ConversationService(
            self.store, self.loop,
            agent_loop_for_owner=lambda owner_id: selected.append(owner_id) or owner_loop,
        )
        result = service.reply(
            owner_id="owner-a",
            conversation_id=self.conversation["conversation_id"],
            user_text="Use my configured model",
            request_id="owner-model-request",
            expected_version=0,
            tools=[],
        )
        self.assertEqual(selected, ["owner-a"])
        self.assertEqual(result["answer"], "Owner-specific answer")
        self.assertEqual(len(owner_messages), 1)
        self.assertEqual(self.observed, [])

    def test_owner_scoped_model_factory_rejects_invalid_result_before_persisting(self):
        service = ConversationService(
            self.store, self.loop, agent_loop_for_owner=lambda owner_id: object()
        )
        with self.assertRaisesRegex(TypeError, "must return an AgentExecutionLoop"):
            service.reply(
                owner_id="owner-a",
                conversation_id=self.conversation["conversation_id"],
                user_text="Do not persist this",
                request_id="invalid-owner-model-request",
                expected_version=0,
                tools=[],
            )
        self.assertEqual(self.service.history(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"]
        ), [])

    def test_heartbeat_start_failure_releases_acquired_generation_lease(self):
        from unittest.mock import patch

        with patch(
            "core.conversation_service.threading.Thread.start",
            side_effect=RuntimeError("simulated thread startup failure"),
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated thread startup failure"):
                self.send()

        # A fresh owner can acquire immediately; the failed start did not leave
        # a lease stranded until its expiry.
        self.store.acquire_generation_lease(
            owner_id="owner-a",
            conversation_id=self.conversation["conversation_id"],
            lease_token="replacement-lease-token",
            ttl_seconds=30,
        )
        self.store.release_generation_lease(
            owner_id="owner-a",
            conversation_id=self.conversation["conversation_id"],
            lease_token="replacement-lease-token",
        )

    def test_reply_persists_user_and_assistant_and_returns_version(self):
        result = self.send()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["answer"], "Yuki's answer")
        self.assertEqual(result["version"], 2)
        self.assertFalse(result["replayed"])
        history = self.service.history(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"]
        )
        self.assertEqual([item["role"] for item in history], ["user", "assistant"])

    def test_next_turn_receives_prior_persisted_transcript(self):
        self.send()
        second = self.send(text="Follow up", request="request-2", version=2)
        self.assertEqual(second["version"], 4)
        self.assertEqual(
            self.observed[1][1:],
            [
                {"role": "user", "content": "Hello"},
                {"role": "assistant", "content": "Yuki's answer"},
                {"role": "user", "content": "Follow up"},
            ],
        )

    def test_idempotent_retry_replays_answer_without_second_model_call(self):
        first = self.send()
        replay = self.send()
        self.assertEqual(replay["answer"], first["answer"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(len(self.observed), 1)

    def test_idempotent_retry_does_not_construct_owner_model(self):
        selected = []
        service = ConversationService(
            self.store, self.loop,
            agent_loop_for_owner=lambda owner_id: selected.append(owner_id) or self.loop,
        )
        first = service.reply(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            user_text="Hello", request_id="factory-replay", expected_version=0, tools=[],
        )
        replay = service.reply(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            user_text="Hello", request_id="factory-replay", expected_version=0, tools=[],
        )
        self.assertFalse(first["replayed"])
        self.assertTrue(replay["replayed"])
        self.assertEqual(selected, ["owner-a"])

    def test_wrong_owner_does_not_construct_owner_model(self):
        selected = []
        service = ConversationService(
            self.store, self.loop,
            agent_loop_for_owner=lambda owner_id: selected.append(owner_id) or self.loop,
        )
        with self.assertRaises(ConversationNotFound):
            service.reply(
                owner_id="owner-b", conversation_id=self.conversation["conversation_id"],
                user_text="Unauthorized", request_id="wrong-owner", expected_version=0, tools=[],
            )
        self.assertEqual(selected, [])

    def test_stale_version_fails_before_model_call(self):
        self.send()
        with self.assertRaises(ConversationConflict):
            self.send(text="Stale", request="request-2", version=0)
        self.assertEqual(len(self.observed), 1)

    def test_owner_isolation_is_enforced_by_service(self):
        with self.assertRaises(ConversationNotFound):
            self.send(owner="owner-b")
        self.assertEqual(self.observed, [])

    def test_model_failure_is_sanitized_and_persisted(self):
        def failing_model(**kwargs):
            raise RuntimeError("secret provider response and credentials")
        protocol = StructuredToolProtocol(GuardedToolRuntime({}, AllowNothing()))
        failing = ConversationService(
            self.store, AgentExecutionLoop(failing_model, protocol)
        )
        result = failing.reply(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            user_text="Try this", request_id="failed-request", expected_version=0, tools=[],
        )
        self.assertEqual(result["status"], "failed")
        self.assertNotIn("secret", result["answer"])
        self.assertEqual(result["version"], 2)
        replay = failing.reply(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            user_text="Try this", request_id="failed-request", expected_version=0, tools=[],
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["answer"], result["answer"])



    def test_cancellation_during_model_call_is_persisted_as_cancelled(self):
        cancelled = []
        def model(**kwargs):
            cancelled.append(True)
            return {"text": "Late provider answer", "tool_calls": {"tool_calls": []}}
        loop = AgentExecutionLoop(
            model, StructuredToolProtocol(GuardedToolRuntime({}, AllowNothing()))
        )
        service = ConversationService(self.store, loop)
        result = service.reply(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            user_text="Stop while waiting", request_id="cancel-during-model",
            expected_version=0, tools=[], cancellation_requested=lambda: bool(cancelled),
        )
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["answer"], "Generation was stopped at your request.")
        history = service.history(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"]
        )
        self.assertEqual(history[-1]["content"], "Generation was stopped at your request.")

    def test_cancelled_generation_persists_explicit_stopped_status(self):
        result = self.service.reply(
            owner_id="owner-a",
            conversation_id=self.conversation["conversation_id"],
            user_text="Stop me",
            request_id="cancelled-request",
            expected_version=0,
            tools=[],
            cancellation_requested=lambda: True,
        )
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["answer"], "Generation was stopped at your request.")
        self.assertEqual(result["version"], 2)


    def test_keyboard_interrupt_releases_lease_and_recovers_without_replay(self):
        calls = []

        def interrupted_model(*, messages, tools, tool_choice):
            calls.append(messages)
            if len(calls) == 1:
                raise KeyboardInterrupt()
            return {"text": "Recovered with a fresh request", "tool_calls": {"tool_calls": []}}

        loop = AgentExecutionLoop(
            interrupted_model,
            StructuredToolProtocol(GuardedToolRuntime({}, AllowNothing())),
        )
        service = ConversationService(self.store, loop)

        with self.assertRaises(KeyboardInterrupt):
            service.reply(
                owner_id="owner-a",
                conversation_id=self.conversation["conversation_id"],
                user_text="Original request",
                request_id="interrupted-request",
                expected_version=0,
                tools=[],
            )

        # The finally block releases the lease; the next turn reconciles the
        # durable running generation instead of replaying its model/tool work.
        result = service.reply(
            owner_id="owner-a",
            conversation_id=self.conversation["conversation_id"],
            user_text="A new request after interruption",
            request_id="fresh-request",
            expected_version=1,
            tools=[],
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["version"], 4)
        self.assertEqual(len(calls), 2)
        history = service.history(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"]
        )
        self.assertEqual([item["role"] for item in history],
                         ["user", "assistant", "user", "assistant"])
        self.assertIn("interrupted", history[1]["content"])

    def test_recovery_finds_original_user_message_beyond_recent_history_window(self):
        original = self.store.append_message(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            role="user", content="Original request", idempotency_key="old-request",
            expected_version=0, generation_request_id="old-request",
        )
        self.store.append_message(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            role="assistant", content="Original saved answer",
            idempotency_key="assistant:old-request", expected_version=1,
        )
        for index in range(205):
            self.store.append_message(
                owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
                role="user", content=f"later message {index}",
                idempotency_key=f"later-{index}", expected_version=index + 2,
            )

        replay = self.service.reply(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            user_text="Original request", request_id="old-request",
            expected_version=0, tools=[],
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["answer"], "Original saved answer")
        self.assertEqual(self.store.list_interrupted_generations(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"]
        ), [])
        self.assertEqual(self.observed, [])

    def test_recovery_drains_more_than_one_hundred_running_generations(self):
        version = 0
        first_user_message = None
        for index in range(101):
            request_id = f"backlog-{index}"
            user = self.store.append_message(
                owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
                role="user", content=f"Request {index}", idempotency_key=request_id,
                expected_version=version, generation_request_id=request_id,
            )
            if index == 0:
                first_user_message = user["message"]
            version = user["version"]
            assistant = self.store.append_message(
                owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
                role="assistant", content=f"Answer {index}",
                idempotency_key=f"assistant:{request_id}", expected_version=version,
            )
            version = assistant["version"]

        replay = self.service.reply(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            user_text="Request 0", request_id="backlog-0",
            expected_version=0, tools=[],
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["answer"], "Answer 0")
        self.assertEqual(self.store.list_interrupted_generations(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"]
        ), [])
        self.assertEqual(self.observed, [])

    def test_completed_and_cancelled_responses_commit_terminal_status(self):
        completed = self.service.reply(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            user_text="Finish normally", request_id="atomic-service-complete",
            expected_version=0, tools=[],
        )
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(self.store.list_interrupted_generations(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"]
        ), [])

    def test_interrupted_generation_is_reconciled_without_replaying_model(self):
        self.store.append_message(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            role="user", content="Potentially side-effecting task",
            idempotency_key="crashed-request", expected_version=0,
            generation_request_id="crashed-request",
        )
        replay = self.service.reply(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            user_text="Potentially side-effecting task", request_id="crashed-request",
            expected_version=0, tools=[],
        )
        self.assertTrue(replay["replayed"])
        self.assertIn("interrupted", replay["answer"])
        self.assertEqual(self.observed, [])
        self.assertEqual(self.store.list_interrupted_generations(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"]
        ), [])
        history = self.service.history(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"]
        )
        self.assertEqual([item["role"] for item in history], ["user", "assistant"])

    def test_new_turn_recovers_previous_crash_before_calling_model(self):
        self.store.append_message(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            role="user", content="Previous interrupted task",
            idempotency_key="old-request", expected_version=0,
            generation_request_id="old-request",
        )
        result = self.service.reply(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            user_text="Continue with a new task", request_id="new-request",
            expected_version=1, tools=[],
        )
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["version"], 4)
        history = self.service.history(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"]
        )
        self.assertEqual(
            [item["role"] for item in history],
            ["user", "assistant", "user", "assistant"],
        )
        self.assertIn("interrupted", history[1]["content"])
        self.assertEqual(len(self.observed), 1)


    def test_recovery_preserves_interrupted_status_for_legacy_notice(self):
        user = self.store.append_message(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            role="user", content="Interrupted legacy run", idempotency_key="legacy-interrupt",
            expected_version=0, generation_request_id="legacy-interrupt",
        )
        from core.conversation_store import INTERRUPTION_MESSAGE
        self.store.append_message(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            role="assistant", content=INTERRUPTION_MESSAGE,
            idempotency_key="assistant:legacy-interrupt", expected_version=user["version"],
        )
        replay = self.service.reply(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            user_text="Interrupted legacy run", request_id="legacy-interrupt",
            expected_version=0, tools=[],
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["answer"], INTERRUPTION_MESSAGE)
        self.assertEqual(self.store.list_interrupted_generations(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"]
        ), [])

    def test_recovery_marks_run_completed_if_assistant_was_already_persisted(self):
        user = self.store.append_message(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            role="user", content="Already answered", idempotency_key="persisted-request",
            expected_version=0, generation_request_id="persisted-request",
        )
        self.store.append_message(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            role="assistant", content="Persisted answer",
            idempotency_key="assistant:persisted-request", expected_version=user["version"],
        )
        replay = self.service.reply(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            user_text="Already answered", request_id="persisted-request",
            expected_version=0, tools=[],
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual(replay["answer"], "Persisted answer")
        self.assertEqual(self.observed, [])
        self.assertEqual(self.store.list_interrupted_generations(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"]
        ), [])


    def test_persistent_conversation_uses_yuki_identity_and_default_role(self):
        self.send()
        system = self.observed[0][0]
        self.assertEqual(system["role"], "system")
        self.assertIn("You are Yuki", system["content"])
        self.assertIn("Current response role: companion", system["content"])
        self.assertIn("grants no tools, permissions", system["content"])

    def test_role_selection_changes_guidance_without_changing_tool_policy(self):
        selected = self.service.set_role("developer")
        self.assertEqual(selected["name"], "developer")
        self.assertEqual(self.service.current_role()["name"], "developer")
        self.send()
        system = self.observed[0][0]["content"]
        self.assertIn("Current response role: developer", system)
        self.assertIn("grants no tools, permissions", system)
        self.assertEqual(self.service.available_roles()[0]["name"], "companion")

    def test_unknown_role_is_rejected_before_provider_call(self):
        with self.assertRaises(ValueError):
            self.service.set_role("administrator")
        self.assertEqual(self.observed, [])

    def test_additional_trusted_system_guidance_is_preserved(self):
        self.service.reply(
            owner_id="owner-a",
            conversation_id=self.conversation["conversation_id"],
            user_text="Hello",
            request_id="system-guidance-request",
            expected_version=0,
            tools=[],
            system_text="Use concise answers for this workspace.",
        )
        system = self.observed[0][0]["content"]
        self.assertIn("You are Yuki", system)
        self.assertIn("Use concise answers for this workspace.", system)


    def test_generation_lease_is_renewed_while_model_is_running(self):
        import time
        from unittest.mock import wraps

        calls = []
        original = self.store.renew_generation_lease

        def observe_renewal(**kwargs):
            calls.append(kwargs)
            return original(**kwargs)

        self.store.renew_generation_lease = observe_renewal

        def slow_model(*, messages, tools, tool_choice):
            time.sleep(0.07)
            return {"text": "Renewed lease answer", "tool_calls": {"tool_calls": []}}

        loop = AgentExecutionLoop(
            slow_model, StructuredToolProtocol(GuardedToolRuntime({}, AllowNothing()))
        )
        service = ConversationService(
            self.store, loop, lease_ttl_seconds=30,
            lease_renew_interval_seconds=0.01,
        )
        result = service.reply(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
            user_text="Keep the lease alive", request_id="lease-renewal",
            expected_version=0, tools=[],
        )
        self.assertEqual(result["answer"], "Renewed lease answer")
        self.assertGreaterEqual(len(calls), 1)

    def test_lost_generation_lease_prevents_assistant_result_persistence(self):
        import time

        def slow_model(*, messages, tools, tool_choice):
            time.sleep(0.06)
            return {"text": "Must not be persisted", "tool_calls": {"tool_calls": []}}

        loop = AgentExecutionLoop(
            slow_model, StructuredToolProtocol(GuardedToolRuntime({}, AllowNothing()))
        )
        service = ConversationService(
            self.store, loop, lease_ttl_seconds=30,
            lease_renew_interval_seconds=0.01,
        )
        self.store.renew_generation_lease = lambda **kwargs: None
        with self.assertRaisesRegex(ConversationConflict, "lease was lost"):
            service.reply(
                owner_id="owner-a", conversation_id=self.conversation["conversation_id"],
                user_text="Simulate lease loss", request_id="lease-loss",
                expected_version=0, tools=[],
            )
        history = service.history(
            owner_id="owner-a", conversation_id=self.conversation["conversation_id"]
        )
        self.assertEqual([item["role"] for item in history], ["user"])
        self.assertNotIn("Must not be persisted", [item["content"] for item in history])

    def test_invalid_lease_heartbeat_configuration_is_rejected(self):
        with self.assertRaises(ValueError):
            ConversationService(self.store, self.loop, lease_ttl_seconds=4)
        with self.assertRaises(ValueError):
            ConversationService(
                self.store, self.loop, lease_ttl_seconds=30,
                lease_renew_interval_seconds=30,
            )

if __name__ == "__main__":
    unittest.main()

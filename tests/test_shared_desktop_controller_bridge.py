"""Tests for the legacy-specialist/shared-chat desktop bridge."""
import threading
import unittest
from ui.desktop.shared_desktop_controller import SharedDesktopControllerBridge


class Chat:
    def __init__(self):
        self.calls = []
        self.close_count = 0
        self.fail_authorization = False
    def respond(self, message, **kwargs):
        self.calls.append((message, kwargs))
        if self.fail_authorization:
            raise PermissionError("session expired")
        return "shared chat reply"
    def respond_with_metadata(self, message, **kwargs):
        answer = self.respond(message, **kwargs)
        return {
            "answer": answer,
            "verification": {
                "schema": "yuki.verification-provenance.v1",
                "citation_integrity": "passed",
                "independent_verifier": "accepted",
                "semantic_entailment": "not_proven",
                "reason": "verified",
            },
        }
    def list_conversations(self, *, limit=50):
        return []
    def select_conversation(self, conversation_id):
        return conversation_id
    def history(self, *, limit=100):
        return []
    def set_memory_context(self, enabled):
        self.calls.append(("memory", enabled))
    def memory_context_enabled(self):
        return True
    def memory_enabled(self):
        return True
    def set_memory_enabled(self, enabled):
        self.calls.append(("write_consent", enabled))
    def list_memories(self, *, limit=50):
        self.calls.append(("list_memories", limit))
        return [{"id": "m1", "text": "sample"}]
    def correct_memory(self, memory_id, text, *, category="note"):
        self.calls.append(("correct_memory", memory_id, text, category))
        return {"id": memory_id, "text": text}
    def forget_memory(self, memory_id):
        self.calls.append(("forget_memory", memory_id))
        return True
    def export_memory(self):
        self.calls.append(("export_memory",))
        return b"{}"
    def clear_memories(self, *, confirmed=False):
        self.calls.append(("clear_memories", confirmed))
        return 1
    def logout(self):
        self.close_count += 1


class Specialists:
    def __init__(self, *, fail_logout=False):
        self.calls = []
        self.fail_logout = fail_logout
    def _call(self, name, *args, **kwargs):
        self.calls.append((name, args, kwargs))
        if getattr(self, "fail_authorization", False):
            raise PermissionError("session expired")
        return name
    def logout(self):
        self.calls.append(("logout", (), {}))
        if self.fail_logout:
            raise OSError("revoke failed")
        return True


def add_methods(target):
    names = SharedDesktopControllerBridge._SPECIALIST_METHODS
    for name in names:
        setattr(target, name, lambda *args, _name=name, **kwargs: target._call(_name, *args, **kwargs))


class SharedDesktopControllerBridgeTests(unittest.TestCase):
    def make(self, *, fail_logout=False):
        chat = Chat()
        specialists = Specialists(fail_logout=fail_logout)
        add_methods(specialists)
        return SharedDesktopControllerBridge(chat, specialists), chat, specialists

    def test_chat_and_memory_are_routed_to_shared_controller(self):
        bridge, chat, specialists = self.make()
        self.assertEqual(bridge.respond("hello", request_id="r1"), "shared chat reply")
        bridge.set_memory_context(True)
        self.assertTrue(bridge.memory_context_enabled())
        self.assertEqual(chat.calls[0][0], "hello")
        self.assertEqual(chat.calls[0][1]["request_id"], "r1")
        self.assertEqual(chat.calls[1], ("memory", True))
        self.assertEqual(specialists.calls, [])

    def test_memory_management_is_routed_to_authenticated_chat_surface(self):
        bridge, chat, specialists = self.make()
        self.assertTrue(bridge.memory_enabled())
        bridge.set_memory_enabled(True)
        self.assertEqual(bridge.list_memories(), [{"id": "m1", "text": "sample"}])
        self.assertEqual(bridge.correct_memory("m1", "corrected")["text"], "corrected")
        self.assertTrue(bridge.forget_memory("m1"))
        self.assertEqual(bridge.export_memory(), b"{}")
        self.assertEqual(bridge.clear_memories(confirmed=True), 1)
        self.assertEqual([call[0] for call in chat.calls], [
            "write_consent", "list_memories", "correct_memory",
            "forget_memory", "export_memory", "clear_memories",
        ])
        self.assertEqual(specialists.calls, [])
    def test_specialist_approval_and_task_methods_remain_delegated(self):
        bridge, chat, specialists = self.make()
        self.assertEqual(bridge.list_specialists(), "list_specialists")
        self.assertEqual(bridge.propose_agent_plan("research"), "propose_agent_plan")
        self.assertEqual(bridge.dispatch_agent_plan("plan-1"), "dispatch_agent_plan")
        self.assertEqual(
            bridge.approve_task("task-1", expected_version=3), "approve_task",
        )
        self.assertEqual(
            [call[0] for call in specialists.calls],
            ["list_specialists", "propose_agent_plan", "dispatch_agent_plan", "approve_task"],
        )
        self.assertEqual(chat.calls, [])

    def test_logout_revokes_legacy_session_and_always_closes_shared_chat(self):
        bridge, chat, specialists = self.make()
        self.assertTrue(bridge.logout())
        self.assertEqual(specialists.calls[-1][0], "logout")
        self.assertEqual(chat.close_count, 1)
        with self.assertRaises(RuntimeError):
            bridge.respond("after logout")

    def test_shared_chat_is_closed_even_if_session_revocation_fails(self):
        bridge, chat, specialists = self.make(fail_logout=True)
        with self.assertRaisesRegex(RuntimeError, "logout"):
            bridge.logout()
        self.assertEqual(chat.close_count, 1)

    def test_failed_logout_can_retry_specialist_session_revocation(self):
        bridge, chat, specialists = self.make(fail_logout=True)
        with self.assertRaisesRegex(RuntimeError, "logout"):
            bridge.logout()
        self.assertEqual(chat.close_count, 1)
        specialists.fail_logout = False
        self.assertTrue(bridge.logout())
        self.assertEqual(chat.close_count, 1)
        self.assertEqual(
            [call[0] for call in specialists.calls].count("logout"), 2,
        )

    def test_successful_specialist_logout_is_not_repeated_when_chat_close_retries(self):
        class FlakyChat(Chat):
            def __init__(self):
                super().__init__()
                self.fail_close = True

            def logout(self):
                self.close_count += 1
                if self.fail_close:
                    raise OSError("temporary chat close failure")

        chat = FlakyChat()
        specialists = Specialists()
        add_methods(specialists)
        bridge = SharedDesktopControllerBridge(chat, specialists)

        with self.assertRaisesRegex(RuntimeError, "logout"):
            bridge.logout()
        self.assertEqual(chat.close_count, 1)
        self.assertEqual(
            [call[0] for call in specialists.calls].count("logout"), 1,
        )

        chat.fail_close = False
        self.assertFalse(bridge.logout())
        self.assertEqual(chat.close_count, 2)
        self.assertEqual(
            [call[0] for call in specialists.calls].count("logout"), 1,
        )

    def test_chat_authorization_failure_closes_both_session_surfaces(self):
        bridge, chat, specialists = self.make()
        chat.fail_authorization = True
        with self.assertRaisesRegex(PermissionError, "expired"):
            bridge.respond("hello")
        self.assertEqual(chat.close_count, 1)
        self.assertEqual(specialists.calls[-1][0], "logout")

    def test_specialist_authorization_failure_closes_both_session_surfaces(self):
        bridge, chat, specialists = self.make()
        specialists.fail_authorization = True
        with self.assertRaisesRegex(PermissionError, "expired"):
            bridge.list_specialists()
        self.assertEqual(chat.close_count, 1)
        self.assertEqual(specialists.calls[-1][0], "logout")


    def test_concurrent_logout_closes_authorization_gate_and_runs_once(self):
        entered = threading.Event()
        release = threading.Event()

        class BlockingSpecialists(Specialists):
            def logout(self):
                self.calls.append(("logout", (), {}))
                entered.set()
                if not release.wait(timeout=2):
                    raise TimeoutError("test did not release logout")
                return True

        chat = Chat()
        specialists = BlockingSpecialists()
        add_methods(specialists)
        bridge = SharedDesktopControllerBridge(chat, specialists)
        results = []
        second_started = threading.Event()

        def logout_and_record():
            try:
                results.append(("ok", bridge.logout()))
            except Exception as exc:
                results.append(("error", exc))

        worker = threading.Thread(target=logout_and_record)
        worker.start()
        self.assertTrue(entered.wait(timeout=1))
        second_worker = threading.Thread(
            target=lambda: (second_started.set(), logout_and_record())
        )
        second_worker.start()
        self.assertTrue(second_started.wait(timeout=1))
        with self.assertRaises(RuntimeError):
            bridge.respond("must be rejected during logout")
        release.set()
        worker.join(timeout=2)
        second_worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertFalse(second_worker.is_alive())
        self.assertCountEqual(results, [("ok", True), ("ok", False)])
        self.assertEqual(chat.close_count, 1)
        self.assertEqual(
            [call[0] for call in specialists.calls].count("logout"), 1,
        )

    def test_logout_waits_for_active_specialist_operation(self):
        entered = threading.Event()
        release = threading.Event()
        logout_called = threading.Event()

        class BlockingSpecialists(Specialists):
            def list_specialists(self):
                entered.set()
                if not release.wait(timeout=2):
                    raise TimeoutError("test did not release specialist operation")
                return ["research"]

            def logout(self):
                logout_called.set()
                self.calls.append(("logout", (), {}))
                return True

        chat = Chat()
        specialists = BlockingSpecialists()
        add_methods(specialists)
        # add_methods installs generic instance methods for the full contract;
        # restore this test's blocking override after that setup helper runs.
        specialists.list_specialists = BlockingSpecialists.list_specialists.__get__(
            specialists, BlockingSpecialists,
        )
        bridge = SharedDesktopControllerBridge(chat, specialists)
        operation_results = []
        logout_errors = []

        operation = threading.Thread(
            target=lambda: operation_results.append(bridge.list_specialists())
        )
        operation.start()
        self.assertTrue(entered.wait(timeout=1), "specialist operation did not start")

        def logout():
            try:
                bridge.logout()
            except Exception as exc:
                logout_errors.append(exc)

        closer = threading.Thread(target=logout)
        closer.start()
        try:
            with bridge._logout_condition:
                self.assertTrue(bridge._logout_condition.wait_for(
                    lambda: bridge._closed, timeout=1,
                ))
            self.assertFalse(logout_called.is_set())
            self.assertTrue(closer.is_alive())
        finally:
            release.set()

        operation.join(timeout=2)
        closer.join(timeout=2)
        self.assertFalse(operation.is_alive())
        self.assertFalse(closer.is_alive())
        self.assertEqual(operation_results, [["research"]])
        self.assertEqual(logout_errors, [])
        self.assertTrue(logout_called.is_set())
        self.assertEqual(chat.close_count, 1)

    def test_bridge_rejects_chat_without_verification_metadata_contract(self):
        class LegacyChat(Chat):
            respond_with_metadata = None
        with self.assertRaisesRegex(TypeError, "shared chat contract"):
            SharedDesktopControllerBridge(LegacyChat(), self.make()[2])

    def test_metadata_response_fails_closed_without_verification_provenance(self):
        bridge, chat, _ = self.make()
        chat.respond_with_metadata = lambda message, **kwargs: {
            "answer": "unverified answer", "verification": None,
        }
        with self.assertRaisesRegex(RuntimeError, "without verification provenance"):
            bridge.respond_with_metadata("show provenance")


    def test_metadata_response_rejects_malformed_provenance_fields(self):
        malformed_records = (
            {"schema": "unknown", "citation_integrity": "passed",
             "independent_verifier": "accepted", "semantic_entailment": "not_proven",
             "reason": "ok"},
            {"schema": "yuki.verification-provenance.v1", "citation_integrity": "maybe",
             "independent_verifier": "accepted", "semantic_entailment": "not_proven",
             "reason": "ok"},
            {"schema": "yuki.verification-provenance.v1", "citation_integrity": "passed",
             "independent_verifier": "accepted", "semantic_entailment": "proven",
             "reason": "ok"},
            {"schema": "yuki.verification-provenance.v1", "citation_integrity": "passed",
             "independent_verifier": "accepted", "semantic_entailment": "not_proven",
             "reason": "ok", "raw_answer": "must not cross boundary"},
            {"schema": "yuki.verification-provenance.v1", "citation_integrity": "passed",
             "independent_verifier": "accepted", "semantic_entailment": "not_proven",
             "reason": "   "},
        )
        for provenance in malformed_records:
            with self.subTest(provenance=provenance):
                bridge, chat, _ = self.make()
                chat.respond_with_metadata = lambda message, **kwargs: {
                    "answer": "must not be accepted",
                    "verification": provenance,
                }
                with self.assertRaisesRegex(RuntimeError, "valid verification provenance"):
                    bridge.respond_with_metadata("show provenance")

    def test_bridge_rejects_missing_specialist_contract(self):
        with self.assertRaises(TypeError):
            SharedDesktopControllerBridge(Chat(), object())


if __name__ == "__main__":
    unittest.main()

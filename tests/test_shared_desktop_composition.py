"""Tests for desktop composition across durable chat and specialist APIs."""
import tempfile
import unittest
from unittest.mock import patch

from ui.desktop.shared_desktop_composition import build_shared_desktop_controller


class FakeConversation:
    def __init__(self):
        self.selected = None

    def send(self, message, **kwargs):
        return {"status": "completed", "answer": "reply"}

    def list_conversations(self, *, limit=50):
        return [{"conversation_id": "conversation-1", "title": "Previous chat"}]

    def select_conversation(self, conversation_id):
        self.selected = conversation_id
        return {"conversation_id": conversation_id, "title": "Previous chat", "version": 2}

    def history(self, *, limit=100):
        return [{"role": "user", "content": "Hello"}, {"role": "assistant", "content": "Hi"}]

    def set_memory_context_enabled(self, enabled):
        self.enabled = enabled

    def memory_context_enabled(self):
        return bool(getattr(self, "enabled", False))


class FakeSession:
    def __init__(self):
        self.conversation = FakeConversation()
        self.close_count = 0

    def close(self):
        self.close_count += 1


class SpecialistController:
    def __init__(self):
        self.logout_count = 0

    def logout(self):
        self.logout_count += 1
        return True


def add_specialist_contract(target):
    names = (
        "list_specialists", "propose_agent_plan", "get_agent_plan",
        "dispatch_agent_plan", "cancel_agent_plan", "list_tasks",
        "get_task", "task_progress", "approve_task", "cancel_task",
        "preview_migration", "migrate_data", "create_backup", "restore_backup",
    )
    for name in names:
        setattr(target, name, lambda *args, _name=name, **kwargs: _name)


class SharedDesktopCompositionTests(unittest.TestCase):

    def test_composes_authenticated_skill_catalog_with_exact_session_identity(self):
        from types import SimpleNamespace
        session = FakeSession()
        specialists = SpecialistController()
        add_specialist_contract(specialists)
        identity = SimpleNamespace(actor_id="desktop-actor", session_id="session-1")
        sessions = SimpleNamespace(current_identity=lambda: identity)
        received = {}

        class FakeSkillCatalog:
            def stage(self, *args, **kwargs): return {}
            def stage_pinned(self, *args, **kwargs): return {}
            def inspect(self, *args, **kwargs): return {}
            def compatibility(self, *args, **kwargs): return {}
            def list(self, *args, **kwargs): return []
            def get(self, *args, **kwargs): return {}
            def review(self, *args, **kwargs): return {}
            def update(self, *args, **kwargs): return {}
            def remove(self, *args, **kwargs): return {}
            def enable(self, *args, **kwargs): return {}
            def disable(self, *args, **kwargs): return {}
            def revoke(self, *args, **kwargs): return {}

        def factory(**kwargs):
            received.update(kwargs)
            return FakeSkillCatalog()

        provider = SimpleNamespace(generate_chat=lambda **kwargs: {
            "text": "", "tool_calls": {"tool_calls": []},
        })
        with tempfile.TemporaryDirectory() as workspace:
            build_shared_desktop_controller(
                {"workspace": workspace}, provider=provider, identity=identity, sessions=sessions,
                specialist_controller=specialists,
                skill_catalog_factory=factory,
            )
        self.assertIs(received["identity"], identity)
        self.assertIs(received["sessions"], sessions)

    @patch("ui.desktop.shared_desktop_composition.build_authenticated_desktop_conversation")
    def test_composes_durable_chat_and_preserves_specialist_controller(self, build):
        session = FakeSession()
        build.return_value = session
        specialists = SpecialistController()
        add_specialist_contract(specialists)

        bridge = build_shared_desktop_controller(
            {"workspace": "/tmp/yuki"},
            provider=object(), identity=object(), sessions=object(), skill_catalog_factory=lambda **kwargs: None,
            specialist_controller=specialists, memory=object(),
        )

        self.assertEqual(bridge.respond("hello"), "reply")
        bridge.set_memory_context(True)
        self.assertTrue(bridge.memory_context_enabled())
        self.assertEqual(bridge.list_specialists(), "list_specialists")
        self.assertTrue(bridge.logout())
        self.assertEqual(session.close_count, 1)
        self.assertEqual(specialists.logout_count, 1)
        build.assert_called_once()

    @patch("ui.desktop.shared_desktop_composition.build_authenticated_desktop_conversation")
    def test_bridge_exposes_owner_scoped_conversation_list_selection_and_history(self, build):
        session = FakeSession()
        build.return_value = session
        specialists = SpecialistController()
        add_specialist_contract(specialists)
        bridge = build_shared_desktop_controller(
            {}, provider=object(), identity=object(), sessions=object(), skill_catalog_factory=lambda **kwargs: None,
            specialist_controller=specialists,
        )

        conversations = bridge.list_conversations(limit=10)
        selected = bridge.select_conversation("conversation-1")
        history = bridge.history(limit=20)

        self.assertEqual(conversations[0]["conversation_id"], "conversation-1")
        self.assertEqual(selected["conversation_id"], "conversation-1")
        self.assertEqual(session.conversation.selected, "conversation-1")
        self.assertEqual([item["role"] for item in history], ["user", "assistant"])
        bridge.logout()
        with self.assertRaisesRegex(RuntimeError, "closed"):
            bridge.history()

    @patch("ui.desktop.shared_desktop_composition.build_authenticated_desktop_conversation")
    def test_invalid_specialist_contract_closes_new_conversation_session(self, build):
        session = FakeSession()
        build.return_value = session

        with self.assertRaises(TypeError):
            build_shared_desktop_controller(
                {}, provider=object(), identity=object(), sessions=object(), skill_catalog_factory=lambda **kwargs: None,
                specialist_controller=object(),
            )

        self.assertEqual(session.close_count, 1)

    @patch("ui.desktop.shared_desktop_composition.build_authenticated_desktop_conversation")
    def test_failed_chat_composition_logs_out_existing_specialist_controller(self, build):
        specialists = SpecialistController()
        add_specialist_contract(specialists)
        error = RuntimeError("store initialization failed")
        build.side_effect = error

        with self.assertRaisesRegex(RuntimeError, "store initialization failed"):
            build_shared_desktop_controller(
                {}, provider=object(), identity=object(), sessions=object(), skill_catalog_factory=lambda **kwargs: None,
                specialist_controller=specialists, memory=object(),
            )

        self.assertEqual(specialists.logout_count, 1)

    @patch("ui.desktop.shared_desktop_composition.build_authenticated_desktop_conversation")
    def test_bridge_validation_failure_closes_chat_and_logs_out_specialist(self, build):
        session = FakeSession()
        build.return_value = session
        specialists = SpecialistController()

        with self.assertRaises(TypeError):
            build_shared_desktop_controller(
                {}, provider=object(), identity=object(), sessions=object(), skill_catalog_factory=lambda **kwargs: None,
                specialist_controller=specialists, memory=object(),
            )

        self.assertEqual(session.close_count, 1)
        self.assertEqual(specialists.logout_count, 1)

    @patch("ui.desktop.shared_desktop_composition.build_authenticated_desktop_conversation")
    def test_composition_passes_owner_and_storage_dependencies_unchanged(self, build):
        session = FakeSession()
        build.return_value = session
        specialists = SpecialistController()
        add_specialist_contract(specialists)
        config = {"storage_backend": "sqlite"}
        provider = object()
        from types import SimpleNamespace
        identity = SimpleNamespace(actor_id="desktop-test-owner", session_id="session-1")
        sessions = SimpleNamespace(current_identity=lambda: identity)
        memory = object()
        store_factory = lambda _config: None
        skill_catalog = SimpleNamespace(**{
            name: (lambda *args, **kwargs: None)
            for name in (
                "stage", "stage_pinned", "list", "get", "inspect", "compatibility",
                "review", "update", "remove", "enable", "disable", "revoke",
            )
        })
        skill_catalog_factory = lambda **kwargs: skill_catalog

        build_shared_desktop_controller(
            config, provider=provider, identity=identity, sessions=sessions,
            specialist_controller=specialists, memory=memory,
            store_factory=store_factory, skill_catalog_factory=skill_catalog_factory,
        )

        kwargs = build.call_args.kwargs
        self.assertIs(kwargs["provider"], provider)
        self.assertIs(kwargs["identity"], identity)
        self.assertIs(kwargs["sessions"], sessions)
        self.assertIs(kwargs["memory"], memory)
        self.assertIs(kwargs["store_factory"], store_factory)
        self.assertIs(build.call_args.args[0], config)


    @patch("ui.desktop.shared_desktop_composition.build_authenticated_desktop_conversation")
    def test_cleanup_failures_are_retained_without_masking_composition_error(self, build):
        class BrokenSession(FakeSession):
            def close(self):
                self.close_count += 1
                raise OSError("conversation close failed")

        class BrokenSpecialist:
            def logout(self):
                raise RuntimeError("specialist logout failed")

        session = BrokenSession()
        build.return_value = session
        specialists = BrokenSpecialist()

        with self.assertRaises(TypeError) as raised:
            build_shared_desktop_controller(
                {}, provider=object(), identity=object(), sessions=object(),
                specialist_controller=specialists,
                skill_catalog_factory=lambda **kwargs: None,
            )

        self.assertEqual(session.close_count, 1)
        failures = raised.exception.yuki_cleanup_failures
        self.assertEqual(len(failures), 2)
        self.assertIs(failures[0][0], session)
        self.assertIs(failures[1][0], specialists)
        self.assertIsInstance(failures[0][1], OSError)
        self.assertIsInstance(failures[1][1], RuntimeError)

    @patch("ui.desktop.shared_desktop_composition.build_authenticated_desktop_conversation")
    def test_base_exception_during_skill_composition_still_revokes_session(self, build):
        session = FakeSession()
        build.return_value = session
        specialists = SpecialistController()
        add_specialist_contract(specialists)

        def interrupted(**kwargs):
            raise KeyboardInterrupt("skill composition interrupted")

        with self.assertRaisesRegex(KeyboardInterrupt, "skill composition interrupted"):
            build_shared_desktop_controller(
                {}, provider=object(), identity=object(), sessions=object(),
                specialist_controller=specialists, skill_catalog_factory=interrupted,
            )

        self.assertEqual(session.close_count, 1)
        self.assertEqual(specialists.logout_count, 1)


if __name__ == "__main__":
    unittest.main()

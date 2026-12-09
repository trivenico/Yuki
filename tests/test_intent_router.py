import unittest

from core.intent_router import IntentRouter


class IntentRouterTests(unittest.TestCase):
    def setUp(self):
        self.router = IntentRouter()

    def test_explicit_memory_write_requires_consent(self):
        intent = self.router.route("Remember that I prefer concise answers")
        self.assertEqual(intent.name, "remember")
        self.assertTrue(intent.requires_consent)
        self.assertFalse(intent.requires_approval)

    def test_memory_recall_is_separate_from_memory_write(self):
        intent = self.router.route("What do you remember about my project?")
        self.assertEqual(intent.name, "retrieve")
        self.assertTrue(intent.requires_consent)

    def test_external_side_effects_require_approval(self):
        intent = self.router.route("Send the report to the team")
        self.assertEqual(intent.name, "execute")
        self.assertTrue(intent.requires_approval)

    def test_planning_does_not_execute(self):
        intent = self.router.route("Help me plan a secure app")
        self.assertEqual(intent.name, "plan")
        self.assertTrue(intent.requires_approval)

    def test_normal_conversation_defaults_to_chat(self):
        self.assertEqual(self.router.route("Explain how DNS works").name, "chat")

    def test_empty_input_requests_clarification(self):
        self.assertEqual(self.router.route("   ").name, "clarify")

    def test_rejects_non_text_and_oversized_input(self):
        with self.assertRaises(TypeError):
            self.router.route(None)
        with self.assertRaises(ValueError):
            self.router.route("x" * (self.router.MAX_INPUT_CHARS + 1))


if __name__ == "__main__":
    unittest.main()

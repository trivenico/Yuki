import unittest

from providers.offline import OfflineProvider


class OfflineProviderTests(unittest.TestCase):
    def setUp(self):
        self.provider = OfflineProvider()

    def test_is_available_without_external_runtime(self):
        self.assertTrue(self.provider.is_available())

    def test_empty_prompt_returns_guidance(self):
        self.assertIn("enter a message", self.provider.generate(""))

    def test_reply_discloses_deterministic_mode(self):
        reply = self.provider.generate("What are you?")
        self.assertIn("deterministic offline mode", reply)
        self.assertIn("don't load a language model", reply)

    def test_chat_uses_latest_user_message_and_never_proposes_tools(self):
        result = self.provider.generate_chat(
            messages=[
                {"role": "user", "content": "first"},
                {"role": "assistant", "content": "ack"},
                {"role": "user", "content": "hello"},
            ],
            tools=[],
        )
        self.assertIn("Hello!", result["text"])
        self.assertEqual(result["tool_calls"], {"tool_calls": []})

    def test_tool_proposals_are_rejected(self):
        with self.assertRaisesRegex(ValueError, "does not execute"):
            self.provider.generate_chat(
                messages=[{"role": "user", "content": "run"}],
                tools=[{"type": "function"}],
            )

    def test_invalid_message_content_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "content must be text"):
            self.provider.generate_chat(
                messages=[{"role": "user", "content": object()}],
                tools=[],
            )

    def test_oversized_transcript_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "offline limit"):
            self.provider.generate_chat(
                messages=[{"role": "user", "content": "x" * 20_001}],
                tools=[],
            )


if __name__ == "__main__":
    unittest.main()

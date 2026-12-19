import unittest

from core.tool_execution_context import ToolExecutionContext


class ToolExecutionContextTests(unittest.TestCase):
    def test_token_is_not_exposed_in_repr(self):
        context = ToolExecutionContext("actor-1", "secret-session-token", "request-1")
        self.assertNotIn("secret-session-token", repr(context))
        self.assertEqual(context.actor_id, "actor-1")
        self.assertEqual(context.request_id, "request-1")

    def test_rejects_empty_unbounded_and_control_character_fields(self):
        invalid = (
            ("", "token", "request"),
            ("actor", "", "request"),
            ("actor", "token", ""),
            ("actor", "token", "bad\x00request"),
            ("a" * 257, "token", "request"),
            ("actor", "t" * 513, "request"),
        )
        for values in invalid:
            with self.subTest(values=values), self.assertRaises(ValueError):
                ToolExecutionContext(*values)


if __name__ == "__main__":
    unittest.main()

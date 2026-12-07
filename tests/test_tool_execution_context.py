import unittest

from core.tool_execution_context import ToolExecutionContext


class ToolExecutionContextTests(unittest.TestCase):
    def test_context_is_immutable_and_hides_bearer_from_repr(self):
        context = ToolExecutionContext(
            actor_id="actor-1", session_token="sensitive-session",
            request_id="request-1",
        )
        self.assertNotIn("sensitive-session", repr(context))
        self.assertEqual(context.actor_id, "actor-1")
        other_session = ToolExecutionContext(
            actor_id="actor-1", session_token="different-session",
            request_id="request-1",
        )
        self.assertNotEqual(context, other_session)
        with self.assertRaises((AttributeError, TypeError)):
            context.actor_id = "attacker"

    def test_context_rejects_empty_oversized_and_nul_values(self):
        for values in (
            ("", "session", "request"),
            ("actor", "", "request"),
            ("actor", "session", ""),
            ("a" * 257, "session", "request"),
            ("actor", "s" * 257, "request"),
            ("actor", "session", "r" * 161),
            ("actor\x00bad", "session", "request"),
        ):
            with self.subTest(values=values):
                with self.assertRaises(ValueError):
                    ToolExecutionContext(*values)


if __name__ == "__main__":
    unittest.main()

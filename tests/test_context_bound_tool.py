import json
import unittest

from core.context_bound_tool import ContextBoundToolHandler
from core.tool_execution_context import ToolExecutionContext


class ContextBoundToolHandlerTests(unittest.TestCase):
    def setUp(self):
        self.context = ToolExecutionContext("owner-1", "session-secret", "request-1")
        self.calls = []
        self.authorization_calls = []

    def _handler(self, authorize=lambda context, arguments: True):
        def check(context, arguments):
            self.authorization_calls.append((context, dict(arguments)))
            return authorize(context, arguments)

        def execute(context, arguments):
            self.calls.append((context, dict(arguments)))
            return {"ok": True, "resource": arguments.get("resource")}

        return ContextBoundToolHandler(check, execute)

    def test_authorizes_each_call_with_trusted_context_and_parsed_arguments(self):
        handler = self._handler()
        argument = json.dumps({"resource": "doc-1"})
        self.assertEqual(handler.invoke_with_context(argument, self.context),
                         "{'ok': True, 'resource': 'doc-1'}")
        self.assertEqual(self.authorization_calls, [(self.context, {"resource": "doc-1"})])
        self.assertEqual(self.calls, [(self.context, {"resource": "doc-1"})])

    def test_denial_prevents_execution(self):
        handler = self._handler(lambda _context, _arguments: False)
        result = handler.invoke_with_context('{"resource":"doc-1"}', self.context)
        self.assertIn("blocked", result)
        self.assertEqual(len(self.authorization_calls), 1)
        self.assertEqual(self.calls, [])

    def test_authorization_exception_fails_closed(self):
        def broken(_context, _arguments):
            raise RuntimeError("database unavailable")
        handler = self._handler(broken)
        result = handler.invoke_with_context("{}", self.context)
        self.assertIn("blocked", result)
        self.assertEqual(self.calls, [])

    def test_only_exact_true_authorizes(self):
        handler = self._handler(lambda _context, _arguments: 1)
        self.assertIn("blocked", handler.invoke_with_context("{}", self.context))
        self.assertEqual(self.calls, [])

    def test_invalid_context_and_non_object_json_are_rejected(self):
        handler = self._handler()
        self.assertIn("context", handler.invoke_with_context("{}", None))
        for argument in ("[]", "null", '"text"', "NaN", '{"x":1}\x00'):
            with self.subTest(argument=argument):
                self.assertTrue(handler.invoke_with_context(argument, self.context))
        self.assertEqual(self.calls, [])

    def test_duplicate_json_keys_are_rejected_before_authorization(self):
        handler = self._handler()
        result = handler.invoke_with_context('{"resource":"a","resource":"b"}', self.context)
        self.assertIn("valid bounded JSON", result)
        self.assertEqual(self.authorization_calls, [])
        self.assertEqual(self.calls, [])

    def test_nested_arguments_are_immutable_for_both_callbacks(self):
        observed = []

        def authorize(_context, arguments):
            with self.assertRaises(TypeError):
                arguments["nested"]["value"] = "changed"
            with self.assertRaises((AttributeError, TypeError)):
                arguments["items"].append("changed")
            return True

        def execute(_context, arguments):
            observed.append((arguments["nested"]["value"], arguments["items"]))
            return "ok"

        handler = ContextBoundToolHandler(authorize, execute)
        self.assertEqual(
            handler.invoke_with_context(
                '{"nested":{"value":"original"},"items":["a"]}', self.context
            ),
            "ok",
        )
        self.assertEqual(observed, [("original", ("a",))])

    def test_oversized_arguments_are_rejected_before_authorization(self):
        handler = self._handler()
        result = handler.invoke_with_context('{"x":"' + ("a" * 9000) + '"}', self.context)
        self.assertIn("large", result)
        self.assertEqual(self.authorization_calls, [])
        self.assertEqual(self.calls, [])

    def test_legacy_call_path_never_executes(self):
        handler = self._handler()
        self.assertIn("context", handler("{}"))
        self.assertEqual(self.authorization_calls, [])
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()

"""Tests for guarded CLI tool dispatch."""
import unittest

from core.guarded_tool_runtime import GuardedToolRuntime, SessionBoundToolHandler
from core.tool_execution_context import ToolExecutionContext


class Policy:
    def __init__(self, allowed=True):
        self.allowed = allowed

    def authorize_tool(self, name):
        return self.allowed


class GuardedToolRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.events = []
        self.runtime = GuardedToolRuntime(
            {"echo": lambda argument: self.calls.append(argument) or argument},
            Policy(),
            audit=lambda action, outcome: self.events.append((action, outcome)),
            max_argument_chars=10,
            max_result_chars=5,
            legacy_tools={"echo"},
        )

    def test_registered_tool_runs_and_audits_metadata(self):
        self.assertEqual(self.runtime.invoke("echo", "hello"), "hello")
        self.assertEqual(self.calls, ["hello"])
        self.assertEqual(self.events[-1], ("tool:echo", "completed"))

    def test_denied_tool_does_not_execute(self):
        runtime = GuardedToolRuntime(
            {"echo": lambda argument: self.calls.append(argument) or argument},
            Policy(False), legacy_tools={"echo"},
        )
        self.assertIn("blocked", runtime.invoke("echo", "hello"))
        self.assertEqual(self.calls, [])

    def test_unknown_and_oversized_arguments_fail_closed(self):
        self.assertEqual(self.runtime.invoke("missing"), "Unknown tool.")
        self.assertIn("too long", self.runtime.invoke("echo", "x" * 11))
        self.assertEqual(self.calls, [])

    def test_result_is_bounded(self):
        self.assertEqual(self.runtime.invoke("echo", "123456789"), "12345… [truncated]")

    def test_tool_exception_does_not_leak_exception(self):
        runtime = GuardedToolRuntime({"bad": lambda _: 1 / 0}, Policy(), legacy_tools={"bad"})
        self.assertEqual(runtime.invoke("bad"), "The tool failed. Check the input and try again.")

    def test_policy_exception_denies_execution(self):
        class BrokenPolicy:
            def authorize_tool(self, name):
                raise RuntimeError("policy failure")
        runtime = GuardedToolRuntime({"echo": lambda _: self.calls.append("ran")}, BrokenPolicy(), legacy_tools={"echo"})
        self.assertIn("blocked", runtime.invoke("echo"))
        self.assertEqual(self.calls, [])

    def test_rejects_non_dictionary_registry_and_non_callable_handlers(self):
        with self.assertRaises(TypeError):
            GuardedToolRuntime([], Policy())
        with self.assertRaises(TypeError):
            GuardedToolRuntime({"echo": "not callable"}, Policy())

    def test_rejects_invalid_names_and_policy_contract(self):
        for name in ("", "x" * 129, 123):
            with self.subTest(name=name), self.assertRaises((TypeError, ValueError)):
                GuardedToolRuntime({name: lambda _: "ok"}, Policy())
        with self.assertRaises(TypeError):
            GuardedToolRuntime({"echo": lambda _: "ok"}, object())

    def test_rejects_invalid_limits(self):
        for value in (0, -1, True, 1.5, "5", 1_000_001):
            with self.subTest(argument_limit=value), self.assertRaises(ValueError):
                GuardedToolRuntime({"echo": lambda _: "ok"}, Policy(), max_argument_chars=value)
            with self.subTest(result_limit=value), self.assertRaises(ValueError):
                GuardedToolRuntime({"echo": lambda _: "ok"}, Policy(), max_result_chars=value)

    def test_audit_failure_does_not_change_authorization_or_result(self):
        runtime = GuardedToolRuntime(
            {"echo": lambda argument: argument},
            Policy(),
            audit=lambda *_: (_ for _ in ()).throw(OSError("audit unavailable")),
            legacy_tools={"echo"},
        )
        self.assertEqual(runtime.invoke("echo", "ok"), "ok")


    def test_context_required_tool_receives_trusted_context_out_of_band(self):
        observed = []

        class ProtectedHandler:
            def __call__(self, argument):
                raise AssertionError("legacy handler path must not be used")

            def invoke_with_context(self, argument, context):
                observed.append((argument, context.actor_id, context.session_token, context.request_id))
                return "authorized"

        handler = ProtectedHandler()
        runtime = GuardedToolRuntime(
            {"knowledge.search": handler}, Policy(),
            context_required_tools={"knowledge.search"},
        )
        self.assertIn("authenticated execution context is required",
                      runtime.invoke("knowledge.search", "{}"))
        context = ToolExecutionContext(
            actor_id="actor-1", session_token="secret-token-value", request_id="request-1"
        )
        self.assertEqual(
            runtime.invoke("knowledge.search", "{}", execution_context=context),
            "authorized",
        )
        self.assertEqual(observed, [("{}", "actor-1", "secret-token-value", "request-1")])
        self.assertNotIn("secret-token-value", repr(context))

    def test_context_required_tool_must_be_explicitly_registered(self):
        with self.assertRaises(ValueError):
            GuardedToolRuntime({"echo": lambda value: value}, Policy(),
                               context_required_tools={"missing"})
        with self.assertRaises(TypeError):
            GuardedToolRuntime({"echo": lambda value: value}, Policy(),
                               context_required_tools={"echo"})

    def test_invalid_execution_context_fails_closed(self):
        runtime = GuardedToolRuntime(
            {"echo": lambda value: value}, Policy(), legacy_tools={"echo"},
        )
        self.assertEqual(
            runtime.invoke("echo", "ok", execution_context=object()),
            "Tool execution context is invalid.",
        )


    def test_context_required_tool_rejects_model_selected_identity_even_with_context(self):
        invoked = []
        class ProtectedHandler:
            def __call__(self, argument):
                raise AssertionError("context-aware handler path required")
            def invoke_with_context(self, argument, context):
                invoked.append(argument)
                return "should not run"

        runtime = GuardedToolRuntime(
            {"knowledge.search": ProtectedHandler()}, Policy(),
            context_required_tools={"knowledge.search"},
        )
        context = ToolExecutionContext(
            actor_id="trusted-actor", session_token="trusted-session", request_id="trusted-request"
        )
        for arguments in (
            '{"query":"x","session_token":"forged"}',
            '{"query":"x","workspace_id":"other"}',
            '{"query":"x","nested":{"source_id":"other"}}',
            '{"query":"x","request_id":"forged"}',
        ):
            with self.subTest(arguments=arguments):
                result = runtime.invoke(
                    "knowledge.search", arguments, execution_context=context
                )
                self.assertIn("cannot select identity or workspace scope", result)
        self.assertEqual(invoked, [])


    def test_registry_defaults_to_context_required_and_requires_explicit_legacy_allowlist(self):
        with self.assertRaisesRegex(TypeError, "context-required tools must implement invoke_with_context"):
            GuardedToolRuntime({"sensitive.read": lambda _: "private"}, Policy())
        runtime = GuardedToolRuntime(
            {"public.echo": lambda value: value}, Policy(), legacy_tools={"public.echo"}
        )
        self.assertEqual(runtime.invoke("public.echo", "ok"), "ok")

    def test_registry_rejects_unclassified_or_overlapping_tools(self):
        with self.assertRaisesRegex(ValueError, "every registered tool must be classified"):
            GuardedToolRuntime(
                {"protected": self._protected_handler(), "unclassified": lambda _: "x"},
                Policy(), context_required_tools={"protected"},
            )
        with self.assertRaisesRegex(ValueError, "cannot be both"):
            GuardedToolRuntime(
                {"public": lambda _: "x"}, Policy(),
                context_required_tools={"public"}, legacy_tools={"public"},
            )

    @staticmethod
    def _protected_handler():
        class Handler:
            def __call__(self, argument):
                raise AssertionError("legacy path must not be used")
            def invoke_with_context(self, argument, context):
                return "protected"
        return Handler()

    def test_session_bound_handler_denies_revoked_session_before_reader(self):
        from core.auth import BuiltInAuthService
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            auth.bootstrap_admin("secure-admin", "a-secure-test-password")
            issued = auth.authenticate("secure-admin", "a-secure-test-password")
            self.assertTrue(auth.revoke_session(issued.token))
            reads = []
            handler = SessionBoundToolHandler(auth, lambda argument, principal: reads.append(argument) or "private")
            context = ToolExecutionContext(
                actor_id=issued.user.user_id, session_token=issued.token, request_id="revoked-request"
            )
            self.assertEqual(handler.invoke_with_context("{}", context), "Protected data access denied.")
            self.assertEqual(reads, [])

    def test_session_bound_handler_discards_content_if_revoked_during_read(self):
        from core.auth import BuiltInAuthService
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            auth.bootstrap_admin("secure-admin", "a-secure-test-password")
            issued = auth.authenticate("secure-admin", "a-secure-test-password")
            reads = []
            def reader(argument, principal):
                reads.append(principal.user_id)
                auth.revoke_session(issued.token)
                return "PRIVATE EXCERPT MUST NOT ESCAPE"
            handler = SessionBoundToolHandler(auth, reader)
            context = ToolExecutionContext(
                actor_id=issued.user.user_id, session_token=issued.token, request_id="raced-request"
            )
            result = handler.invoke_with_context("{}", context)
            self.assertEqual(result, "Protected data access denied.")
            self.assertEqual(reads, [issued.user.user_id])
            self.assertNotIn("PRIVATE EXCERPT", result)


    def test_session_bound_handler_revalidates_after_result_materialization(self):
        from core.auth import BuiltInAuthService
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            auth.bootstrap_admin("secure-admin", "a-secure-test-password")
            issued = auth.authenticate("secure-admin", "a-secure-test-password")

            class LazyResult:
                def __str__(self):
                    auth.revoke_session(issued.token)
                    return "PRIVATE LAZY RESULT"

            handler = SessionBoundToolHandler(auth, lambda argument, principal: LazyResult())
            context = ToolExecutionContext(
                actor_id=issued.user.user_id, session_token=issued.token,
                request_id="lazy-result-revocation-race",
            )
            result = handler.invoke_with_context("{}", context)
            self.assertEqual(result, "Protected data access denied.")
            self.assertNotIn("PRIVATE LAZY RESULT", result)

    def test_session_bound_handler_discards_content_after_authorization_changes_and_reverts(self):
        from core.auth import BuiltInAuthService
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite"), password_iterations=100_000)
            admin = auth.bootstrap_admin("secure-admin", "a-secure-test-password")
            issued = auth.authenticate("secure-admin", "a-secure-test-password")
            initial_version = issued.user.authorization_version

            def reader(argument, principal):
                self.assertEqual(principal.authorization_version, initial_version)
                # Keep the bearer session active, change the role, then restore
                # it. A role-only before/after comparison would miss this race.
                with auth._connect() as db:
                    db.execute(
                        "UPDATE auth_users SET role='user' WHERE user_id=?",
                        (admin.user_id,),
                    )
                with auth._connect() as db:
                    db.execute(
                        "UPDATE auth_users SET role='admin' WHERE user_id=?",
                        (admin.user_id,),
                    )
                current = auth.resolve_session(issued.token)
                self.assertIsNotNone(current)
                self.assertEqual(current.user_id, admin.user_id)
                self.assertEqual(current.role, "admin")
                self.assertGreater(current.authorization_version, initial_version)
                return "PRIVATE RESULT MUST NOT ESCAPE"

            handler = SessionBoundToolHandler(auth, reader)
            context = ToolExecutionContext(
                actor_id=admin.user_id, session_token=issued.token,
                request_id="authorization-change-revert-race",
            )
            result = handler.invoke_with_context("{}", context)
            self.assertEqual(result, "Protected data access denied.")
            self.assertNotIn("PRIVATE RESULT", result)



if __name__ == "__main__":
    unittest.main()

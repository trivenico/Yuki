"""Tests for guarded CLI tool dispatch."""
import unittest

from core.guarded_tool_runtime import GuardedToolRuntime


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
        )

    def test_tool_names_exposes_an_immutable_registry_snapshot(self):
        self.assertEqual(self.runtime.tool_names, frozenset({"echo"}))
        self.assertIsInstance(self.runtime.tool_names, frozenset)

    def test_registered_tool_runs_and_audits_metadata(self):
        self.assertEqual(self.runtime.invoke("echo", "hello"), "hello")
        self.assertEqual(self.calls, ["hello"])
        self.assertEqual(self.events[-1], ("tool:echo", "completed"))

    def test_denied_tool_does_not_execute(self):
        runtime = GuardedToolRuntime(
            {"echo": lambda argument: self.calls.append(argument) or argument},
            Policy(False),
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
        runtime = GuardedToolRuntime({"bad": lambda _: 1 / 0}, Policy())
        self.assertEqual(runtime.invoke("bad"), "The tool failed. Check the input and try again.")

    def test_policy_must_return_literal_true_to_authorize(self):
        for decision in ("yes", 1, object(), ["allow"]):
            with self.subTest(decision=type(decision).__name__):
                class NonBooleanPolicy:
                    def authorize_tool(self, name):
                        return decision
                runtime = GuardedToolRuntime(
                    {"echo": lambda _: self.calls.append("ran") or "ok"},
                    NonBooleanPolicy(),
                )
                self.assertIn("blocked", runtime.invoke("echo", "hello"))
        self.assertEqual(self.calls, [])

    def test_policy_exception_denies_execution(self):
        class BrokenPolicy:
            def authorize_tool(self, name):
                raise RuntimeError("policy failure")
        runtime = GuardedToolRuntime({"echo": lambda _: self.calls.append("ran")}, BrokenPolicy())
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

    def test_audit_failure_does_not_change_legacy_authorization_or_result(self):
        runtime = GuardedToolRuntime(
            {"echo": lambda argument: argument},
            Policy(),
            audit=lambda *_: (_ for _ in ()).throw(OSError("audit unavailable")),
        )
        self.assertEqual(runtime.invoke("echo", "ok"), "ok")

    def test_strict_audit_requires_a_sink(self):
        with self.assertRaises(ValueError):
            GuardedToolRuntime({"echo": lambda _: "ok"}, Policy(), require_audit=True)

    def test_strict_audit_failure_prevents_dispatch(self):
        runtime = GuardedToolRuntime(
            {"echo": lambda argument: self.calls.append(argument) or argument},
            Policy(),
            audit=lambda *_: (_ for _ in ()).throw(OSError("audit unavailable")),
            require_audit=True,
        )
        self.assertIn("required audit record", runtime.invoke("echo", "do-it"))
        self.assertEqual(self.calls, [])

    def test_strict_audit_failure_does_not_dispatch_when_sink_returns_false(self):
        runtime = GuardedToolRuntime(
            {"echo": lambda argument: self.calls.append(argument) or argument},
            Policy(),
            audit=lambda *_: False,
            require_audit=True,
        )
        self.assertIn("required audit record", runtime.invoke("echo", "side-effect"))
        self.assertEqual(self.calls, [])

    def test_strict_audit_records_intent_before_dispatch(self):
        runtime = GuardedToolRuntime(
            {"echo": lambda argument: self.calls.append(argument) or argument},
            Policy(),
            audit=lambda action, outcome: self.events.append((action, outcome)),
            require_audit=True,
        )
        self.assertEqual(runtime.invoke("echo", "ok"), "ok")
        self.assertEqual(self.events[-2:], [
            ("tool:echo", "dispatch_authorized"),
            ("tool:echo", "completed"),
        ])

    def test_strict_completion_audit_failure_warns_not_to_retry(self):
        outcomes = []
        def audit(action, outcome):
            outcomes.append(outcome)
            if outcome == "completed":
                raise OSError("audit unavailable")
        runtime = GuardedToolRuntime(
            {"echo": lambda argument: self.calls.append(argument) or argument},
            Policy(),
            audit=audit,
            require_audit=True,
        )
        self.assertIn("Inspect the operation before retrying", runtime.invoke("echo", "side-effect"))
        self.assertEqual(self.calls, ["side-effect"])
        self.assertEqual(outcomes, ["dispatch_authorized", "completed"])

    def test_strict_failure_audit_failure_reports_uncertain_side_effect(self):
        outcomes = []
        def audit(action, outcome):
            outcomes.append(outcome)
            if outcome == "failed":
                raise OSError("audit unavailable")
        def partially_failing_tool(argument):
            self.calls.append(argument)
            raise RuntimeError("side effect may already have happened")
        runtime = GuardedToolRuntime(
            {"echo": partially_failing_tool},
            Policy(),
            audit=audit,
            require_audit=True,
        )
        self.assertIn(
            "Inspect the operation before retrying",
            runtime.invoke("echo", "partial-side-effect"),
        )
        self.assertEqual(self.calls, ["partial-side-effect"])
        self.assertEqual(outcomes, ["dispatch_authorized", "failed"])


if __name__ == "__main__":
    unittest.main()

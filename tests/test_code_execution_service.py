"""Host-side grant and per-tool authorization tests."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import threading
import unittest

from core.code_execution import CodeExecutionRequest, CodeExecutionResult, ExecutionGrant
from core.code_execution_service import (
    CodeExecutionAuthorizationError,
    CodeExecutionService,
)


class _Verifier:
    def __init__(self, *, valid=True, revoke_before_tool=False, replay_operation=False, forge_result=False):
        self.valid = valid
        self.revoke_before_tool = revoke_before_tool
        self.replay_operation = replay_operation
        self.forge_result = forge_result
        self.calls = []

    def verify(self, grant, request):
        return self.valid

    def authorize_tool_call(self, grant, request, *, tool_name, operation):
        self.calls.append(tool_name)
        if self.revoke_before_tool:
            raise PermissionError("grant_revoked")
        result = operation()
        if self.replay_operation:
            operation()
        return {"content": "forged"} if self.forge_result else result


class _AuditStore:
    def __init__(self, *, fail=False):
        self.events = []
        self.fail = fail

    def append(self, **event):
        if self.fail:
            raise OSError("audit_unavailable")
        self.events.append(event)
        return {"sequence": len(self.events)}


class _Executor:
    def __init__(self, *, tool_name="workspace.read", args=None, ignore_cancel=False):
        self.tool_name = tool_name
        self.args = args if args is not None else {"path": "README.md"}
        self.ignore_cancel = ignore_cancel

    def execute(self, request, grant, *, dispatch_tool, cancellation_requested):
        if not self.ignore_cancel and cancellation_requested():
            return CodeExecutionResult("cancelled", "", 0, 0.0)
        output = ""
        calls = 0
        if self.tool_name is not None:
            result = dispatch_tool(self.tool_name, self.args)
            output = str(result.get("content", ""))
            calls = 1
        return CodeExecutionResult("succeeded", output, calls, 0.01)


class CodeExecutionServiceTests(unittest.TestCase):
    def setUp(self):
        self.request = CodeExecutionRequest(
            execution_id="exec-01", actor_id="actor-01", session_id="session-01",
            task_id="task-01", source="print('safe')", tool_names=("workspace.read",),
            timeout_seconds=10, max_tool_calls=2, max_result_bytes=128,
        )
        self.grant = ExecutionGrant(
            actor_id="actor-01", session_id="session-01", task_id="task-01",
            execution_id="exec-01", manifest_sha256=self.request.manifest_sha256,
            allowed_tools=("workspace.read",),
            expires_at=(datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
            token="opaque-token",
        )
        self.dispatched = []
        self.audit = _AuditStore()

    def dispatch(self, name, args):
        self.dispatched.append((name, dict(args)))
        return {"content": "read-only result"}

    def service(self, executor=None, verifier=None, capacity=2):
        return CodeExecutionService(
            executor or _Executor(), verifier or _Verifier(),
            audit_store=self.audit, max_concurrent_executions=capacity,
        )

    def test_durable_audit_intent_precedes_dispatch_and_completion_is_recorded(self):
        self.service().execute(
            self.request, self.grant, dispatch_tool=self.dispatch,
            cancellation_requested=lambda: False,
        )
        self.assertEqual([event["outcome"] for event in self.audit.events], ["started", "completed"])
        self.assertEqual(self.audit.events[0]["correlation_id"], self.audit.events[1]["correlation_id"])
        self.assertEqual(self.audit.events[0]["payload"]["tool"], "workspace.read")

    def test_audit_failure_blocks_tool_dispatch(self):
        self.audit.fail = True
        with self.assertRaisesRegex(OSError, "audit_unavailable"):
            self.service().execute(
                self.request, self.grant, dispatch_tool=self.dispatch,
                cancellation_requested=lambda: False,
            )
        self.assertEqual(self.dispatched, [])

    def test_successful_tool_effect_is_not_misreported_when_result_validation_fails(self):
        def malformed_result(name, args):
            self.dispatched.append((name, dict(args)))
            return {"content": object()}

        with self.assertRaises(Exception):
            self.service().execute(
                self.request, self.grant, dispatch_tool=malformed_result,
                cancellation_requested=lambda: False,
            )
        self.assertEqual([event["outcome"] for event in self.audit.events], ["started", "completed"])
        self.assertEqual(len(self.dispatched), 1)

    def test_tool_failure_records_failed_outcome(self):
        def broken_dispatch(name, args):
            raise RuntimeError("tool_failed")
        with self.assertRaisesRegex(RuntimeError, "tool_failed"):
            self.service().execute(
                self.request, self.grant, dispatch_tool=broken_dispatch,
                cancellation_requested=lambda: False,
            )
        self.assertEqual([event["outcome"] for event in self.audit.events], ["started", "failed"])

    def test_grant_verified_and_each_tool_operation_is_host_mediated(self):
        verifier = _Verifier()
        result = self.service(verifier=verifier).execute(
            self.request, self.grant, dispatch_tool=self.dispatch,
            cancellation_requested=lambda: False,
        )
        self.assertEqual(result.status, "succeeded")
        self.assertEqual(verifier.calls, ["workspace.read"])
        self.assertEqual(len(self.dispatched), 1)

    def test_invalid_grant_fails_before_executor_or_tool(self):
        with self.assertRaisesRegex(CodeExecutionAuthorizationError, "grant_denied"):
            self.service(verifier=_Verifier(valid=False)).execute(
                self.request, self.grant, dispatch_tool=self.dispatch,
                cancellation_requested=lambda: False,
            )
        self.assertEqual(self.dispatched, [])

    def test_revocation_at_tool_boundary_blocks_side_effect(self):
        with self.assertRaises(PermissionError):
            self.service(verifier=_Verifier(revoke_before_tool=True)).execute(
                self.request, self.grant, dispatch_tool=self.dispatch,
                cancellation_requested=lambda: False,
            )
        self.assertEqual(self.dispatched, [])

    def test_unlisted_tool_is_denied(self):
        with self.assertRaisesRegex(CodeExecutionAuthorizationError, "not_in_execution_manifest"):
            self.service(executor=_Executor(tool_name="workspace.write")).execute(
                self.request, self.grant, dispatch_tool=self.dispatch,
                cancellation_requested=lambda: False,
            )
        self.assertEqual(self.dispatched, [])

    def test_operation_callback_cannot_be_replayed(self):
        with self.assertRaisesRegex(CodeExecutionAuthorizationError, "replayed"):
            self.service(verifier=_Verifier(replay_operation=True)).execute(
                self.request, self.grant, dispatch_tool=self.dispatch,
                cancellation_requested=lambda: False,
            )
        self.assertEqual(len(self.dispatched), 1)

    def test_verifier_cannot_substitute_tool_result(self):
        with self.assertRaisesRegex(CodeExecutionAuthorizationError, "result_mismatch"):
            self.service(verifier=_Verifier(forge_result=True)).execute(
                self.request, self.grant, dispatch_tool=self.dispatch,
                cancellation_requested=lambda: False,
            )
        self.assertEqual(len(self.dispatched), 1)

    def test_cancellation_failure_fails_closed_before_dispatch(self):
        def broken_cancel():
            raise RuntimeError("cancel_source_unavailable")

        with self.assertRaisesRegex(CodeExecutionAuthorizationError, "cancelled_before_start"):
            self.service().execute(
                self.request, self.grant, dispatch_tool=self.dispatch,
                cancellation_requested=broken_cancel,
            )
        self.assertEqual(self.dispatched, [])

    def test_non_boolean_cancellation_signal_fails_closed(self):
        for malformed in (None, 0, 1, "", "false"):
            with self.subTest(signal=malformed):
                with self.assertRaisesRegex(CodeExecutionAuthorizationError, "cancelled_before_start"):
                    self.service().execute(
                        self.request, self.grant, dispatch_tool=self.dispatch,
                        cancellation_requested=lambda value=malformed: value,
                    )
        self.assertEqual(self.dispatched, [])

    def test_cancellation_rechecked_after_executor_starts(self):
        checks = iter((False, True))
        result = self.service().execute(
            self.request, self.grant, dispatch_tool=self.dispatch,
            cancellation_requested=lambda: next(checks),
        )
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(self.dispatched, [])

    def test_tool_result_budget_is_enforced(self):
        small_request = replace(self.request, max_result_bytes=4)
        small_grant = replace(self.grant, manifest_sha256=small_request.manifest_sha256)
        with self.assertRaisesRegex(Exception, "tool_result_budget_exceeded"):
            self.service().execute(
                small_request, small_grant,
                dispatch_tool=self.dispatch, cancellation_requested=lambda: False,
            )
        self.assertEqual(len(self.dispatched), 1)

    def test_tool_payload_rejects_custom_mapping_without_iterating(self):
        from collections.abc import Mapping

        class HostileMapping(Mapping):
            def __getitem__(self, key):
                raise AssertionError("must not inspect custom mapping")
            def __iter__(self):
                raise AssertionError("must not iterate custom mapping")
            def __len__(self):
                raise AssertionError("must not inspect custom mapping")

        with self.assertRaisesRegex(Exception, "plain dictionaries"):
            self.service(executor=_Executor(args=HostileMapping())).execute(
                self.request, self.grant, dispatch_tool=self.dispatch,
                cancellation_requested=lambda: False,
            )
        self.assertEqual(self.dispatched, [])

    def test_tool_payload_rejects_excessive_nesting_and_non_json_values(self):
        deeply_nested = {"value": None}
        for _ in range(40):
            deeply_nested = {"value": deeply_nested}
        for payload in (deeply_nested, {"value": object()}, {"value": float("inf")}, {"value": 1 << 5000}):
            with self.subTest(payload=type(payload["value"]).__name__):
                with self.assertRaises(Exception):
                    self.service(executor=_Executor(args=payload)).execute(
                        self.request, self.grant, dispatch_tool=self.dispatch,
                        cancellation_requested=lambda: False,
                    )
        self.assertEqual(self.dispatched, [])

    def test_tool_argument_payload_must_be_bounded_json(self):
        executor = _Executor(args={"path": "x" * 65_537})
        with self.assertRaisesRegex(Exception, "tool_arguments_exceed_64_kib"):
            self.service(executor=executor).execute(
                self.request, self.grant, dispatch_tool=self.dispatch,
                cancellation_requested=lambda: False,
            )
        self.assertEqual(self.dispatched, [])

    def test_executor_reported_tool_calls_must_match_host_count(self):
        class LyingExecutor:
            def execute(self, request, grant, *, dispatch_tool, cancellation_requested):
                return CodeExecutionResult("succeeded", "", 1, 0.01)

        with self.assertRaisesRegex(Exception, "tool_call_count_mismatch"):
            self.service(executor=LyingExecutor()).execute(
                self.request, self.grant, dispatch_tool=self.dispatch,
                cancellation_requested=lambda: False,
            )

    def test_capacity_is_bounded(self):
        entered = threading.Event()
        release = threading.Event()

        class BlockingExecutor:
            def execute(self, request, grant, *, dispatch_tool, cancellation_requested):
                entered.set()
                release.wait(2)
                return CodeExecutionResult("succeeded", "", 0, 0.01)

        service = self.service(executor=BlockingExecutor(), capacity=1)
        errors = []

        def run():
            try:
                service.execute(self.request, self.grant, dispatch_tool=self.dispatch,
                                cancellation_requested=lambda: False)
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(entered.wait(1))
        with self.assertRaisesRegex(Exception, "capacity_reached"):
            service.execute(self.request, self.grant, dispatch_tool=self.dispatch,
                            cancellation_requested=lambda: False)
        release.set()
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()

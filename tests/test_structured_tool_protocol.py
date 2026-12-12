import json
import tempfile
import unittest
from pathlib import Path

from core.guarded_tool_runtime import GuardedToolRuntime, IdempotentToolHandler
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from core.structured_tool_protocol import (
    StructuredToolCall,
    StructuredToolProtocol,
    StructuredToolResult,
    ToolProtocolError,
    parse_tool_calls,
)


class Policy:
    def __init__(self, allowed=True):
        self.allowed = allowed
        self.requests = []

    def authorize_tool(self, name):
        self.requests.append(name)
        return self.allowed


class StructuredToolProtocolTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.audit = []
        self.policy = Policy()
        runtime = GuardedToolRuntime(
            {"echo": lambda argument: self.calls.append(json.loads(argument)) or argument},
            self.policy,
            audit=lambda action, outcome: self.audit.append((action, outcome)),
        )
        self.protocol = StructuredToolProtocol(runtime)

    def envelope(self, calls):
        return json.dumps({"tool_calls": calls})

    def call(self, call_id="call_1", name="echo", arguments=None):
        return {"id": call_id, "name": name, "arguments": arguments or {"text": "hello"}}

    def test_parse_and_dispatch_registered_call(self):
        results = self.protocol.dispatch(self.envelope([self.call()]))
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].call_id, "call_1")
        self.assertEqual(results[0].name, "echo")
        self.assertEqual(results[0].status, "completed")
        self.assertEqual(json.loads(results[0].output), {"text": "hello"})
        self.assertEqual(self.policy.requests, ["echo"])
        self.assertEqual(self.audit[-1], ("tool:echo", "completed"))

    def test_multiple_calls_preserve_order_and_ids(self):
        results = self.protocol.dispatch(self.envelope([
            self.call("first", arguments={"n": 1}),
            self.call("second", arguments={"n": 2}),
        ]))
        self.assertEqual([item.call_id for item in results], ["first", "second"])
        self.assertEqual(self.calls, [{"n": 1}, {"n": 2}])

    def test_malformed_later_call_prevents_partial_execution(self):
        payload = self.envelope([
            self.call("valid"),
            {"id": "bad", "name": "echo", "arguments": []},
        ])
        with self.assertRaises(ToolProtocolError):
            self.protocol.dispatch(payload)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.policy.requests, [])

    def test_duplicate_ids_and_unknown_fields_are_rejected(self):
        with self.assertRaises(ToolProtocolError):
            parse_tool_calls(self.envelope([self.call("same"), self.call("same")]))
        with self.assertRaises(ToolProtocolError):
            parse_tool_calls(json.dumps({"tool_calls": [], "extra": True}))

    def test_invalid_shapes_and_limits_are_rejected(self):
        invalid = (
            "",
            "not json",
            json.dumps({"tool_calls": "not-a-list"}),
            self.envelope([{"id": "x", "name": "echo"}]),
            self.envelope([self.call(name="../echo")]),
            self.envelope([self.call(arguments=["not", "object"])]),
        )
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ToolProtocolError):
                parse_tool_calls(value)
        with self.assertRaises(ToolProtocolError):
            parse_tool_calls(self.envelope([self.call(str(i)) for i in range(6)]))

    def test_strict_json_rejects_duplicate_keys_and_non_finite_numbers(self):
        invalid = (
            '{"tool_calls":[],"tool_calls":[{"id":"x","name":"echo","arguments":{}}]}',
            '{"tool_calls":[{"id":"x","name":"echo","arguments":{"value":1,"value":2}}]}',
            '{"tool_calls":[{"id":"x","name":"echo","arguments":{"value":NaN}}]}',
            '{"tool_calls":[{"id":"x","name":"echo","arguments":{"value":Infinity}}]}',
        )
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ToolProtocolError):
                parse_tool_calls(value)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.policy.requests, [])

    def test_deeply_nested_tool_json_fails_closed(self):
        nested = "[" * 2_000 + "0" + "]" * 2_000
        response = (
            '{"tool_calls":[{"id":"x","name":"echo","arguments":{"value":'
            + nested + '}}]}'
        )
        with self.assertRaises(ToolProtocolError):
            parse_tool_calls(response)
        self.assertEqual(self.calls, [])

    def test_policy_denial_does_not_execute(self):
        self.policy.allowed = False
        results = self.protocol.dispatch(self.envelope([self.call()]))
        self.assertIn("blocked", results[0].output)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.audit[-1], ("tool:echo", "denied"))

    def test_empty_batch_and_result_format_are_valid(self):
        self.assertEqual(self.protocol.dispatch(self.envelope([])), ())
        encoded = self.protocol.format_results((), expected_calls=(), execution_id=None)
        self.assertEqual(json.loads(encoded), {"tool_results": []})

    def test_result_format_bounds_multibyte_output_and_marks_truncation(self):
        expected_calls = tuple(
            StructuredToolCall(f"call_{index}", "echo", {}) for index in range(5)
        )
        results = tuple(
            StructuredToolResult(
                f"call_{index}", "echo", "🔐" * 4_000, "completed", None,
                StructuredToolProtocol.call_digest(expected_calls[index]),
            ) for index in range(5)
        )
        encoded = StructuredToolProtocol.format_results(
            results, expected_calls=expected_calls, execution_id=None,
        )
        self.assertLessEqual(len(encoded.encode("utf-8")), 24_000)
        payload = json.loads(encoded)
        self.assertEqual(len(payload["tool_results"]), 5)
        for item in payload["tool_results"]:
            self.assertEqual(item["status"], "completed_output_truncated")
            self.assertIn("output truncated by Yuki", item["output"])
            self.assertEqual(item["trust"], "untrusted_tool_output")

    def test_tool_outputs_are_marked_untrusted(self):
        results = self.protocol.dispatch(self.envelope([self.call()]))
        expected = parse_tool_calls(self.envelope([self.call()]))
        evidence = json.loads(self.protocol.format_results(
            results, expected_calls=expected, execution_id=None,
        ))
        self.assertEqual(evidence["tool_results"][0]["trust"], "untrusted_tool_output")

    def test_dispatch_preserves_guarded_failure_status(self):
        runtime = GuardedToolRuntime(
            {"bad": lambda _: (_ for _ in ()).throw(RuntimeError("partial failure"))},
            self.policy,
        )
        result = StructuredToolProtocol(runtime).dispatch(
            self.envelope([self.call(name="bad")])
        )[0]
        self.assertEqual(result.status, "failed")
        self.assertIn("tool failed", result.output.lower())

    def test_execution_id_produces_stable_per_call_idempotency_key(self):
        received = []
        runtime = GuardedToolRuntime(
            {"write": IdempotentToolHandler(
                lambda argument, key: received.append(key) or "stored"
            )},
            self.policy,
        )
        protocol = StructuredToolProtocol(runtime)
        envelope = self.envelope([self.call("call-A", name="write")])
        execution_id = "b" * 64
        first = protocol.dispatch(envelope, execution_id=execution_id)
        second = protocol.dispatch(envelope, execution_id=execution_id)
        self.assertEqual(first[0].status, "completed")
        self.assertEqual(second[0].status, "completed")
        self.assertEqual(received[0], received[1])
        self.assertEqual(len(received[0]), 64)

    def test_execution_ledger_claims_completes_and_prevents_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = SQLiteToolExecutionLedger(str(Path(directory) / "ledger.sqlite3"))
            execution_id = "c" * 64
            envelope = self.envelope([self.call("once", arguments={"value": "persist"})])
            first = self.protocol.dispatch(
                envelope, execution_id=execution_id, execution_ledger=ledger,
            )
            second = self.protocol.dispatch(
                envelope, execution_id=execution_id, execution_ledger=ledger,
            )
            self.assertEqual(first[0].status, "completed")
            self.assertEqual(second[0].status, "completed")
            self.assertEqual(second[0].output, first[0].output)
            self.assertEqual(second[0].execution_state, "completed")
            self.assertEqual(second[0].execution_id, execution_id)
            self.assertEqual(second[0].call_digest, StructuredToolProtocol.call_digest(
                StructuredToolCall("once", "echo", {"value": "persist"})
            ))
            first_context = json.loads(self.protocol.format_results(
                first, expected_calls=parse_tool_calls(envelope), execution_id=execution_id,
            ))
            recovered_context = json.loads(self.protocol.format_results(
                second, expected_calls=parse_tool_calls(envelope), execution_id=execution_id,
            ))
            self.assertEqual(
                first_context["tool_results"][0]["execution_origin"], "dispatched",
            )
            self.assertEqual(
                recovered_context["tool_results"][0]["execution_origin"], "recovered",
            )
            self.assertEqual(
                recovered_context["tool_results"][0]["trust"], "untrusted_tool_output",
            )
            self.assertEqual(len(self.calls), 1)
            record = ledger.get(execution_id, "once")
            self.assertEqual(record["state"], "completed")
            self.assertEqual(record["tool_name"], "echo")

    def test_recovery_record_must_match_prepared_execution_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = SQLiteToolExecutionLedger(str(Path(directory) / "ledger.sqlite3"))
            execution_id = "f" * 64
            envelope = self.envelope([self.call("identity-check", arguments={"value": "same"})])
            ledger.prepare(execution_id, "identity-check", "echo", {"value": "same"})
            ledger.claim(execution_id, "identity-check")
            ledger.mark_started(execution_id, "identity-check")
            ledger.complete(execution_id, "identity-check", "done")

            class MismatchedRecoveryLedger:
                prepare = ledger.prepare
                mark_started = ledger.mark_started
                complete = ledger.complete
                mark_unknown = ledger.mark_unknown

                def claim(self, *_args):
                    return None

                def get(self, current_execution_id, call_id):
                    record = ledger.get(current_execution_id, call_id)
                    return {**record, "tool_name": "forged.tool"}

                def get_result(self, current_execution_id, call_id):
                    return ledger.get_result(current_execution_id, call_id)

            with self.assertRaises(ToolProtocolError):
                self.protocol.dispatch(
                    envelope, execution_id=execution_id,
                    execution_ledger=MismatchedRecoveryLedger(),
                )
            self.assertEqual(self.calls, [])

    def test_execution_ledger_unknown_outcome_is_not_replayed(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = SQLiteToolExecutionLedger(str(Path(directory) / "ledger.sqlite3"))
            execution_id = "d" * 64
            runtime = GuardedToolRuntime(
                {"write": IdempotentToolHandler(
                    lambda argument, key: (_ for _ in ()).throw(RuntimeError("uncertain"))
                )},
                self.policy,
            )
            protocol = StructuredToolProtocol(runtime)
            envelope = self.envelope([self.call("uncertain", name="write")])
            first = protocol.dispatch(
                envelope, execution_id=execution_id, execution_ledger=ledger,
            )
            second = protocol.dispatch(
                envelope, execution_id=execution_id, execution_ledger=ledger,
            )
            self.assertEqual(first[0].status, "failed")
            self.assertEqual(second[0].status, "ledger_conflict")
            self.assertEqual(second[0].execution_state, "unknown")
            self.assertEqual(ledger.get(execution_id, "uncertain")["state"], "unknown")

    def test_execution_ledger_requires_execution_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = SQLiteToolExecutionLedger(str(Path(directory) / "ledger.sqlite3"))
            with self.assertRaises(ToolProtocolError):
                self.protocol.dispatch(self.envelope([self.call()]), execution_ledger=ledger)
            self.assertEqual(self.calls, [])

    def test_invalid_execution_id_is_rejected_before_dispatch(self):
        with self.assertRaises(ToolProtocolError):
            self.protocol.dispatch(self.envelope([self.call()]), execution_id="not-a-key")
        self.assertEqual(self.calls, [])

    def test_runtime_type_is_required(self):
        with self.assertRaises(TypeError):
            StructuredToolProtocol(object())


    def test_corrupt_completed_result_requires_recovery_without_replay(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = SQLiteToolExecutionLedger(str(Path(directory) / "ledger.sqlite3"))
            execution_id = "9" * 64
            envelope = self.envelope([self.call("corrupt", arguments={"value": "original"})])
            self.protocol.dispatch(envelope, execution_id=execution_id, execution_ledger=ledger)
            with ledger._connect() as db:
                db.execute("UPDATE tool_execution_ledger SET result_output='tampered' WHERE execution_id=? AND call_id=?",
                           (execution_id, "corrupt"))
            self.calls.clear()
            recovered = self.protocol.dispatch(envelope, execution_id=execution_id, execution_ledger=ledger)
            self.assertEqual(recovered[0].status, "ledger_conflict")
            self.assertEqual(recovered[0].execution_state, "completed")
            self.assertEqual(self.calls, [])



    def test_batch_stops_after_corrupt_completed_result_without_dispatching_later_calls(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = SQLiteToolExecutionLedger(str(Path(directory) / "ledger.sqlite3"))
            execution_id = "8" * 64
            original = self.envelope([
                self.call("first", arguments={"value": "one"}),
                self.call("second", arguments={"value": "two"}),
            ])
            first_run = self.protocol.dispatch(
                original, execution_id=execution_id, execution_ledger=ledger,
            )
            self.assertEqual([item.status for item in first_run], ["completed", "completed"])
            self.calls.clear()
            with ledger._connect() as db:
                db.execute(
                    "UPDATE tool_execution_ledger SET result_output='tampered' "
                    "WHERE execution_id=? AND call_id=?",
                    (execution_id, "second"),
                )

            retry = self.protocol.dispatch(
                self.envelope([
                    self.call("first", arguments={"value": "one"}),
                    self.call("second", arguments={"value": "two"}),
                    self.call("third", arguments={"value": "three"}),
                ]),
                execution_id=execution_id,
                execution_ledger=ledger,
            )
            self.assertEqual(
                [item.call_id for item in retry], ["first", "second", "third"],
            )
            self.assertEqual(
                [item.status for item in retry],
                ["completed", "ledger_conflict", "not_dispatched"],
            )
            self.assertEqual(retry[0].output, first_run[0].output)
            self.assertEqual(retry[1].execution_state, "completed")
            self.assertEqual(retry[2].execution_state, None)
            retry_context = json.loads(self.protocol.format_results(
                retry,
                expected_calls=parse_tool_calls(self.envelope([
                    self.call("first", arguments={"value": "one"}),
                    self.call("second", arguments={"value": "two"}),
                    self.call("third", arguments={"value": "three"}),
                ])),
                execution_id=execution_id,
            ))
            self.assertEqual(
                retry_context["tool_results"][2]["execution_origin"], "not_dispatched",
            )
            self.assertEqual(self.calls, [])
            StructuredToolProtocol.validate_results(
                retry,
                parse_tool_calls(self.envelope([
                    self.call("first", arguments={"value": "one"}),
                    self.call("second", arguments={"value": "two"}),
                    self.call("third", arguments={"value": "three"}),
                ])),
                execution_id=execution_id,
            )

    def test_batch_stops_after_unknown_outcome(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = SQLiteToolExecutionLedger(str(Path(directory) / "ledger.sqlite3"))
            execution_id = "7" * 64
            ledger.prepare(execution_id, "uncertain", "echo", {"value": "uncertain"})
            ledger.claim(execution_id, "uncertain")
            ledger.mark_started(execution_id, "uncertain")
            ledger.mark_unknown(execution_id, "uncertain")
            self.calls.clear()
            results = self.protocol.dispatch(
                self.envelope([
                    self.call("uncertain", arguments={"value": "uncertain"}),
                    self.call("must-not-run", arguments={"value": "later"}),
                ]),
                execution_id=execution_id,
                execution_ledger=ledger,
            )
            self.assertEqual(
                [item.status for item in results],
                ["ledger_conflict", "not_dispatched"],
            )
            self.assertEqual(results[0].execution_state, "unknown")
            self.assertEqual(self.calls, [])


    def test_truncated_completed_ledger_result_requires_recovery_review(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = SQLiteToolExecutionLedger(str(Path(directory) / "ledger.sqlite3"))
            execution_id = "6" * 64
            envelope = self.envelope([self.call("truncated")])
            ledger.prepare(execution_id, "truncated", "echo", {"text": "hello"})
            ledger.claim(execution_id, "truncated")
            ledger.mark_started(execution_id, "truncated")
            ledger.complete(
                execution_id, "truncated", '{"text":"partial"}',
                result_status="completed_output_truncated",
            )
            self.calls.clear()
            result = self.protocol.dispatch(
                envelope, execution_id=execution_id, execution_ledger=ledger,
            )
            self.assertEqual(result[0].status, "ledger_conflict")
            self.assertEqual(result[0].execution_state, "completed")
            self.assertEqual(self.calls, [])

    def test_completed_result_read_error_requires_recovery_review(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = SQLiteToolExecutionLedger(str(Path(directory) / "ledger.sqlite3"))
            execution_id = "5" * 64
            envelope = self.envelope([self.call("read-error")])
            self.protocol.dispatch(
                envelope, execution_id=execution_id, execution_ledger=ledger,
            )
            self.calls.clear()

            class ReadFailureLedger:
                prepare = ledger.prepare
                claim = ledger.claim
                mark_started = ledger.mark_started
                complete = ledger.complete
                mark_unknown = ledger.mark_unknown
                get = ledger.get
                verify_call_history = ledger.verify_call_history
                def get_result(self, *_args):
                    raise OSError("ledger storage temporarily unavailable")

            result = self.protocol.dispatch(
                envelope, execution_id=execution_id,
                execution_ledger=ReadFailureLedger(),
            )
            self.assertEqual(result[0].status, "ledger_conflict")
            self.assertEqual(result[0].execution_state, "completed")
            self.assertEqual(self.calls, [])

    def test_execution_record_read_error_is_unresolved_not_replayable(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = SQLiteToolExecutionLedger(str(Path(directory) / "ledger.sqlite3"))
            execution_id = "4" * 64
            envelope = self.envelope([self.call("metadata-read-error")])
            self.protocol.dispatch(
                envelope, execution_id=execution_id, execution_ledger=ledger,
            )
            self.calls.clear()

            class MetadataReadFailureLedger:
                prepare = ledger.prepare
                claim = ledger.claim
                mark_started = ledger.mark_started
                complete = ledger.complete
                mark_unknown = ledger.mark_unknown
                def get(self, *_args):
                    raise OSError("ledger metadata unavailable")
                get_result = ledger.get_result

            result = self.protocol.dispatch(
                envelope, execution_id=execution_id,
                execution_ledger=MetadataReadFailureLedger(),
            )
            self.assertEqual(result[0].status, "ledger_conflict")
            self.assertEqual(result[0].execution_state, "unknown")
            self.assertEqual(self.calls, [])

    def test_corrupt_event_history_blocks_completed_result_recovery(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = SQLiteToolExecutionLedger(str(Path(directory) / "ledger.sqlite3"))
            execution_id = "3" * 64
            envelope = self.envelope([self.call("history-corrupt")])
            first = self.protocol.dispatch(
                envelope, execution_id=execution_id, execution_ledger=ledger,
            )
            self.assertEqual(first[0].status, "completed")
            with ledger._connect() as db:
                db.execute(
                    "UPDATE tool_execution_events SET tool_name='forged.tool' "
                    "WHERE execution_id=? AND call_id=? AND event_type='completed'",
                    (execution_id, "history-corrupt"),
                )
            self.calls.clear()
            recovered = self.protocol.dispatch(
                envelope, execution_id=execution_id, execution_ledger=ledger,
            )
            self.assertEqual(recovered[0].status, "ledger_conflict")
            self.assertEqual(recovered[0].execution_state, "completed")
            self.assertEqual(self.calls, [])

if __name__ == "__main__":
    unittest.main()

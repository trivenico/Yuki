import time
import unittest

from automation.bounded_process_runner import (
    BoundedProcessCancelled,
    BoundedProcessError,
    BoundedProcessRunner,
    BoundedProcessTimedOut,
)


def echo_handler(payload):
    return {"echo": payload, "pid": __import__("os").getpid()}


def slow_handler(payload):
    time.sleep(payload["seconds"])
    return {"finished": True}


def failing_handler(payload):
    raise RuntimeError("secret detail must not cross process boundary")


def crashing_handler(payload):
    import os
    os._exit(17)


def non_json_handler(payload):
    return {"not_serializable": object()}



class BoundedProcessRunnerTests(unittest.TestCase):
    ALLOWED_HANDLERS = frozenset({
        "tests.test_bounded_process_runner:echo_handler",
        "tests.test_bounded_process_runner:slow_handler",
        "tests.test_bounded_process_runner:failing_handler",
        "tests.test_bounded_process_runner:crashing_handler",
        "tests.test_bounded_process_runner:non_json_handler",
    })

    def test_spawned_handler_returns_json_value_from_child_process(self):
        runner = BoundedProcessRunner(timeout_seconds=5, allowed_handlers=self.ALLOWED_HANDLERS)
        result = runner.run(
            handler_path="tests.test_bounded_process_runner:echo_handler",
            payload={"message": "hello"},
        )
        self.assertEqual(result.value["echo"], {"message": "hello"})
        self.assertNotEqual(result.value["pid"], __import__("os").getpid())
        self.assertGreaterEqual(result.duration_seconds, 0)

    def test_rejects_handler_outside_trusted_allowlist(self):
        runner = BoundedProcessRunner(
            timeout_seconds=5,
            allowed_handlers={"tests.test_bounded_process_runner:echo_handler"},
        )
        with self.assertRaisesRegex(ValueError, "trusted handler allowlist"):
            runner.run(
                handler_path="tests.test_bounded_process_runner:slow_handler",
                payload={"seconds": 1},
            )

    def test_timeout_terminates_child(self):
        runner = BoundedProcessRunner(timeout_seconds=0.2, allowed_handlers=self.ALLOWED_HANDLERS, termination_grace_seconds=0.1)
        with self.assertRaises(BoundedProcessTimedOut):
            runner.run(
                handler_path="tests.test_bounded_process_runner:slow_handler",
                payload={"seconds": 5},
            )

    def test_parent_cancellation_terminates_child(self):
        runner = BoundedProcessRunner(timeout_seconds=5, allowed_handlers=self.ALLOWED_HANDLERS, termination_grace_seconds=0.1)
        with self.assertRaises(BoundedProcessCancelled):
            runner.run(
                handler_path="tests.test_bounded_process_runner:slow_handler",
                payload={"seconds": 5},
                should_cancel=lambda: True,
            )

    def test_handler_failure_does_not_expose_exception_text(self):
        runner = BoundedProcessRunner(timeout_seconds=5, allowed_handlers=self.ALLOWED_HANDLERS)
        with self.assertRaises(BoundedProcessError) as caught:
            runner.run(
                handler_path="tests.test_bounded_process_runner:failing_handler",
                payload={},
            )
        self.assertNotIn("secret detail", str(caught.exception))

    def test_child_crash_without_result_is_reported(self):
        runner = BoundedProcessRunner(timeout_seconds=5, allowed_handlers=self.ALLOWED_HANDLERS)
        with self.assertRaisesRegex(BoundedProcessError, "without a result"):
            runner.run(
                handler_path="tests.test_bounded_process_runner:crashing_handler",
                payload={},
            )

    def test_non_json_result_is_sanitized_as_handler_failure(self):
        runner = BoundedProcessRunner(timeout_seconds=5, allowed_handlers=self.ALLOWED_HANDLERS)
        with self.assertRaises(BoundedProcessError) as caught:
            runner.run(
                handler_path="tests.test_bounded_process_runner:non_json_handler",
                payload={},
            )
        self.assertNotIn("object", str(caught.exception))

    def test_rejects_oversized_payload_and_non_boolean_cancellation(self):
        runner = BoundedProcessRunner(timeout_seconds=5, allowed_handlers=self.ALLOWED_HANDLERS, max_payload_bytes=8)
        with self.assertRaises(ValueError):
            runner.run(
                handler_path="tests.test_bounded_process_runner:echo_handler",
                payload={"message": "this is too large"},
            )
        runner = BoundedProcessRunner(timeout_seconds=5, allowed_handlers=self.ALLOWED_HANDLERS)
        with self.assertRaises(TypeError):
            runner.run(
                handler_path="tests.test_bounded_process_runner:slow_handler",
                payload={"seconds": 1},
                should_cancel=lambda: 1,
            )


if __name__ == "__main__":
    unittest.main()

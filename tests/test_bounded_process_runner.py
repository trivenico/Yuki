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


class BoundedProcessRunnerTests(unittest.TestCase):
    def test_spawned_handler_returns_json_value_from_child_process(self):
        runner = BoundedProcessRunner(timeout_seconds=5)
        result = runner.run(
            handler_path="tests.test_bounded_process_runner:echo_handler",
            payload={"message": "hello"},
        )
        self.assertEqual(result.value["echo"], {"message": "hello"})
        self.assertNotEqual(result.value["pid"], __import__("os").getpid())
        self.assertGreaterEqual(result.duration_seconds, 0)

    def test_timeout_terminates_child(self):
        runner = BoundedProcessRunner(timeout_seconds=0.2, termination_grace_seconds=0.1)
        with self.assertRaises(BoundedProcessTimedOut):
            runner.run(
                handler_path="tests.test_bounded_process_runner:slow_handler",
                payload={"seconds": 5},
            )

    def test_parent_cancellation_terminates_child(self):
        runner = BoundedProcessRunner(timeout_seconds=5, termination_grace_seconds=0.1)
        with self.assertRaises(BoundedProcessCancelled):
            runner.run(
                handler_path="tests.test_bounded_process_runner:slow_handler",
                payload={"seconds": 5},
                should_cancel=lambda: True,
            )

    def test_handler_failure_does_not_expose_exception_text(self):
        runner = BoundedProcessRunner(timeout_seconds=5)
        with self.assertRaises(BoundedProcessError) as caught:
            runner.run(
                handler_path="tests.test_bounded_process_runner:failing_handler",
                payload={},
            )
        self.assertNotIn("secret detail", str(caught.exception))

    def test_rejects_oversized_payload_and_non_boolean_cancellation(self):
        runner = BoundedProcessRunner(timeout_seconds=5, max_payload_bytes=8)
        with self.assertRaises(ValueError):
            runner.run(
                handler_path="tests.test_bounded_process_runner:echo_handler",
                payload={"message": "this is too large"},
            )
        runner = BoundedProcessRunner(timeout_seconds=5)
        with self.assertRaises(TypeError):
            runner.run(
                handler_path="tests.test_bounded_process_runner:slow_handler",
                payload={"seconds": 1},
                should_cancel=lambda: 1,
            )


if __name__ == "__main__":
    unittest.main()

import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from automation.bounded_process_runner import (
    BoundedProcessCancelled,
    BoundedProcessError,
    BoundedProcessRunner,
    BoundedProcessTimedOut,
)


def echo_handler(payload):
    return {"echo": payload, "pid": __import__("os").getpid()}


def write_marker_handler(payload):
    with open(payload["marker"], "w", encoding="ascii") as stream:
        stream.write("started")
    return {"started": True}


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


def spawn_descendant_and_return_handler(payload):
    child = subprocess.Popen([
        sys.executable, "-c", "import time; time.sleep(60)"
    ])
    return {"child_pid": child.pid}


def spawn_stubborn_descendant_and_wait_handler(payload):
    child = subprocess.Popen([
        sys.executable, "-c",
        "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
    ])
    with open(payload["pid_file"], "w", encoding="ascii") as stream:
        stream.write(str(child.pid))
    time.sleep(60)
    return {"child_pid": child.pid}


def spawn_descendant_and_wait_handler(payload):
    child = subprocess.Popen([
        sys.executable, "-c", "import time; time.sleep(60)"
    ])
    with open(payload["pid_file"], "w", encoding="ascii") as stream:
        stream.write(str(child.pid))
    time.sleep(60)
    return {"child_pid": child.pid}



class BoundedProcessRunnerTests(unittest.TestCase):
    ALLOWED_HANDLERS = frozenset({
        "tests.test_bounded_process_runner:echo_handler",
        "tests.test_bounded_process_runner:write_marker_handler",
        "tests.test_bounded_process_runner:slow_handler",
        "tests.test_bounded_process_runner:failing_handler",
        "tests.test_bounded_process_runner:crashing_handler",
        "tests.test_bounded_process_runner:non_json_handler",
        "tests.test_bounded_process_runner:spawn_descendant_and_wait_handler",
        "tests.test_bounded_process_runner:spawn_stubborn_descendant_and_wait_handler",
        "tests.test_bounded_process_runner:spawn_descendant_and_return_handler",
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

    def test_durable_identity_registration_fails_fast_without_linux_procfs(self):
        runner = BoundedProcessRunner(
            timeout_seconds=2,
            allowed_handlers=self.ALLOWED_HANDLERS,
            termination_grace_seconds=0.1,
        )
        with patch("automation.bounded_process_runner.sys.platform", "darwin"):
            with self.assertRaisesRegex(
                NotImplementedError, "requires Linux procfs"
            ):
                runner.run(
                    handler_path="tests.test_bounded_process_runner:echo_handler",
                    payload={},
                    host_id="worker-host-a",
                    on_process_started=lambda identity: None,
                )

    def test_handler_waits_until_parent_registers_process_identity(self):
        runner = BoundedProcessRunner(
            timeout_seconds=5, allowed_handlers=self.ALLOWED_HANDLERS
        )
        captured = []
        result = runner.run(
            handler_path="tests.test_bounded_process_runner:echo_handler",
            payload={"registered": True},
            host_id="ci-worker-a",
            on_process_started=lambda identity: captured.append(identity),
        )
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0].pid, result.value["pid"])
        self.assertEqual(captured[0].process_group_id, captured[0].pid)
        self.assertEqual(captured[0].session_id, captured[0].pid)

    def test_registration_failure_prevents_handler_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            marker = os.path.join(directory, "handler-started")
            runner = BoundedProcessRunner(
                timeout_seconds=5, allowed_handlers=self.ALLOWED_HANDLERS,
                termination_grace_seconds=0.1,
            )
            def reject_registration(identity):
                raise RuntimeError("registration denied")
            with self.assertRaisesRegex(RuntimeError, "registration denied"):
                runner.run(
                    handler_path="tests.test_bounded_process_runner:write_marker_handler",
                    payload={"marker": marker},
                    host_id="ci-worker-a",
                    on_process_started=reject_registration,
                )
            self.assertFalse(os.path.exists(marker))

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

    def test_timeout_terminates_subprocess_descendants(self):
        with tempfile.TemporaryDirectory() as directory:
            pid_file = os.path.join(directory, "descendant.pid")
            runner = BoundedProcessRunner(
                timeout_seconds=1,
                allowed_handlers=self.ALLOWED_HANDLERS,
                termination_grace_seconds=0.1,
            )
            with self.assertRaises(BoundedProcessTimedOut):
                runner.run(
                    handler_path="tests.test_bounded_process_runner:spawn_descendant_and_wait_handler",
                    payload={"pid_file": pid_file},
                )
            with open(pid_file, encoding="ascii") as stream:
                descendant_pid = int(stream.read())
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                try:
                    with open(f"/proc/{descendant_pid}/stat", encoding="ascii") as stream:
                        state = stream.read().split()[2]
                    if state == "Z":
                        break
                except FileNotFoundError:
                    break
                time.sleep(0.02)
            else:
                self.fail("subprocess descendant survived process-group termination")

    def test_timeout_force_kills_descendant_that_ignores_sigterm(self):
        with tempfile.TemporaryDirectory() as directory:
            pid_file = os.path.join(directory, "stubborn-descendant.pid")
            runner = BoundedProcessRunner(
                timeout_seconds=1,
                allowed_handlers=self.ALLOWED_HANDLERS,
                termination_grace_seconds=0.1,
            )
            with self.assertRaises(BoundedProcessTimedOut):
                runner.run(
                    handler_path="tests.test_bounded_process_runner:spawn_stubborn_descendant_and_wait_handler",
                    payload={"pid_file": pid_file},
                )
            with open(pid_file, encoding="ascii") as stream:
                descendant_pid = int(stream.read())
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                try:
                    with open(f"/proc/{descendant_pid}/stat", encoding="ascii") as stream:
                        state = stream.read().split()[2]
                    if state == "Z":
                        break
                except FileNotFoundError:
                    break
                time.sleep(0.02)
            else:
                self.fail("SIGTERM-resistant subprocess survived SIGKILL escalation")

    def test_successful_return_also_cleans_up_subprocess_descendants(self):
        runner = BoundedProcessRunner(
            timeout_seconds=5,
            allowed_handlers=self.ALLOWED_HANDLERS,
            termination_grace_seconds=0.1,
        )
        result = runner.run(
            handler_path="tests.test_bounded_process_runner:spawn_descendant_and_return_handler",
            payload={},
        )
        descendant_pid = result.value["child_pid"]
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                with open(f"/proc/{descendant_pid}/stat", encoding="ascii") as stream:
                    state = stream.read().split()[2]
                if state == "Z":
                    break
            except FileNotFoundError:
                break
            time.sleep(0.02)
        else:
            self.fail("subprocess descendant survived successful handler cleanup")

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

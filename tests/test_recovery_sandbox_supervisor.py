"""Tests for exact-identity recovery container supervision."""
import json
import unittest

from automation.recovery_sandbox_supervisor import ContainerRuntimeRecoverySupervisor


class FakeRuntime:
    def __init__(self):
        self.running = True
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append(argv[1:])
        command = argv[1]
        if command == "ps":
            return type("Result", (), {"returncode": 0, "stdout": "abcdef123456\n"})()
        if command == "inspect":
            record = {
                "Id": "abcdef123456",
                "Image": "sha256:" + "a" * 64,
                "Config": {"Image": "registry.example/yuki-recovery@sha256:" + "1" * 64, "Labels": {
                    "io.yuki.recovery.worker": "worker-a",
                    "io.yuki.recovery.lease": self.lease_digest,
                    "io.yuki.recovery.run": "run-1",
                }},
                "State": {"Running": self.running},
            }
            return type("Result", (), {"returncode": 0, "stdout": json.dumps([record])})()
        if command == "stop":
            self.running = False
            return type("Result", (), {"returncode": 0, "stdout": ""})()
        raise AssertionError("unexpected runtime command")


class RecoverySandboxSupervisorTests(unittest.TestCase):
    def setUp(self):
        import hashlib
        self.token = "supervisor-test-lease-token-with-at-least-32-bytes"
        self.runtime = FakeRuntime()
        self.runtime.lease_digest = hashlib.sha256(self.token.encode()).hexdigest()
        self.process_checks = []
        self.supervisor = ContainerRuntimeRecoverySupervisor(
            runtime_executable="/usr/bin/podman",
            allowed_runtime_executables=("/usr/bin/podman",),
            worker_host_id="worker-a", expected_image_reference="registry.example/yuki-recovery@sha256:" + "1" * 64, signing_key_id="key-1",
            signing_key=b"supervisor-key-material-at-least-32-bytes",
            command_runner=self.runtime,
            process_checker=lambda worker, lease, run: self.process_checks.append((worker, lease, run)) or True,
        )

    def test_stops_only_exactly_labeled_container_then_rechecks(self):
        receipt = self.supervisor.terminate_and_attest(
            lease_token=self.token, run_id="run-1", evidence_ref="host/logs/run-1",
        )
        verified = self.supervisor.verify_receipt(receipt, lease_token=self.token, run_id="run-1")
        self.assertEqual(verified.worker_host_id, "worker-a")
        self.assertFalse(self.runtime.running)
        self.assertEqual(self.process_checks[0][0], "worker-a")
        stop_calls = [call for call in self.runtime.calls if call[0] == "stop"]
        self.assertEqual(len(stop_calls), 1)
        self.assertEqual(stop_calls[0][-1], "abcdef123456")

    def test_does_not_stop_container_with_mismatched_labels(self):
        original = self.runtime
        class MismatchRuntime(FakeRuntime):
            def __call__(self, argv, **kwargs):
                result = original(argv, **kwargs)
                if argv[1] == "inspect":
                    data = json.loads(result.stdout)
                    data[0]["Config"]["Labels"]["io.yuki.recovery.run"] = "other-run"
                    return type("Result", (), {"returncode": 0, "stdout": json.dumps(data)})()
                return result
        mismatch = MismatchRuntime()
        mismatch.lease_digest = self.runtime.lease_digest
        self.supervisor._runner = mismatch
        with self.assertRaisesRegex(RuntimeError, "recovery_supervisor_container_identity_mismatch"):
            self.supervisor.terminate_and_attest(
                lease_token=self.token, run_id="run-1", evidence_ref="host/logs/run-1",
            )
        self.assertFalse(any(call[0] == "stop" for call in mismatch.calls))

    def test_rejects_duplicate_json_keys_in_runtime_inspect(self):
        class DuplicateInspectRuntime(FakeRuntime):
            def __call__(self, argv, **kwargs):
                if argv[1] == "ps":
                    return type("Result", (), {"returncode": 0, "stdout": "abcdef123456\\n"})()
                if argv[1] == "inspect":
                    return type("Result", (), {
                        "returncode": 0,
                        "stdout": '[{"Id":"abcdef123456","Id":"ffffffffffff"}]',
                    })()
                raise AssertionError("unexpected runtime command")
        duplicate = DuplicateInspectRuntime()
        duplicate.lease_digest = self.runtime.lease_digest
        self.supervisor._runner = duplicate
        with self.assertRaisesRegex(RuntimeError, "recovery_supervisor_inspect_invalid_json"):
            self.supervisor.terminate_and_attest(
                lease_token=self.token, run_id="run-1", evidence_ref="host/logs/run-1",
            )

    def test_rejects_oversized_runtime_inspect_output(self):
        class OversizedInspectRuntime(FakeRuntime):
            def __call__(self, argv, **kwargs):
                if argv[1] == "ps":
                    return type("Result", (), {"returncode": 0, "stdout": "abcdef123456\\n"})()
                if argv[1] == "inspect":
                    return type("Result", (), {"returncode": 0, "stdout": " " * 262_145})()
                raise AssertionError("unexpected runtime command")
        oversized = OversizedInspectRuntime()
        oversized.lease_digest = self.runtime.lease_digest
        self.supervisor._runner = oversized
        with self.assertRaisesRegex(RuntimeError, "recovery_supervisor_runtime_output_exceeded_limit"):
            self.supervisor.terminate_and_attest(
                lease_token=self.token, run_id="run-1", evidence_ref="host/logs/run-1",
            )

    def test_requires_host_process_checker_and_positive_process_absence(self):
        with self.assertRaisesRegex(TypeError, "recovery_supervisor_process_checker_required"):
            ContainerRuntimeRecoverySupervisor(
                runtime_executable="/usr/bin/podman",
                allowed_runtime_executables=("/usr/bin/podman",),
                worker_host_id="worker-a", expected_image_reference="registry.example/yuki-recovery@sha256:" + "1" * 64, signing_key_id="key-1",
                signing_key=b"supervisor-key-material-at-least-32-bytes",
            )
        self.runtime.running = False
        self.supervisor._process_checker = lambda *_: False
        with self.assertRaisesRegex(RuntimeError, "recovery_supervisor_matching_process_remains"):
            self.supervisor.terminate_and_attest(
                lease_token=self.token, run_id="run-1", evidence_ref="host/logs/run-1",
            )


if __name__ == "__main__":
    unittest.main()

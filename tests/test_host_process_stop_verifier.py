import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from automation.bounded_process_execution_ledger import BoundedProcessExecutionLedger
from automation.host_process_stop_verifier import (
    HostProcessStopVerifier,
    build_host_verified_process_ledger,
    build_host_verified_process_execution_service,
)
from automation.process_identity import capture_process_identity


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux procfs is required")
class HostProcessStopVerifierTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = BoundedProcessExecutionLedger(
            str(Path(self.tmp.name) / "processes.sqlite3"),
            authorize=lambda actor, action, resource: (
                actor == "tenant-a" and action in {
                    "agent:process:execute", "agent:process:reconcile"
                }
            ),
            confirm_process_stopped=lambda owner, execution: False,
        )
        self.ledger.reserve(
            owner_id="tenant-a", execution_id="exec-1",
            handler_id="handler-v1", input_bytes=b"{}",
        )

    def _register(self, child):
        identity = capture_process_identity(host_id="worker-host-a", pid=child.pid)
        self.ledger.register_process_identity(
            owner_id="tenant-a", execution_id="exec-1", identity=identity
        )
        return identity

    def test_verifier_requires_exact_persisted_host_identity(self):
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True,
        )
        try:
            self._register(child)
            verifier = HostProcessStopVerifier(
                ledger=self.ledger, host_id="worker-host-a"
            )
            self.assertFalse(verifier("tenant-a", "exec-1"))
            wrong_host = HostProcessStopVerifier(
                ledger=self.ledger, host_id="other-host"
            )
            self.assertFalse(wrong_host("tenant-a", "exec-1"))
        finally:
            child.kill()
            child.wait()
        self.assertTrue(verifier("tenant-a", "exec-1"))

    def test_missing_identity_and_cross_owner_lookup_fail_closed(self):
        verifier = HostProcessStopVerifier(
            ledger=self.ledger, host_id="worker-host-a"
        )
        self.assertFalse(verifier("tenant-a", "exec-1"))
        self.assertFalse(verifier("tenant-b", "exec-1"))


    def test_composed_ledger_reconciles_only_after_host_verifies_group_absent(self):
        composed = build_host_verified_process_ledger(
            str(Path(self.tmp.name) / "composed.sqlite3"),
            authorize=lambda actor, action, resource: (
                actor == "tenant-a" and action in {
                    "agent:process:execute", "agent:process:reconcile",
                    "agent:process:observe",
                }
            ),
            host_id="worker-host-a",
        )
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True,
        )
        identity = capture_process_identity(host_id="worker-host-a", pid=child.pid)
        composed.reserve(
            owner_id="tenant-a", execution_id="exec-composed",
            handler_id="handler-v1", input_bytes=b"{}",
        )
        composed.register_process_identity(
            owner_id="tenant-a", execution_id="exec-composed", identity=identity
        )
        composed.mark_running(owner_id="tenant-a", execution_id="exec-composed")
        cutoff = "2999-01-01T00:00:00+00:00"
        self.assertEqual(
            composed.reconcile_abandoned(actor_id="tenant-a", older_than=cutoff), 0
        )
        child.kill()
        child.wait()
        self.assertEqual(
            composed.reconcile_abandoned(actor_id="tenant-a", older_than=cutoff), 1
        )
        self.assertEqual(
            composed.list_for_owner(actor_id="tenant-a")[0]["status"], "interrupted"
        )


    def test_reserved_attempt_with_registered_identity_requires_host_proof(self):
        composed = build_host_verified_process_ledger(
            str(Path(self.tmp.name) / "reserved.sqlite3"),
            authorize=lambda actor, action, resource: (
                actor == "tenant-a" and action in {
                    "agent:process:execute", "agent:process:reconcile",
                    "agent:process:observe",
                }
            ),
            host_id="worker-host-a",
        )
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            start_new_session=True,
        )
        identity = capture_process_identity(host_id="worker-host-a", pid=child.pid)
        composed.reserve(
            owner_id="tenant-a", execution_id="exec-reserved",
            handler_id="handler-v1", input_bytes=b"{}",
        )
        composed.register_process_identity(
            owner_id="tenant-a", execution_id="exec-reserved", identity=identity
        )
        cutoff = "2999-01-01T00:00:00+00:00"
        self.assertEqual(
            composed.reconcile_abandoned(actor_id="tenant-a", older_than=cutoff), 0
        )
        child.kill()
        child.wait()
        self.assertEqual(
            composed.reconcile_abandoned(actor_id="tenant-a", older_than=cutoff), 1
        )
        self.assertEqual(
            composed.list_for_owner(actor_id="tenant-a")[0]["status"], "interrupted"
        )



    def test_composed_execution_service_registers_host_identity_before_success(self):
        from automation.bounded_process_runner import BoundedProcessRunner

        handler = "tests.test_bounded_process_runner:echo_handler"
        runner = BoundedProcessRunner(
            timeout_seconds=5, allowed_handlers={handler},
            termination_grace_seconds=0.1,
        )
        service = build_host_verified_process_execution_service(
            str(Path(self.tmp.name) / "composed-service.sqlite3"),
            authorize=lambda actor, action, resource: (
                actor == "tenant-a" and action in {
                    "agent:process:execute", "agent:process:reconcile",
                    "agent:process:observe",
                }
            ),
            runner=runner,
            host_id="worker-host-a",
            handler_registry={"echo-v1": handler},
        )
        result = service.execute(
            owner_id="tenant-a", execution_id="exec-service",
            handler_id="echo-v1", payload={"integration": True},
        )
        self.assertEqual(result.value["echo"], {"integration": True})
        row = service.ledger.list_for_owner(actor_id="tenant-a")[0]
        self.assertEqual(row["status"], "succeeded")
        with service.ledger._connect() as db:
            host = db.execute(
                "SELECT host_id FROM bounded_process_executions WHERE execution_id=?",
                ("exec-service",),
            ).fetchone()[0]
        self.assertEqual(host, "worker-host-a")

    def test_execution_service_composition_requires_trusted_runner(self):
        with self.assertRaises(TypeError):
            build_host_verified_process_execution_service(
                str(Path(self.tmp.name) / "service.sqlite3"),
                authorize=lambda actor, action, resource: True,
                runner=object(),
                host_id="worker-host-a",
                handler_registry={"recovery-v1": "trusted.handlers:run"},
            )

    def test_invalid_host_configuration_rejected(self):
        with self.assertRaises(ValueError):
            HostProcessStopVerifier(ledger=self.ledger, host_id=" worker-host-a")


if __name__ == "__main__":
    unittest.main()

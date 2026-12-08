"""Tests for the bounded POSIX recovery sandbox adapter."""
import os
import sys
import tempfile
import unittest

from automation.recovery_rehearsal_subprocess import (
    SandboxedRecoveryCommand,
    SandboxedRecoveryBackupVerifier,
    SandboxedIsolatedRecoveryRehearsalRunner,
    SandboxIsolationProfile,
    ContainerRuntimeSandbox,
    RecoverySandboxWorkerConfig,
)


@unittest.skipUnless(os.name == "posix", "POSIX sandbox process controls required")
class SandboxedRecoveryAdapterTests(unittest.TestCase):
    def profile(self, **overrides):
        values = {
            "profile_id": "test-isolation-v1",
            "image_digest": "sha256:" + "1" * 64,
            "network_disabled": True,
            "read_only_root": True,
            "production_credentials_absent": True,
            "provider_credentials_absent": True,
            "cpu_limit": 2,
            "memory_limit_bytes": 512 * 1024 * 1024,
            "pids_limit": 64,
            "scratch_limit_bytes": 16 * 1024 * 1024,
        }
        values.update(overrides)
        return SandboxIsolationProfile(**values)

    def command(self, code, **kwargs):
        return SandboxedRecoveryCommand(
            argv=[sys.executable, "-c", code],
            executable_paths=[sys.executable],
            isolation_profile=self.profile(),
            **kwargs,
        )


    def test_container_runtime_builds_enforced_restrictions_and_read_only_backup_mount(self):
        with tempfile.TemporaryDirectory() as backup_dir:
            launcher = ContainerRuntimeSandbox(
                runtime_executable=sys.executable,
                allowed_runtime_executables=[sys.executable],
                image_reference="registry.example/yuki-recovery@" + self.profile().image_digest,
                profile=self.profile(),
                container_argv=["/opt/yuki/rehearse"],
                backup_directory=backup_dir,
            )
            argv = launcher.build_argv()
        joined = " ".join(argv)
        for required in (
            "--network=none", "--read-only", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--pids-limit=64",
            "--memory=536870912", "--cpus=2", "--user=65532:65532",
            "--ipc=private", "--uts=private",
            "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=16777216",
            "dst=/backup,readonly",
        ):
            self.assertIn(required, joined)
        self.assertEqual(argv[-1], "/opt/yuki/rehearse")
        self.assertNotIn("--privileged", argv)

    def test_container_runtime_binds_exact_execution_labels_and_keeps_exit_state_inspectable(self):
        launcher = ContainerRuntimeSandbox(
            runtime_executable=sys.executable,
            allowed_runtime_executables=[sys.executable],
            image_reference="registry.example/yuki-recovery@" + self.profile().image_digest,
            profile=self.profile(),
            container_argv=["/opt/yuki/rehearse"],
        )
        argv = launcher.build_argv(
            worker_host_id="worker-a",
            lease_token="lease-token-material-long-enough-for-test-123456",
            run_id="run-123",
        )
        joined = " ".join(argv)
        self.assertIn("--label=io.yuki.recovery.worker=worker-a", joined)
        self.assertIn("--label=io.yuki.recovery.lease=", joined)
        self.assertIn("--label=io.yuki.recovery.run=run-123", joined)
        self.assertNotIn("--rm", argv)

    def test_created_command_can_be_bound_to_durable_lease_identity(self):
        launcher = ContainerRuntimeSandbox(
            runtime_executable=sys.executable,
            allowed_runtime_executables=[sys.executable],
            image_reference="registry.example/yuki-recovery@" + self.profile().image_digest,
            profile=self.profile(),
            container_argv=["/opt/yuki/rehearse"],
        )
        command = launcher.create_command()
        token = "lease-token-material-long-enough-for-test-123456"
        command.bind_execution_identity(worker_host_id="worker-a", lease_token=token, run_id="run-456")
        joined = " ".join(command.argv)
        import hashlib
        self.assertIn("--label=io.yuki.recovery.worker=worker-a", joined)
        self.assertIn("--label=io.yuki.recovery.lease=" + hashlib.sha256(token.encode()).hexdigest(), joined)
        self.assertIn("--label=io.yuki.recovery.run=run-456", joined)
        command.bind_execution_identity(worker_host_id="worker-a", lease_token=token, run_id="run-789")
        self.assertEqual(sum(item.startswith("--label=io.yuki.recovery.run=") for item in command.argv), 1)
        self.assertIn("--label=io.yuki.recovery.run=run-789", command.argv)

    def test_container_runtime_rejects_partial_execution_identity(self):
        launcher = ContainerRuntimeSandbox(
            runtime_executable=sys.executable,
            allowed_runtime_executables=[sys.executable],
            image_reference="registry.example/yuki-recovery@" + self.profile().image_digest,
            profile=self.profile(),
            container_argv=["/opt/yuki/rehearse"],
        )
        with self.assertRaisesRegex(ValueError, "sandbox_execution_identity_incomplete"):
            launcher.build_argv(worker_host_id="worker-a", run_id="run-123")

    def test_container_runtime_rejects_digest_mismatch_and_untrusted_runtime(self):
        with self.assertRaisesRegex(ValueError, "sandbox_image_reference_digest_mismatch"):
            ContainerRuntimeSandbox(
                runtime_executable=sys.executable,
                allowed_runtime_executables=[sys.executable],
                image_reference="registry.example/yuki-recovery:latest",
                profile=self.profile(),
                container_argv=["/opt/yuki/rehearse"],
            )
        with self.assertRaisesRegex(ValueError, "sandbox_runtime_executable_not_allowlisted"):
            ContainerRuntimeSandbox(
                runtime_executable="/bin/echo",
                allowed_runtime_executables=[],
                image_reference="registry.example/yuki-recovery@" + self.profile().image_digest,
                profile=self.profile(),
                container_argv=["/opt/yuki/rehearse"],
            )

    def test_worker_config_requires_dedicated_host_and_builds_fixed_launcher(self):
        with tempfile.TemporaryDirectory() as backup_dir:
            config = RecoverySandboxWorkerConfig(
                worker_host_id="recovery-worker-a",
                dedicated_worker_host=True,
                runtime_executable=sys.executable,
                allowed_runtime_executables=(sys.executable,),
                image_reference="registry.example/yuki-recovery@" + self.profile().image_digest,
                profile=self.profile(),
                container_argv=("/opt/yuki/rehearse",),
                backup_directory=backup_dir,
            )
            self.assertEqual(config.build_launcher().build_argv()[-1], "/opt/yuki/rehearse")
            with self.assertRaisesRegex(ValueError, "recovery_dedicated_worker_host_required"):
                RecoverySandboxWorkerConfig(
                    worker_host_id="shared-app-host", dedicated_worker_host=False,
                    runtime_executable=sys.executable,
                    allowed_runtime_executables=(sys.executable,),
                    image_reference="registry.example/yuki-recovery@" + self.profile().image_digest,
                    profile=self.profile(), container_argv=("/opt/yuki/rehearse",),
                )

    def test_command_uses_minimal_environment_and_validates_json(self):
        code = "import json,os; print(json.dumps({'profile':os.environ.get('YUKI_ISOLATION_PROFILE'),'secret':os.environ.get('PRODUCTION_TOKEN')}))"
        result = self.command(code).execute({"operation": "probe"})
        self.assertEqual(result, {"profile": "test-isolation-v1", "secret": None})

    def test_timeout_kills_process_group(self):
        command = self.command("import time; time.sleep(10)", timeout_seconds=1)
        with self.assertRaisesRegex(TimeoutError, "recovery_sandbox_timeout"):
            command.execute({"operation": "sleep"})

    def test_rejects_non_allowlisted_executable(self):
        with self.assertRaisesRegex(ValueError, "sandbox_executable_not_allowlisted"):
            SandboxedRecoveryCommand(
                argv=["/bin/echo"], executable_paths=[],
                isolation_profile=self.profile(),
            )

    def test_profile_requires_digest_pinned_image_and_isolation_controls(self):
        with self.assertRaisesRegex(ValueError, "sandbox_image_must_be_digest_pinned"):
            self.profile(image_digest="latest")
        with self.assertRaisesRegex(ValueError, "sandbox_profile_network_disabled_required"):
            self.profile(network_disabled=False)

    def test_rejects_oversized_output(self):
        command = self.command("print('x' * 4096)", output_bytes=1024)
        with self.assertRaises((ValueError, RuntimeError)):
            command.execute({"operation": "oversized"})

    def test_backup_verifier_enforces_response_contract(self):
        response = {
            "verified": True, "evidence_ref": "backup/test",
            "backup_digest": "a" * 64, "verified_at": "2026-12-07T10:00:00+00:00",
            "independent_source_check": True, "isolation_profile_id": "test-isolation-v1",
        }
        code = "import json; print(json.dumps(" + repr(response) + "))"
        verifier = SandboxedRecoveryBackupVerifier(self.command(code))
        result = verifier.verify_backup(review={
            "review_id": "review-1", "candidate_sequence": 3,
            "candidate_head_hash": "b" * 64, "assessment_sha256": "c" * 64,
        })
        self.assertTrue(result.independent_source_check)
        self.assertEqual(result.backup_digest, "a" * 64)

    def test_rehearsal_runner_rejects_wrong_isolation_profile(self):
        response = {
            "passed": True, "environment_ref": "isolated/test",
            "validation_sha256": "d" * 64,
            "started_at": "2026-12-07T10:00:00+00:00",
            "completed_at": "2026-12-07T10:01:00+00:00",
            "isolation_attested": True, "production_mutation_performed": False,
            "provider_delivery_attempted": False, "isolation_profile_id": "other-profile",
        }
        code = "import json; print(json.dumps(" + repr(response) + "))"
        runner = SandboxedIsolatedRecoveryRehearsalRunner(self.command(code))
        backup = type("Backup", (), {"evidence_ref": "backup/test", "backup_digest": "a" * 64})()
        with self.assertRaisesRegex(ValueError, "rehearsal_sandbox_response_shape_invalid"):
            runner.run_rehearsal(review={
                "review_id": "review-1", "candidate_sequence": 3,
                "candidate_head_hash": "b" * 64, "assessment_sha256": "c" * 64,
            }, backup=backup)


    def test_worker_host_fails_closed_until_runtime_and_digest_are_verified(self):
        import json
        from unittest.mock import patch
        from automation.recovery_rehearsal_subprocess import RecoverySandboxWorkerHost

        with tempfile.TemporaryDirectory() as backup_dir:
            profile = self.profile()
            image = "registry.example/yuki-recovery@" + profile.image_digest
            config = RecoverySandboxWorkerConfig(
                worker_host_id="recovery-worker-a", dedicated_worker_host=True,
                runtime_executable=sys.executable, allowed_runtime_executables=(sys.executable,),
                image_reference=image, profile=profile,
                container_argv=("/opt/yuki/rehearse",), backup_directory=backup_dir,
            )
            host = RecoverySandboxWorkerHost(config)
            with self.assertRaisesRegex(RuntimeError, "recovery_sandbox_worker_not_ready"):
                host.create_command()

            def completed(stdout):
                return type("Completed", (), {"stdout": stdout})()

            with patch("automation.recovery_rehearsal_subprocess.subprocess.run", side_effect=[
                completed(json.dumps({"Version": "test-runtime"})),
                completed(json.dumps([image])),
            ]) as run:
                health = host.start()
            self.assertEqual(health["status"], "ready")
            self.assertEqual(health["runtime_version"], "test-runtime")
            self.assertEqual(run.call_count, 2)
            self.assertEqual(host.create_command().argv[-1], "/opt/yuki/rehearse")
            host.stop()
            self.assertEqual(host.health["status"], "not_ready")
            with self.assertRaisesRegex(RuntimeError, "recovery_sandbox_worker_not_ready"):
                host.create_command()

    def test_worker_host_refuses_start_and_stop_while_execution_is_active(self):
        import json
        import tempfile
        from datetime import datetime, timezone
        from unittest.mock import patch
        from automation.recovery_execution_lease import RecoveryExecutionLeaseStore
        from automation.recovery_rehearsal_subprocess import RecoverySandboxWorkerHost

        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as backup_dir:
            store = RecoveryExecutionLeaseStore(directory + "/lease.sqlite3")
            lease = store.acquire(worker_host_id="recovery-worker-a")
            profile = self.profile()
            image = "registry.example/yuki-recovery@" + profile.image_digest
            config = RecoverySandboxWorkerConfig(
                worker_host_id="recovery-worker-a", dedicated_worker_host=True,
                runtime_executable=sys.executable, allowed_runtime_executables=(sys.executable,),
                image_reference=image, profile=profile,
                container_argv=("/opt/yuki/rehearse",), backup_directory=backup_dir,
            )
            host = RecoverySandboxWorkerHost(config, execution_lease_store=store)
            health = host.start()
            self.assertEqual(health["status"], "not_ready")
            self.assertEqual(health["last_error_code"], "recovery_execution_lease_active")
            with self.assertRaisesRegex(RuntimeError, "recovery_execution_lease_active"):
                host.stop()
            store.release(lease_token=lease["lease_token"])
            def completed(stdout):
                return type("Completed", (), {"stdout": stdout})()
            with patch("automation.recovery_rehearsal_subprocess.subprocess.run", side_effect=[
                completed(json.dumps({"Version": "test-runtime"})),
                completed(json.dumps([image])),
            ]):
                self.assertEqual(host.start()["status"], "ready")
            host.stop()
            self.assertEqual(host.health["status"], "not_ready")

    def test_worker_host_reconciles_only_current_quarantined_lease_binding(self):
        import tempfile
        from automation.recovery_execution_lease import RecoveryExecutionLeaseStore
        from automation.recovery_rehearsal_subprocess import RecoverySandboxWorkerHost

        class Supervisor:
            worker_host_id = "recovery-worker-a"
            def __init__(self):
                self.terminated = None
            def terminate_and_attest(self, **kwargs):
                self.terminated = kwargs
                return {"signed": "receipt"}
            def verify_receipt(self, receipt, **kwargs):
                return {"verified": receipt, **kwargs}

        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as backup_dir:
            store = RecoveryExecutionLeaseStore(directory + "/lease.sqlite3")
            lease = store.acquire(worker_host_id="recovery-worker-a", run_id="run-reconcile")
            store.quarantine(lease_token=lease["lease_token"])
            profile = self.profile()
            image = "registry.example/yuki-recovery@" + profile.image_digest
            config = RecoverySandboxWorkerConfig(
                worker_host_id="recovery-worker-a", dedicated_worker_host=True,
                runtime_executable=sys.executable, allowed_runtime_executables=(sys.executable,),
                image_reference=image, profile=profile,
                container_argv=("/opt/yuki/rehearse",), backup_directory=backup_dir,
            )
            supervisor = Supervisor()
            host = RecoverySandboxWorkerHost(
                config, execution_lease_store=store, termination_supervisor=supervisor,
            )
            result = host.reconcile_quarantined_execution(evidence_ref="host/evidence/run-reconcile")
            self.assertEqual(supervisor.terminated["lease_token"], lease["lease_token"])
            self.assertEqual(supervisor.terminated["run_id"], "run-reconcile")
            self.assertEqual(result["verified"], {"signed": "receipt"})
            self.assertEqual(store.health()["state"], "quarantined")

    def test_worker_host_quarantines_expired_lease_before_runtime_probe(self):
        import json
        import tempfile
        from datetime import datetime, timedelta, timezone
        from unittest.mock import patch
        from automation.recovery_execution_lease import RecoveryExecutionLeaseStore
        from automation.recovery_rehearsal_subprocess import RecoverySandboxWorkerHost

        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as backup_dir:
            store = RecoveryExecutionLeaseStore(directory + "/lease.sqlite3")
            now = datetime.now(timezone.utc)
            store.acquire(worker_host_id="recovery-worker-a", lease_seconds=60, now=now-timedelta(seconds=120))
            profile = self.profile()
            image = "registry.example/yuki-recovery@" + profile.image_digest
            config = RecoverySandboxWorkerConfig(
                worker_host_id="recovery-worker-a", dedicated_worker_host=True,
                runtime_executable=sys.executable, allowed_runtime_executables=(sys.executable,),
                image_reference=image, profile=profile,
                container_argv=("/opt/yuki/rehearse",), backup_directory=backup_dir,
            )
            host = RecoverySandboxWorkerHost(config, execution_lease_store=store)
            with patch("automation.recovery_rehearsal_subprocess.subprocess.run") as run:
                health = host.start()
            self.assertEqual(health["status"], "not_ready")
            self.assertEqual(health["last_error_code"], "recovery_execution_lease_quarantined")
            run.assert_not_called()
            self.assertEqual(store.health()["state"], "quarantined")

    def test_worker_host_rejects_runtime_or_image_probe_failures(self):
        from unittest.mock import patch
        from automation.recovery_rehearsal_subprocess import RecoverySandboxWorkerHost

        with tempfile.TemporaryDirectory() as backup_dir:
            profile = self.profile()
            config = RecoverySandboxWorkerConfig(
                worker_host_id="recovery-worker-a", dedicated_worker_host=True,
                runtime_executable=sys.executable, allowed_runtime_executables=(sys.executable,),
                image_reference="registry.example/yuki-recovery@" + profile.image_digest,
                profile=profile, container_argv=("/opt/yuki/rehearse",),
                backup_directory=backup_dir,
            )
            host = RecoverySandboxWorkerHost(config)
            with patch("automation.recovery_rehearsal_subprocess.subprocess.run", side_effect=FileNotFoundError()):
                health = host.start()
            self.assertEqual(health["status"], "not_ready")
            self.assertEqual(health["last_error_code"], "runtime_unavailable")
            with self.assertRaisesRegex(RuntimeError, "recovery_sandbox_worker_not_ready"):
                host.create_command()


if __name__ == "__main__":
    unittest.main()

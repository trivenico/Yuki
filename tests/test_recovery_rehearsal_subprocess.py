"""Tests for the bounded POSIX recovery sandbox adapter."""
import os
import sys
import unittest

from automation.recovery_rehearsal_subprocess import (
    SandboxedRecoveryCommand,
    SandboxedRecoveryBackupVerifier,
    SandboxedIsolatedRecoveryRehearsalRunner,
    SandboxIsolationProfile,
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


if __name__ == "__main__":
    unittest.main()

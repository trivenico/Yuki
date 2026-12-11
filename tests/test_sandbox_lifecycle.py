import unittest

from core.sandbox_executor import SandboxExecutionProfile
from core.sandbox_lifecycle import (
    SandboxLifecycleIdentity,
    SandboxLifecycleRecord,
    SandboxSupervisorIdentity,
    create_sandbox_lifecycle,
    transition_sandbox_lifecycle,
)
from core.sandbox_policy import SandboxPolicy

IMAGE_DIGEST = "a" * 64
DIGEST = "b" * 64
CONTAINER_ID = "c" * 64


def identity():
    return SandboxLifecycleIdentity(
        attempt_id="attempt-1",
        owner_id="owner-1",
        spec_id="spec-1",
        manifest_digest=DIGEST,
        image_digest=IMAGE_DIGEST,
        workspace_digest="d" * 64,
        supervisor=SandboxSupervisorIdentity(
            supervisor_id="host-supervisor",
            supervisor_version="1.0",
            host_boot_id="12345678-1234-1234-1234-123456789abc",
            signing_key_id="sandbox-key-1",
        ),
    )


def profile():
    return SandboxExecutionProfile(
        spec_id="spec-1",
        image="registry.example/yuki@sha256:" + IMAGE_DIGEST,
        policy=SandboxPolicy(),
        command=("python", "--version"),
        workspace_resolver=lambda _context: "/workspace",
    )


class SandboxLifecycleContractTests(unittest.TestCase):
    def test_creates_non_executable_requested_record(self):
        record = create_sandbox_lifecycle(identity(), profile(), owner_id="owner-1")
        self.assertEqual(record.state, "requested")
        self.assertIsNone(record.container_id)
        self.assertIsNone(record.process_pid)

    def test_binds_container_and_process_identity_once(self):
        record = create_sandbox_lifecycle(identity(), profile(), owner_id="owner-1")
        record = transition_sandbox_lifecycle(record, "preparing")
        record = transition_sandbox_lifecycle(
            record, "started", container_id=CONTAINER_ID,
            process_pid=1234, process_start_time_ticks=98765,
        )
        record = transition_sandbox_lifecycle(record, "running")
        with self.assertRaisesRegex(ValueError, "container_identity_substitution"):
            transition_sandbox_lifecycle(
                record, "cancelling", container_id="e" * 64,
            )
        with self.assertRaisesRegex(ValueError, "process_identity_substitution"):
            transition_sandbox_lifecycle(
                record, "cancelling", process_pid=4321,
            )

    def test_cannot_claim_running_without_host_process_identity(self):
        record = create_sandbox_lifecycle(identity(), profile(), owner_id="owner-1")
        record = transition_sandbox_lifecycle(record, "preparing")
        with self.assertRaisesRegex(ValueError, "active_lifecycle_requires_bound_runtime_identity"):
            transition_sandbox_lifecycle(record, "started", container_id=CONTAINER_ID)

    def test_rejects_illegal_state_regression(self):
        record = create_sandbox_lifecycle(identity(), profile(), owner_id="owner-1")
        record = transition_sandbox_lifecycle(record, "preparing")
        with self.assertRaisesRegex(ValueError, "lifecycle_transition_not_allowed"):
            transition_sandbox_lifecycle(record, "requested")

    def test_cleanup_unknown_is_terminal_and_requires_reason(self):
        record = create_sandbox_lifecycle(identity(), profile(), owner_id="owner-1")
        with self.assertRaisesRegex(ValueError, "terminal_failure_requires_reason"):
            transition_sandbox_lifecycle(record, "failed")
        record = transition_sandbox_lifecycle(record, "failed", failure_code="launch_failed")
        record = transition_sandbox_lifecycle(record, "cleanup_unknown", failure_code="cleanup_unknown")
        with self.assertRaisesRegex(ValueError, "lifecycle_transition_not_allowed"):
            transition_sandbox_lifecycle(record, "cleanup_verified")

    def test_owner_spec_and_image_are_bound_to_profile(self):
        with self.assertRaisesRegex(ValueError, "lifecycle_request_binding_mismatch"):
            create_sandbox_lifecycle(identity(), profile(), owner_id="other-owner")
        mismatched = SandboxLifecycleIdentity(
            attempt_id="attempt-1", owner_id="owner-1", spec_id="spec-1",
            manifest_digest=DIGEST, image_digest="f" * 64,
            workspace_digest="d" * 64, supervisor=identity().supervisor,
        )
        with self.assertRaisesRegex(ValueError, "lifecycle_image_digest_mismatch"):
            create_sandbox_lifecycle(mismatched, profile(), owner_id="owner-1")

    def test_rejects_incomplete_process_identity(self):
        with self.assertRaisesRegex(ValueError, "process_identity_incomplete"):
            SandboxLifecycleRecord(
                identity=identity(), state="requested",
                process_pid=1234,
            )


if __name__ == "__main__":
    unittest.main()

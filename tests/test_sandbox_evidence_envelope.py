from dataclasses import replace
from datetime import datetime, timezone
import unittest

from core.cgroup_evidence import CgroupV2Limits
from core.linux_host_evidence import LinuxProcessSnapshot
from core.sandbox_evidence_envelope import (
    create_diagnostic_evidence_envelope,
    verify_diagnostic_envelope_integrity,
)
from core.sandbox_runtime import SandboxRuntimeError


class SandboxEvidenceEnvelopeTests(unittest.TestCase):
    def setUp(self):
        self.process = LinuxProcessSnapshot(
            pid=4242,
            start_time_ticks=987654,
            namespace_links=(
                ("user", "user:[11]"), ("pid", "pid:[12]"),
                ("mnt", "mnt:[13]"), ("ipc", "ipc:[14]"),
                ("net", "net:[15]"),
            ),
            real_uid=1000,
            effective_uid=1000,
            real_gid=1000,
            effective_gid=1000,
            no_new_privileges=1,
            seccomp_mode=2,
            effective_capabilities_hex="0000000000000000",
            cgroup_v2_path="/yuki/tasks/42",
            observed_sources=("procfs:stat", "procfs:status", "procfs:ns", "procfs:cgroup"),
            unknown_controls=("mount isolation", "network isolation"),
            attested=False,
        )
        self.limits = CgroupV2Limits(
            cgroup_path="/yuki/tasks/42",
            available_controllers=("cpu", "memory", "pids"),
            cpu_quota=50000,
            cpu_period=100000,
            memory_max_bytes=536870912,
            memory_swap_max_bytes=0,
            pids_max=64,
            unknown_controls=("ancestor limits", "controller delegation"),
            observed_sources=("cgroup2:cpu.max", "cgroup2:memory.max"),
            attested=False,
        )

    def make_envelope(self):
        return create_diagnostic_evidence_envelope(
            nonce="a" * 64,
            manifest_digest="b" * 64,
            runtime_instance_id="container-123",
            process_snapshot=self.process,
            cgroup_limits=self.limits,
            host_boot_id="01234567-89ab-cdef-0123-456789abcdef",
            observed_at=datetime(2026, 12, 11, tzinfo=timezone.utc),
        )

    def test_binds_observations_to_nonce_and_manifest_without_attesting(self):
        envelope = self.make_envelope()
        self.assertEqual(envelope.nonce, "a" * 64)
        self.assertEqual(envelope.manifest_digest, "b" * 64)
        self.assertEqual(envelope.process_pid, 4242)
        self.assertFalse(envelope.attested)
        self.assertEqual(envelope.verification_status, "diagnostic_only")
        self.assertTrue(verify_diagnostic_envelope_integrity(envelope))

    def test_rejects_process_cgroup_membership_mismatch(self):
        limits = replace(self.limits, cgroup_path="/yuki/other")
        with self.assertRaises(SandboxRuntimeError):
            create_diagnostic_evidence_envelope(
                nonce="a" * 64,
                manifest_digest="b" * 64,
                runtime_instance_id="container-123",
                process_snapshot=self.process,
                cgroup_limits=limits,
            )

    def test_rejects_invalid_nonce_and_manifest_digest(self):
        for nonce, digest in (("short", "b" * 64), ("a" * 64, "not-a-digest")):
            with self.subTest(nonce=nonce, digest=digest):
                with self.assertRaises(SandboxRuntimeError):
                    create_diagnostic_evidence_envelope(
                        nonce=nonce,
                        manifest_digest=digest,
                        runtime_instance_id="container-123",
                        process_snapshot=self.process,
                        cgroup_limits=self.limits,
                    )

    def test_integrity_check_detects_modified_envelope_digest(self):
        envelope = self.make_envelope()
        self.assertFalse(verify_diagnostic_envelope_integrity(
            replace(envelope, evidence_digest="0" * 64)
        ))

    def test_integrity_check_rejects_malformed_digest_type(self):
        envelope = self.make_envelope()
        self.assertFalse(verify_diagnostic_envelope_integrity(
            replace(envelope, evidence_digest=123)
        ))

    def test_integrity_check_never_accepts_attested_flag(self):
        envelope = self.make_envelope()
        self.assertFalse(verify_diagnostic_envelope_integrity(
            replace(envelope, attested=True, verification_status="verified")
        ))


if __name__ == "__main__":
    unittest.main()

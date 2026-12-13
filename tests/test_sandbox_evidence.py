import unittest
import tempfile
from pathlib import Path

from core.sandbox_evidence import (
    SandboxEvidenceChallenge, SandboxEvidenceError, SandboxEvidenceVerifier,
    create_sandbox_evidence_challenge, sign_host_evidence,
)
from core.sandbox_manifest import SandboxExecutionManifest
from core.sandbox_policy import SandboxPolicy
from core.sandbox_nonce_store import SQLiteSandboxNonceStore


KEY = b"k" * 32
ISSUER = "yuki-host-verifier"
NOW = 1_800_000_000_000_000_000
ALL_CONTROLS = frozenset({
    "rootless", "user_namespace", "pid_namespace", "mount_namespace",
    "ipc_namespace", "network_namespace", "seccomp_enforced",
    "mandatory_access_control_enforced", "cgroup_cpu_enforced",
    "cgroup_memory_enforced", "cgroup_pids_enforced",
    "read_only_source_mount", "network_disabled", "host_secrets_excluded",
})


class SandboxEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.nonce_path = str(Path(self.tmp.name) / "evidence-nonces.sqlite3")
        self.manifest = SandboxExecutionManifest(
            source_digest="a" * 64,
            image="python@sha256:" + "b" * 64,
            policy=SandboxPolicy(),
            command=("python", "-m", "pytest"),
            target="tests",
        )
        self.challenge = SandboxEvidenceChallenge(
            nonce="c" * 64, execution_id="exec-123",
            manifest_digest=self.manifest.digest,
            expires_at_unix_ns=NOW + 60_000_000_000,
        )
        self.controls = {name: True for name in ALL_CONTROLS}

    def report(self, **changes):
        values = {
            "issuer_id": ISSUER,
            "runtime_id": "container:abc123",
            "host_boot_id": "d" * 64,
            "process_id": 4321,
            "process_start_time_ticks": 987654,
            "controls": self.controls,
            "unknown_controls": (),
            "signing_key": KEY,
            "observed_at_unix_ns": NOW,
        }
        values.update(changes)
        return sign_host_evidence(self.challenge, **values)

    def verifier(self):
        return SandboxEvidenceVerifier(
            issuer_keys={ISSUER: KEY},
            nonce_store=SQLiteSandboxNonceStore(self.nonce_path),
        )

    def test_challenge_factory_uses_random_nonce_and_bounds_ttl(self):
        first = create_sandbox_evidence_challenge(
            self.manifest, execution_id="exec-factory", ttl_seconds=10, now_unix_ns=NOW
        )
        second = create_sandbox_evidence_challenge(
            self.manifest, execution_id="exec-factory", ttl_seconds=10, now_unix_ns=NOW
        )
        self.assertNotEqual(first.nonce, second.nonce)
        self.assertEqual(first.expires_at_unix_ns, NOW + 10_000_000_000)
        with self.assertRaises(SandboxEvidenceError):
            create_sandbox_evidence_challenge(
                self.manifest, execution_id="exec-factory", ttl_seconds=61, now_unix_ns=NOW
            )

    def test_valid_evidence_is_bound_to_nonce_manifest_and_single_use(self):
        report = self.report()
        verifier = self.verifier()
        verifier.verify(self.challenge, report, self.manifest, now_unix_ns=NOW + 1)
        with self.assertRaisesRegex(SandboxEvidenceError, "already been consumed"):
            verifier.verify(self.challenge, report, self.manifest, now_unix_ns=NOW + 1)

    def test_nonce_replay_is_rejected_after_verifier_restart(self):
        report = self.report()
        self.verifier().verify(self.challenge, report, self.manifest, now_unix_ns=NOW + 1)
        restarted = SandboxEvidenceVerifier(
            issuer_keys={ISSUER: KEY},
            nonce_store=SQLiteSandboxNonceStore(self.nonce_path),
        )
        with self.assertRaisesRegex(SandboxEvidenceError, "already been consumed"):
            restarted.verify(self.challenge, report, self.manifest, now_unix_ns=NOW + 1)

    def test_rejects_wrong_manifest_or_challenge_binding(self):
        report = self.report()
        changed = SandboxExecutionManifest(
            source_digest="e" * 64, image=self.manifest.image,
            policy=self.manifest.policy, command=self.manifest.command,
            target=self.manifest.target,
        )
        with self.assertRaisesRegex(SandboxEvidenceError, "does not match manifest"):
            self.verifier().verify(self.challenge, report, changed, now_unix_ns=NOW + 1)

    def test_rejects_tampered_signature_and_untrusted_issuer(self):
        report = self.report()
        from dataclasses import replace
        tampered = replace(report, runtime_id="container:other")
        with self.assertRaisesRegex(SandboxEvidenceError, "signature"):
            self.verifier().verify(self.challenge, tampered, self.manifest, now_unix_ns=NOW + 1)
        with self.assertRaises(SandboxEvidenceError):
            SandboxEvidenceVerifier(
                issuer_keys={"other-host": KEY},
                nonce_store=SQLiteSandboxNonceStore(self.nonce_path),
            ).verify(
                self.challenge, report, self.manifest, now_unix_ns=NOW + 1
            )

    def test_rejects_malformed_schema_controls_and_signature_types(self):
        from dataclasses import replace
        report = self.report()
        malformed = (
            replace(report, schema_version=True),
            replace(report, controls=(([], True),)),
            replace(report, controls=(("rootless", 1),)),
            replace(report, signature=b"not-a-signature"),
        )
        for candidate in malformed:
            with self.subTest(candidate=candidate):
                with self.assertRaises(SandboxEvidenceError):
                    self.verifier().verify(
                        self.challenge, candidate, self.manifest, now_unix_ns=NOW + 1,
                    )

    def test_rejects_missing_false_or_unknown_controls(self):
        for changes in (
            {"controls": {"rootless": True}},
            {"controls": {**self.controls, "network_disabled": False}},
            {"unknown_controls": ("host mount topology not inspected",)},
        ):
            with self.subTest(changes=changes):
                report = self.report(**changes)
                with self.assertRaises(SandboxEvidenceError):
                    self.verifier().verify(self.challenge, report, self.manifest, now_unix_ns=NOW + 1)

    def test_rejects_expired_challenge_and_stale_observation(self):
        report = self.report()
        with self.assertRaisesRegex(SandboxEvidenceError, "expired"):
            self.verifier().verify(self.challenge, report, self.manifest,
                                   now_unix_ns=self.challenge.expires_at_unix_ns + 1)
        stale = self.report(observed_at_unix_ns=NOW - 31_000_000_000)
        with self.assertRaisesRegex(SandboxEvidenceError, "older than 30"):
            self.verifier().verify(self.challenge, stale, self.manifest, now_unix_ns=NOW + 1)

    def test_rejects_weak_signing_key_and_malformed_observations(self):
        with self.assertRaises(SandboxEvidenceError):
            self.report(signing_key=b"short")
        with self.assertRaises(SandboxEvidenceError):
            self.report(controls={"rootless": 1})


if __name__ == "__main__":
    unittest.main()

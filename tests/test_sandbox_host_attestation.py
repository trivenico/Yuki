import json
import unittest
import tempfile
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.sandbox_host_attestation import (
    verify_host_attestation,
    verify_host_attestation_once,
)
from core.sandbox_attestation_challenges import SandboxAttestationChallengeStore
from core.sandbox_runtime import SandboxRuntimeError


class HostAttestationVerificationTests(unittest.TestCase):
    def setUp(self):
        self.private_key = Ed25519PrivateKey.generate()
        self.public_key = self.private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.now = 1_800_000_000
        self.claims = {
            "schema_version": 1,
            "verifier_id": "yuki-host-verifier",
            "verifier_version": "1.0.0",
            "nonce": "a" * 64,
            "manifest_digest": "b" * 64,
            "runtime_instance_id": "container-42",
            "process_pid": 4242,
            "process_start_time_ticks": 987654,
            "host_boot_id": "01234567-89ab-cdef-0123-456789abcdef",
            "issued_at_unix": self.now - 1,
            "expires_at_unix": self.now + 20,
            "controls": {
                "rootless_runtime": True,
                "user_namespace": True,
                "pid_namespace": True,
                "mount_namespace": True,
                "ipc_namespace": True,
                "network_namespace": True,
                "seccomp_enforced": True,
                "mandatory_access_control_enforced": True,
                "cgroup_v2_limits_enforced": True,
                "network_egress_denied": True,
                "host_secrets_excluded": True,
                "runtime_socket_excluded": True,
                "read_only_root": True,
                "workspace_mount_policy": True,
                "process_tree_cleanup": True,
            },
        }

    def signed(self, claims=None):
        payload = json.dumps(
            self.claims if claims is None else claims,
            sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        ).encode("ascii")
        return payload, self.private_key.sign(payload)

    def verify(self, payload, signature, **overrides):
        args = {
            "payload": payload,
            "signature": signature,
            "trusted_public_key": self.public_key,
            "expected_nonce": "a" * 64,
            "expected_manifest_digest": "b" * 64,
            "expected_runtime_instance_id": "container-42",
            "expected_process_pid": 4242,
            "expected_process_start_time_ticks": 987654,
            "expected_host_boot_id": "01234567-89ab-cdef-0123-456789abcdef",
            "now_unix": self.now,
        }
        args.update(overrides)
        return verify_host_attestation(**args)

    def test_accepts_valid_signed_attestation_bound_to_exact_expectations(self):
        payload, signature = self.signed()
        result = self.verify(payload, signature)
        self.assertTrue(result.signature_verified)
        self.assertEqual(result.verification_status, "signature_verified")
        self.assertEqual(result.runtime_instance_id, "container-42")
        self.assertEqual(len(result.controls), 15)

    def test_rejects_invalid_signature(self):
        payload, _ = self.signed()
        with self.assertRaises(SandboxRuntimeError):
            self.verify(payload, b"x" * 64)

    def test_rejects_nonce_manifest_runtime_and_process_mismatches(self):
        payload, signature = self.signed()
        mismatches = (
            {"expected_nonce": "c" * 64},
            {"expected_manifest_digest": "d" * 64},
            {"expected_runtime_instance_id": "other-container"},
            {"expected_process_pid": 4243},
            {"expected_process_start_time_ticks": 987655},
            {"expected_host_boot_id": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"},
        )
        for mismatch in mismatches:
            with self.subTest(mismatch=mismatch):
                with self.assertRaises(SandboxRuntimeError):
                    self.verify(payload, signature, **mismatch)

    def test_rejects_false_missing_and_unknown_controls(self):
        for mutation in ("false", "missing", "unknown"):
            claims = json.loads(json.dumps(self.claims))
            if mutation == "false":
                claims["controls"]["network_egress_denied"] = False
            elif mutation == "missing":
                del claims["controls"]["seccomp_enforced"]
            else:
                claims["controls"]["invented_control"] = True
            payload, signature = self.signed(claims)
            with self.subTest(mutation=mutation):
                with self.assertRaises(SandboxRuntimeError):
                    self.verify(payload, signature)

    def test_rejects_stale_or_overlong_validity_window(self):
        claims = json.loads(json.dumps(self.claims))
        claims["expires_at_unix"] = self.now
        payload, signature = self.signed(claims)
        with self.assertRaises(SandboxRuntimeError):
            self.verify(payload, signature)

        claims = json.loads(json.dumps(self.claims))
        claims["expires_at_unix"] = self.now + 301
        payload, signature = self.signed(claims)
        with self.assertRaises(SandboxRuntimeError):
            self.verify(payload, signature)

    def test_rejects_noncanonical_and_duplicate_key_json(self):
        payload, signature = self.signed()
        with self.assertRaises(SandboxRuntimeError):
            self.verify(payload + b" ", signature)

        duplicate = b'{"schema_version":1,"schema_version":1}'
        with self.assertRaises(SandboxRuntimeError):
            self.verify(duplicate, b"x" * 64)

    def test_one_time_verification_consumes_nonce_only_after_valid_signature(self):
        with tempfile.TemporaryDirectory() as directory:
            store = SandboxAttestationChallengeStore(Path(directory) / "challenge.sqlite3")
            challenge = store.issue(
                manifest_digest=self.claims["manifest_digest"],
                runtime_instance_id=self.claims["runtime_instance_id"],
                process_pid=self.claims["process_pid"],
                process_start_time_ticks=self.claims["process_start_time_ticks"],
                host_boot_id=self.claims["host_boot_id"],
                ttl_seconds=30,
                now_unix=self.now - 1,
            )
            claims = dict(self.claims, nonce=challenge.nonce)
            payload, signature = self.signed(claims)
            args = {
                "challenge_store": store, "payload": payload, "signature": signature,
                "trusted_public_key": self.public_key, "expected_nonce": challenge.nonce,
                "expected_manifest_digest": challenge.manifest_digest,
                "expected_runtime_instance_id": challenge.runtime_instance_id,
                "expected_process_pid": challenge.process_pid,
                "expected_process_start_time_ticks": challenge.process_start_time_ticks,
                "expected_host_boot_id": challenge.host_boot_id, "now_unix": self.now,
            }
            with self.assertRaises(SandboxRuntimeError):
                verify_host_attestation_once(**{**args, "signature": b"x" * 64})
            result = verify_host_attestation_once(**args)
            self.assertTrue(result.attestation.signature_verified)
            self.assertEqual(result.consumption.status, "consumed")
            with self.assertRaises(SandboxRuntimeError):
                verify_host_attestation_once(**args)

    def test_rejects_invalid_key_and_signature_sizes(self):
        payload, signature = self.signed()
        with self.assertRaises(SandboxRuntimeError):
            self.verify(payload, signature, trusted_public_key=b"x" * 31)
        with self.assertRaises(SandboxRuntimeError):
            self.verify(payload, b"x" * 63)


if __name__ == "__main__":
    unittest.main()

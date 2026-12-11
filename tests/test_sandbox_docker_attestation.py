"""Challenge-bound Docker observation attestation tests; authored, not run."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.sandbox_attestation_challenges import SandboxAttestationChallengeStore
from core.sandbox_docker_delivery_receipts import SQLiteDockerEvidenceDeliveryReceipts
from core.sandbox_docker_attestation import (
    docker_observation_digest,
    verify_docker_observation_attestation_once,
)
from core.sandbox_runtime import SandboxRuntimeError
from core.sandbox_lifecycle import SandboxLifecycleIdentity, SandboxLifecycleRecord, SandboxSupervisorIdentity
from core.sandbox_lifecycle_store import SandboxLifecycleStore


class DockerObservationAttestationTests(unittest.TestCase):
    def setUp(self):
        self.now = 1800000000
        self.private = Ed25519PrivateKey.generate()
        self.public = self.private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "sandbox-trust.db"
        self.store = SandboxAttestationChallengeStore(self.database)
        self.lifecycle_store = SandboxLifecycleStore(self.database)
        self.expected = {
            "manifest_digest": "a" * 64, "runtime_instance_id": "d" * 64,
            "process_pid": 1234, "process_start_time_ticks": 987,
            "host_boot_id": "01234567-89ab-cdef-0123-456789abcdef",
        }
        self.challenge = self.store.issue(**self.expected, ttl_seconds=30, now_unix=self.now - 1)
        supervisor = SandboxSupervisorIdentity("host-supervisor", "1.0", self.expected["host_boot_id"], "key-1")
        identity = SandboxLifecycleIdentity("attempt-1", "owner-1", "spec-1", self.expected["manifest_digest"], "f"*64, "a"*64, supervisor)
        self.lifecycle_store.create(SandboxLifecycleRecord(identity=identity))
        preparing = self.lifecycle_store.transition(attempt_id="attempt-1", owner_id="owner-1", expected_version=0, next_state="preparing")
        started = self.lifecycle_store.transition(attempt_id="attempt-1", owner_id="owner-1", expected_version=preparing.version, next_state="started", container_id="d"*64, process_pid=1234, process_start_time_ticks=987)
        self.lifecycle_store.transition(attempt_id="attempt-1", owner_id="owner-1", expected_version=started.version, next_state="running")
        self.peer = {
            "pid": 55, "uid": 0, "gid": 0, "start_time_ticks": 100,
            "host_boot_id": self.expected["host_boot_id"],
            "executable_path": "/usr/bin/dockerd", "executable_sha256": "b" * 64,
            "socket_device": 1, "socket_inode": 2,
        }
        self.responses = (
            ("/version", "c" * 64),
            ("/v1.41/containers/" + "d" * 64 + "/json", "e" * 64),
        )
        self.observation_digest = docker_observation_digest(
            peer=self.peer, api_version="1.41", response_sha256=self.responses,
        )
        self.claims = {
            "schema_version": 1, "nonce": self.challenge.nonce,
            "manifest_digest": self.expected["manifest_digest"],
            "runtime_instance_id": self.expected["runtime_instance_id"],
            "process_pid": self.expected["process_pid"],
            "process_start_time_ticks": self.expected["process_start_time_ticks"],
            "host_boot_id": self.expected["host_boot_id"],
            "lifecycle_attempt_id": "attempt-1", "lifecycle_version": 3,
            "peer": self.peer, "api_version": "1.41",
            "response_sha256": [{"path": p, "sha256": d} for p, d in self.responses],
            "observation_digest": self.observation_digest,
            "issued_at_unix": self.now - 1, "expires_at_unix": self.now + 20,
        }

    def tearDown(self):
        self.temp.cleanup()

    def signed(self, claims=None):
        payload = json.dumps(self.claims if claims is None else claims,
            sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        return payload, self.private.sign(payload)

    def args(self, payload, signature):
        return {
            "challenge_store": self.store, "payload": payload, "signature": signature,
            "trusted_public_key": self.public, "expected_nonce": self.challenge.nonce,
            "lifecycle_store": self.lifecycle_store, "owner_id": "owner-1", "attempt_id": "attempt-1", "expected_peer_pid": 55,
            "expected_peer_start_time_ticks": 100, "expected_peer_uid": 0,
            "expected_peer_gid": 0, "expected_peer_executable_path": "/usr/bin/dockerd",
            "expected_peer_executable_sha256": "b" * 64,
            "expected_peer_host_boot_id": self.expected["host_boot_id"],
            "expected_peer_socket_device": 1, "expected_peer_socket_inode": 2,
            "expected_container_ids": ("d" * 64,),
            "now_unix": self.now,
        }

    def test_accepts_exact_signed_peer_response_and_lifecycle_binding(self):
        payload, signature = self.signed()
        result = verify_docker_observation_attestation_once(**self.args(payload, signature))
        self.assertEqual(result.peer_pid, 55)
        self.assertEqual(result.lifecycle_version, 3)
        self.assertEqual(result.consumption.status, "consumed")

    def test_rejects_changed_response_digest_without_consuming_challenge(self):
        claims = dict(self.claims)
        claims["response_sha256"] = [{"path": "/version", "sha256": "9" * 64}]
        payload, signature = self.signed(claims)
        with self.assertRaises(SandboxRuntimeError):
            verify_docker_observation_attestation_once(**self.args(payload, signature))
        payload, signature = self.signed()
        verify_docker_observation_attestation_once(**self.args(payload, signature))

    def test_rejects_peer_or_lifecycle_substitution(self):
        for mutation in ("peer",):
            claims = json.loads(json.dumps(self.claims))
            if mutation == "peer":
                claims["peer"]["uid"] = 1000
            else:
                claims["lifecycle_version"] = 5
            payload, signature = self.signed(claims)
            with self.subTest(mutation=mutation):
                with self.assertRaises(SandboxRuntimeError):
                    verify_docker_observation_attestation_once(**self.args(payload, signature))

    def test_rejects_lifecycle_version_change_before_challenge_consumption(self):
        payload, signature = self.signed()
        current = self.lifecycle_store.get_verified(attempt_id="attempt-1", owner_id="owner-1")
        self.lifecycle_store.transition(
            attempt_id="attempt-1", owner_id="owner-1",
            expected_version=current.version, next_state="cancelling",
        )
        with self.assertRaises(SandboxRuntimeError):
            verify_docker_observation_attestation_once(**self.args(payload, signature))

    def test_atomic_consume_rejects_stale_lifecycle_version_without_consuming_nonce(self):
        with self.assertRaises(SandboxRuntimeError):
            self.store.consume_verified_with_lifecycle(
                lifecycle_store=self.lifecycle_store, owner_id="owner-1",
                attempt_id="attempt-1", expected_lifecycle_version=2,
                nonce=self.challenge.nonce,
                manifest_digest=self.expected["manifest_digest"],
                runtime_instance_id=self.expected["runtime_instance_id"],
                process_pid=self.expected["process_pid"],
                process_start_time_ticks=self.expected["process_start_time_ticks"],
                host_boot_id=self.expected["host_boot_id"], now_unix=self.now,
            )
        payload, signature = self.signed()
        verify_docker_observation_attestation_once(**self.args(payload, signature))

    def test_atomic_consume_requires_shared_database_file(self):
        separate = SandboxLifecycleStore(Path(self.temp.name) / "separate-lifecycle.db")
        with self.assertRaises(SandboxRuntimeError):
            self.store.consume_verified_with_lifecycle(
                lifecycle_store=separate, owner_id="owner-1",
                attempt_id="attempt-1", expected_lifecycle_version=3,
                nonce=self.challenge.nonce,
                manifest_digest=self.expected["manifest_digest"],
                runtime_instance_id=self.expected["runtime_instance_id"],
                process_pid=self.expected["process_pid"],
                process_start_time_ticks=self.expected["process_start_time_ticks"],
                host_boot_id=self.expected["host_boot_id"], now_unix=self.now,
            )

    def test_delivery_receipt_and_verification_evidence_commit_atomically(self):
        receipts = SQLiteDockerEvidenceDeliveryReceipts(self.database)
        certificate = "1" * 64
        delivery_id = "delivery-atomic-transaction-01"
        envelope = "2" * 64
        receipts.begin(
            certificate_sha256=certificate, delivery_id=delivery_id,
            envelope_sha256=envelope,
        )
        payload, signature = self.signed()
        args = self.args(payload, signature)
        args.update(
            delivery_certificate_sha256=certificate,
            delivery_id=delivery_id,
            delivery_envelope_sha256=envelope,
        )
        result = verify_docker_observation_attestation_once(**args)
        self.assertEqual(result.consumption.status, "consumed")
        with sqlite3.connect(self.database) as db:
            receipt = db.execute("""
                SELECT status,receipt_json FROM sandbox_docker_delivery_receipts
                WHERE certificate_sha256=? AND delivery_id=?
            """, (certificate, delivery_id)).fetchone()
            evidence = db.execute("""
                SELECT envelope_sha256,challenge_nonce_sha256,owner_id,attempt_id,
                       lifecycle_version,payload_sha256,consumed_at_unix
                FROM sandbox_docker_delivery_verifications
                WHERE certificate_sha256=? AND delivery_id=?
            """, (certificate, delivery_id)).fetchone()
        self.assertEqual(receipt[0], "accepted")
        self.assertEqual(json.loads(receipt[1]), {
            "lifecycle_attempt_id": "attempt-1",
            "lifecycle_version": 3,
            "payload_digest": hashlib.sha256(payload).hexdigest(),
        })
        self.assertEqual(evidence[:6], (
            envelope, hashlib.sha256(self.challenge.nonce.encode("ascii")).hexdigest(),
            "owner-1", "attempt-1", 3, hashlib.sha256(payload).hexdigest(),
        ))
        self.assertEqual(evidence[6], self.now)

    def test_verification_record_failure_rolls_back_challenge_and_receipt_acceptance(self):
        receipts = SQLiteDockerEvidenceDeliveryReceipts(self.database)
        certificate = "3" * 64
        delivery_id = "delivery-atomic-rollback-01"
        envelope = "4" * 64
        receipts.begin(
            certificate_sha256=certificate, delivery_id=delivery_id,
            envelope_sha256=envelope,
        )
        with sqlite3.connect(self.database) as db:
            db.execute("""
                CREATE TRIGGER force_delivery_evidence_failure
                BEFORE INSERT ON sandbox_docker_delivery_verifications
                BEGIN SELECT RAISE(ABORT, 'forced_evidence_failure'); END
            """)
        payload, signature = self.signed()
        args = self.args(payload, signature)
        args.update(
            delivery_certificate_sha256=certificate,
            delivery_id=delivery_id,
            delivery_envelope_sha256=envelope,
        )
        with self.assertRaises(SandboxRuntimeError):
            verify_docker_observation_attestation_once(**args)
        with sqlite3.connect(self.database) as db:
            challenge = db.execute(
                "SELECT status FROM sandbox_attestation_challenges WHERE nonce_digest=?",
                (hashlib.sha256(self.challenge.nonce.encode("ascii")).hexdigest(),),
            ).fetchone()
            receipt = db.execute("""
                SELECT status,receipt_json FROM sandbox_docker_delivery_receipts
                WHERE certificate_sha256=? AND delivery_id=?
            """, (certificate, delivery_id)).fetchone()
            evidence = db.execute("""
                SELECT COUNT(*) FROM sandbox_docker_delivery_verifications
                WHERE certificate_sha256=? AND delivery_id=?
            """, (certificate, delivery_id)).fetchone()[0]
        self.assertEqual(challenge, ("issued",))
        self.assertEqual(receipt, ("started", None))
        self.assertEqual(evidence, 0)

    def test_rejects_unknown_fields_and_replay(self):
        claims = dict(self.claims, untrusted_extra=True)
        payload, signature = self.signed(claims)
        with self.assertRaises(SandboxRuntimeError):
            verify_docker_observation_attestation_once(**self.args(payload, signature))
        payload, signature = self.signed()
        args = self.args(payload, signature)
        verify_docker_observation_attestation_once(**args)
        with self.assertRaises(SandboxRuntimeError):
            verify_docker_observation_attestation_once(**args)


if __name__ == "__main__":
    unittest.main()

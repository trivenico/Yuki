"""Independent Docker verifier service tests; authored, not run."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from core.sandbox_attestation_challenges import SandboxAttestationChallengeStore
from core.sandbox_docker_host_observer import DockerHostObservationEvidence
from core.sandbox_docker_signer import SignedDockerObservation
from core.sandbox_docker_verifier_service import (
    DockerVerifierPeerPolicy,
    TrustedDockerObservationVerifier,
)
from core.sandbox_lifecycle import (
    SandboxLifecycleIdentity, SandboxLifecycleRecord, SandboxSupervisorIdentity,
)
from core.sandbox_lifecycle_store import SandboxLifecycleStore


class _Keys:
    def __init__(self):
        self.ids = []

    def public_key(self, key_id):
        self.ids.append(key_id)
        return b"k" * 32


class TrustedDockerObservationVerifierTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        db = Path(self.temp.name) / "trust.db"
        self.lifecycle = SandboxLifecycleStore(db)
        self.challenges = SandboxAttestationChallengeStore(db)
        self.container = "a" * 64
        supervisor = SandboxSupervisorIdentity(
            "host-1", "1.0", "01234567-89ab-cdef-0123-456789abcdef", "observer-key",
        )
        identity = SandboxLifecycleIdentity(
            "attempt-1", "owner-1", "spec-1", "b" * 64, "c" * 64, "d" * 64, supervisor,
        )
        self.lifecycle.create(SandboxLifecycleRecord(identity=identity))
        preparing = self.lifecycle.transition(
            attempt_id="attempt-1", owner_id="owner-1", expected_version=0,
            next_state="preparing",
        )
        started = self.lifecycle.transition(
            attempt_id="attempt-1", owner_id="owner-1", expected_version=preparing.version,
            next_state="started", container_id=self.container, process_pid=1234,
            process_start_time_ticks=5678,
        )
        self.active = self.lifecycle.transition(
            attempt_id="attempt-1", owner_id="owner-1", expected_version=started.version,
            next_state="running",
        )
        self.keys = _Keys()
        self.policy = DockerVerifierPeerPolicy(
            pid=88, uid=0, gid=0, start_time_ticks=999,
            host_boot_id="01234567-89ab-cdef-0123-456789abcdef",
            executable_path="/usr/bin/dockerd", executable_sha256="e" * 64,
            socket_device=1, socket_inode=2,
        )
        self.evidence = DockerHostObservationEvidence(
            challenge=SimpleNamespace(nonce="f" * 64),
            signed_observation=SignedDockerObservation(
                payload=b"{}", signature=b"s" * 64, payload_digest="0" * 64,
            ),
            lifecycle_attempt_id="attempt-1",
            lifecycle_version=self.active.version,
            signing_key_id="observer-key",
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_verification_uses_operator_policy_and_lifecycle_key(self):
        verifier = TrustedDockerObservationVerifier(
            lifecycle_store=self.lifecycle, challenge_store=self.challenges,
            public_keys=self.keys, peer_policy=self.policy,
        )
        expected = object()
        with patch(
            "core.sandbox_docker_verifier_service.verify_docker_observation_attestation_once",
            return_value=expected,
        ) as verify_once:
            result = verifier.verify(
                evidence=self.evidence, owner_id="owner-1", attempt_id="attempt-1",
            )
        self.assertIs(result, expected)
        self.assertEqual(self.keys.ids, ["observer-key"])
        args = verify_once.call_args.kwargs
        self.assertEqual(args["expected_nonce"], "f" * 64)
        self.assertEqual(args["expected_peer_pid"], 88)
        self.assertEqual(args["expected_peer_executable_sha256"], "e" * 64)
        self.assertEqual(args["expected_container_ids"], (self.container,))

    def test_wrong_lifecycle_key_binding_is_rejected_before_key_lookup(self):
        verifier = TrustedDockerObservationVerifier(
            lifecycle_store=self.lifecycle, challenge_store=self.challenges,
            public_keys=self.keys, peer_policy=self.policy,
        )
        altered = DockerHostObservationEvidence(
            challenge=self.evidence.challenge,
            signed_observation=self.evidence.signed_observation,
            lifecycle_attempt_id="attempt-1",
            lifecycle_version=self.active.version,
            signing_key_id="attacker-key",
        )
        with self.assertRaisesRegex(ValueError, "lifecycle_or_key_binding"):
            verifier.verify(evidence=altered, owner_id="owner-1", attempt_id="attempt-1")
        self.assertEqual(self.keys.ids, [])

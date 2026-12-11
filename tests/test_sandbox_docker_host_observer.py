"""Trusted Docker host observer facade tests; authored, not run."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.sandbox_attestation_challenges import SandboxAttestationChallengeStore
from core.sandbox_docker_host_observer import (
    DockerHostObserverConfig,
    TrustedDockerHostObserver,
)
from core.sandbox_lifecycle import (
    SandboxLifecycleIdentity, SandboxLifecycleRecord, SandboxSupervisorIdentity,
)
from core.sandbox_lifecycle_store import SandboxLifecycleStore


class _KeyProvider:
    def __init__(self):
        self.key = Ed25519PrivateKey.generate()
        self.requested = []

    def signing_key(self, key_id):
        self.requested.append(key_id)
        return self.key


class TrustedDockerHostObserverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "trust.db"
        self.lifecycle = SandboxLifecycleStore(self.database)
        self.challenges = SandboxAttestationChallengeStore(self.database)
        self.container_id = "a" * 64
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
            next_state="started", container_id=self.container_id, process_pid=1234,
            process_start_time_ticks=5678,
        )
        self.active = self.lifecycle.transition(
            attempt_id="attempt-1", owner_id="owner-1", expected_version=started.version,
            next_state="running",
        )
        self.config = DockerHostObserverConfig(
            socket_path="/run/docker.sock", expected_peer_uid=0, expected_peer_gid=0,
            expected_executable_path="/usr/bin/dockerd",
            expected_labels=(("io.yuki.managed", "true"),),
            expected_image_reference="registry.example/yuki@sha256:" + "c" * 64,
            expected_image_id="sha256:" + "f" * 64,
        )
        self.provider = _KeyProvider()

    def tearDown(self):
        self.temp.cleanup()

    def test_stores_must_share_exact_database(self):
        other = SandboxAttestationChallengeStore(Path(self.temp.name) / "other.db")
        with self.assertRaisesRegex(ValueError, "share_database"):
            TrustedDockerHostObserver(
                config=self.config, lifecycle_store=self.lifecycle,
                challenge_store=other, key_provider=self.provider,
            )

    def test_observation_uses_lifecycle_container_and_operator_key_id(self):
        observer = TrustedDockerHostObserver(
            config=self.config, lifecycle_store=self.lifecycle,
            challenge_store=self.challenges, key_provider=self.provider,
        )
        with patch(
            "core.sandbox_docker_host_observer.observe_docker_api_over_authenticated_peer"
        ) as observe, patch(
            "core.sandbox_docker_host_observer.sign_authenticated_docker_observation"
        ) as sign:
            observe.return_value = object()
            sign.return_value = object()
            result = observer.collect(owner_id="owner-1", attempt_id="attempt-1")
        self.assertEqual(self.provider.requested, ["observer-key"])
        self.assertEqual(observe.call_args.kwargs["expected_container_ids"], (self.container_id,))
        self.assertEqual(sign.call_args.kwargs["challenge"], result.challenge)
        self.assertEqual(result.lifecycle_version, self.active.version)
        self.assertEqual(result.signing_key_id, "observer-key")

    def test_operator_image_pin_must_match_lifecycle_digest(self):
        wrong_config = DockerHostObserverConfig(
            socket_path="/run/docker.sock", expected_peer_uid=0, expected_peer_gid=0,
            expected_executable_path="/usr/bin/dockerd",
            expected_labels=(("io.yuki.managed", "true"),),
            expected_image_reference="registry.example/yuki@sha256:" + "e" * 64,
            expected_image_id="sha256:" + "f" * 64,
        )
        observer = TrustedDockerHostObserver(
            config=wrong_config, lifecycle_store=self.lifecycle,
            challenge_store=self.challenges, key_provider=self.provider,
        )
        with patch("core.sandbox_docker_host_observer.observe_docker_api_over_authenticated_peer") as observe:
            with self.assertRaisesRegex(RuntimeError, "image_pin_lifecycle_mismatch"):
                observer.collect(owner_id="owner-1", attempt_id="attempt-1")
        observe.assert_not_called()
        self.assertEqual(self.provider.requested, [])

    def test_inactive_lifecycle_is_rejected_before_challenge_or_key_access(self):
        self.lifecycle.transition(
            attempt_id="attempt-1", owner_id="owner-1", expected_version=self.active.version,
            next_state="cancelling",
        )
        observer = TrustedDockerHostObserver(
            config=self.config, lifecycle_store=self.lifecycle,
            challenge_store=self.challenges, key_provider=self.provider,
        )
        with self.assertRaisesRegex(RuntimeError, "not_active"):
            observer.collect(owner_id="owner-1", attempt_id="attempt-1")
        self.assertEqual(self.provider.requested, [])

"""Host-side Docker observation signer tests; authored, not run."""
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from core.sandbox_attestation_challenges import SandboxAttestationChallengeStore
from core.sandbox_docker_api import DockerAPIObservation
from core.sandbox_docker_observer import DockerContainerIdentity
from core.sandbox_docker_peer import DockerPeerIdentity
from core.sandbox_docker_signer import sign_authenticated_docker_observation
from core.sandbox_lifecycle import (
    SandboxLifecycleIdentity, SandboxLifecycleRecord, SandboxSupervisorIdentity,
)
from core.sandbox_lifecycle_store import SandboxLifecycleStore


class DockerObservationSignerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = SandboxAttestationChallengeStore(Path(self.temp.name) / "challenges.db")
        self.lifecycle_store = SandboxLifecycleStore(Path(self.temp.name) / "lifecycle.db")
        self.now = 1800000000
        self.container_id = "a" * 64
        self.supervisor = SandboxSupervisorIdentity(
            supervisor_id="host-supervisor", supervisor_version="1.0",
            host_boot_id="01234567-89ab-cdef-0123-456789abcdef",
            signing_key_id="docker-observer-key",
        )
        identity = SandboxLifecycleIdentity(
            attempt_id="attempt-1", owner_id="owner-1", spec_id="spec-1",
            manifest_digest="b" * 64, image_digest="c" * 64,
            workspace_digest="d" * 64, supervisor=self.supervisor,
        )
        record = SandboxLifecycleRecord(identity=identity)
        self.lifecycle_store.create(record)
        preparing = self.lifecycle_store.transition(
            attempt_id="attempt-1", owner_id="owner-1", expected_version=0,
            next_state="preparing",
        )
        started = self.lifecycle_store.transition(
            attempt_id="attempt-1", owner_id="owner-1", expected_version=preparing.version,
            next_state="started", container_id=self.container_id, process_pid=4321,
            process_start_time_ticks=9876,
        )
        self.lifecycle = self.lifecycle_store.transition(
            attempt_id="attempt-1", owner_id="owner-1", expected_version=started.version,
            next_state="running",
        )
        self.challenge = self.store.issue(
            manifest_digest=identity.manifest_digest,
            runtime_instance_id=self.container_id, process_pid=4321,
            process_start_time_ticks=9876,
            host_boot_id=self.supervisor.host_boot_id,
            ttl_seconds=30, now_unix=self.now - 1,
        )
        peer = DockerPeerIdentity(
            pid=99, uid=0, gid=0, process_start_time_ticks=111,
            host_boot_id=self.supervisor.host_boot_id,
            executable_path="/usr/bin/dockerd", executable_sha256="f" * 64,
            socket_device=1, socket_inode=2,
        )
        container = DockerContainerIdentity(
            container_id=self.container_id, image_reference="image@sha256:" + "c" * 64,
            image_id="sha256:" + "c" * 64, labels=(("yuki.attempt", "attempt-1"),),
            running=True,
        )
        self.observation = DockerAPIObservation(
            peer=peer, api_version="1.41", containers=(container,),
            response_sha256=(("/version", "1" * 64),
                ("/v1.41/containers/" + self.container_id + "/json", "2" * 64)),
            total_response_bytes=1024,
        )
        self.key = Ed25519PrivateKey.generate()

    def tearDown(self):
        self.temp.cleanup()

    def test_signs_claims_derived_from_exact_lifecycle_and_observation(self):
        signed = sign_authenticated_docker_observation(
            observation=self.observation, challenge=self.challenge,
            lifecycle_store=self.lifecycle_store, owner_id="owner-1", attempt_id="attempt-1",
            signing_key=self.key, now_unix=self.now,
        )
        self.key.public_key().verify(signed.signature, signed.payload)
        self.assertEqual(len(signed.signature), 64)
        self.assertEqual(len(signed.payload_digest), 64)

    def test_rejects_lifecycle_or_container_substitution(self):
        from dataclasses import replace
        changed = self.lifecycle_store.transition(
            attempt_id="attempt-1", owner_id="owner-1", expected_version=self.lifecycle.version,
            next_state="cancelling",
        )
        with self.assertRaises(ValueError):
            sign_authenticated_docker_observation(
                observation=self.observation, challenge=self.challenge,
                lifecycle_store=self.lifecycle_store, owner_id="owner-1", attempt_id="attempt-1",
                signing_key=self.key, now_unix=self.now,
            )
        bad_container = replace(
            self.observation,
            containers=(replace(self.observation.containers[0], container_id="9" * 64),),
        )
        with self.assertRaises(ValueError):
            sign_authenticated_docker_observation(
                observation=bad_container, challenge=self.challenge,
                lifecycle_store=self.lifecycle_store, owner_id="owner-1", attempt_id="attempt-1",
                signing_key=self.key, now_unix=self.now,
            )

    def test_rejects_nonrunning_and_expired_challenge(self):
        from dataclasses import replace
        stopped = replace(
            self.observation,
            containers=(replace(self.observation.containers[0], running=False),),
        )
        with self.assertRaises(ValueError):
            sign_authenticated_docker_observation(
                observation=stopped, challenge=self.challenge,
                lifecycle_store=self.lifecycle_store, owner_id="owner-1", attempt_id="attempt-1",
                signing_key=self.key, now_unix=self.now,
            )
        with self.assertRaises(ValueError):
            sign_authenticated_docker_observation(
                observation=self.observation, challenge=self.challenge,
                lifecycle_store=self.lifecycle_store, owner_id="owner-1", attempt_id="attempt-1",
                signing_key=self.key, now_unix=self.challenge.expires_at_unix,
            )


if __name__ == "__main__":
    unittest.main()

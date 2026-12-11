"""Independent verifier adapter for signed Docker host-observation evidence.

All peer identity expectations and public-key resolution are operator-owned
inputs. Evidence cannot choose its own trust policy or key.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from core.sandbox_attestation_challenges import SandboxAttestationChallengeStore
from core.sandbox_docker_attestation import (
    VerifiedDockerObservationAttestation,
    verify_docker_observation_attestation_once,
)
from core.sandbox_docker_host_observer import DockerHostObservationEvidence
from core.sandbox_lifecycle_store import SandboxLifecycleStore


class DockerObserverPublicKeyRegistry(Protocol):
    """Verifier-side trust registry, provisioned independently of evidence."""

    def public_key(self, key_id: str) -> bytes:
        """Return exactly 32 raw Ed25519 public-key bytes for a trusted key ID."""


@dataclass(frozen=True, slots=True)
class DockerVerifierPeerPolicy:
    """Pinned observer process identity and socket identity on the trusted host."""

    pid: int
    uid: int
    gid: int | None
    start_time_ticks: int
    host_boot_id: str
    executable_path: str
    executable_sha256: str
    socket_device: int
    socket_inode: int

    def __post_init__(self) -> None:
        for name in ("pid", "uid", "start_time_ticks", "socket_device", "socket_inode"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError("docker_verifier_peer_policy_invalid")
        if self.pid == 0:
            raise ValueError("docker_verifier_peer_policy_invalid")
        if self.gid is not None and (type(self.gid) is not int or self.gid < 0):
            raise ValueError("docker_verifier_peer_policy_invalid")
        if type(self.host_boot_id) is not str or not self.host_boot_id or len(self.host_boot_id) > 64:
            raise ValueError("docker_verifier_peer_policy_invalid")
        if type(self.executable_path) is not str or not self.executable_path.startswith("/"):
            raise ValueError("docker_verifier_peer_policy_invalid")
        if (type(self.executable_sha256) is not str or len(self.executable_sha256) != 64
                or any(ch not in "0123456789abcdef" for ch in self.executable_sha256)):
            raise ValueError("docker_verifier_peer_policy_invalid")


class TrustedDockerObservationVerifier:
    """Verify evidence against pinned policy and consume its challenge atomically."""

    def __init__(
        self,
        *,
        lifecycle_store: SandboxLifecycleStore,
        challenge_store: SandboxAttestationChallengeStore,
        public_keys: DockerObserverPublicKeyRegistry,
        peer_policy: DockerVerifierPeerPolicy,
    ) -> None:
        if not isinstance(lifecycle_store, SandboxLifecycleStore):
            raise TypeError("trusted_sandbox_lifecycle_store_required")
        if not isinstance(challenge_store, SandboxAttestationChallengeStore):
            raise TypeError("trusted_sandbox_challenge_store_required")
        if not isinstance(peer_policy, DockerVerifierPeerPolicy):
            raise TypeError("docker_verifier_peer_policy_required")
        if not callable(getattr(public_keys, "public_key", None)):
            raise TypeError("docker_verifier_public_key_registry_required")
        self._lifecycle_store = lifecycle_store
        self._challenge_store = challenge_store
        self._public_keys = public_keys
        self._peer_policy = peer_policy

    def verify(
        self, *, evidence: DockerHostObservationEvidence, owner_id: str, attempt_id: str,
        delivery_certificate_sha256: str | None = None,
        delivery_id: str | None = None,
        delivery_envelope_sha256: str | None = None,
    ) -> VerifiedDockerObservationAttestation:
        if not isinstance(evidence, DockerHostObservationEvidence):
            raise ValueError("docker_verifier_evidence_type_invalid")
        if (type(owner_id) is not str or not owner_id.strip()
                or type(attempt_id) is not str or evidence.lifecycle_attempt_id != attempt_id):
            raise ValueError("docker_verifier_request_binding_invalid")
        try:
            lifecycle = self._lifecycle_store.get_verified(owner_id=owner_id, attempt_id=attempt_id)
        except (ValueError, RuntimeError):
            raise ValueError("docker_verifier_lifecycle_unavailable") from None
        if (lifecycle.version != evidence.lifecycle_version
                or lifecycle.record.identity.supervisor.signing_key_id != evidence.signing_key_id):
            raise ValueError("docker_verifier_evidence_lifecycle_or_key_binding_mismatch")
        try:
            public_key = self._public_keys.public_key(evidence.signing_key_id)
        except Exception:
            raise ValueError("docker_verifier_trusted_key_unavailable") from None
        if type(public_key) is not bytes or len(public_key) != 32:
            raise ValueError("docker_verifier_trusted_key_invalid")
        peer = self._peer_policy
        signed = evidence.signed_observation
        return verify_docker_observation_attestation_once(
            challenge_store=self._challenge_store,
            payload=signed.payload,
            signature=signed.signature,
            trusted_public_key=public_key,
            expected_nonce=evidence.challenge.nonce,
            lifecycle_store=self._lifecycle_store,
            owner_id=owner_id,
            attempt_id=attempt_id,
            expected_peer_pid=peer.pid,
            expected_peer_uid=peer.uid,
            expected_peer_gid=peer.gid,
            expected_peer_start_time_ticks=peer.start_time_ticks,
            expected_peer_executable_path=peer.executable_path,
            expected_peer_executable_sha256=peer.executable_sha256,
            expected_peer_host_boot_id=peer.host_boot_id,
            expected_peer_socket_device=peer.socket_device,
            expected_peer_socket_inode=peer.socket_inode,
            expected_container_ids=(lifecycle.record.container_id,),
            delivery_certificate_sha256=delivery_certificate_sha256,
            delivery_id=delivery_id,
            delivery_envelope_sha256=delivery_envelope_sha256,
        )

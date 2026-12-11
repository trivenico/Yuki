"""Operator-configured host observer facade for challenge-bound Docker evidence.

This is an evidence collector, not an execution supervisor or authorization
service. Secrets and private-key custody remain behind an injected provider.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Protocol

from core.sandbox_attestation_challenges import (
    SandboxAttestationChallenge,
    SandboxAttestationChallengeStore,
)
from core.sandbox_docker_api import observe_docker_api_over_authenticated_peer
from core.sandbox_docker_signer import (
    Ed25519SigningHandle,
    SignedDockerObservation,
    sign_authenticated_docker_observation,
)
from core.sandbox_lifecycle_store import SandboxLifecycleStore


class DockerObserverKeyProvider(Protocol):
    """Protected host/HSM adapter; implementations must not export key bytes."""

    def signing_key(self, key_id: str) -> Ed25519SigningHandle:
        """Return a non-exporting signer handle for this provisioned key ID."""


@dataclass(frozen=True, slots=True)
class DockerHostObserverConfig:
    socket_path: str
    expected_peer_uid: int
    expected_peer_gid: int | None
    expected_executable_path: str
    expected_labels: tuple[tuple[str, str], ...]
    expected_image_reference: str
    expected_image_id: str
    timeout_seconds: float = 3.0
    challenge_ttl_seconds: int = 30
    evidence_validity_seconds: int = 20

    def __post_init__(self) -> None:
        if (type(self.socket_path) is not str or not self.socket_path.startswith("/")
                or str(Path(self.socket_path)) != self.socket_path):
            raise ValueError("docker_observer_socket_path_invalid")
        if type(self.expected_peer_uid) is not int or self.expected_peer_uid < 0:
            raise ValueError("docker_observer_peer_uid_invalid")
        if (self.expected_peer_gid is not None
                and (type(self.expected_peer_gid) is not int or self.expected_peer_gid < 0)):
            raise ValueError("docker_observer_peer_gid_invalid")
        if (type(self.expected_executable_path) is not str
                or not self.expected_executable_path.startswith("/")
                or str(Path(self.expected_executable_path)) != self.expected_executable_path):
            raise ValueError("docker_observer_executable_path_invalid")
        if (type(self.expected_labels) is not tuple or not self.expected_labels
                or len(self.expected_labels) > 32
                or any(type(pair) is not tuple or len(pair) != 2
                       or type(pair[0]) is not str
                       or not re.fullmatch(r"[a-z0-9][a-z0-9_.-]{0,127}", pair[0])
                       or type(pair[1]) is not str
                       or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}", pair[1])
                       for pair in self.expected_labels)
                or len({key for key, _ in self.expected_labels}) != len(self.expected_labels)):
            raise ValueError("docker_observer_labels_invalid")
        if (type(self.expected_image_reference) is not str
                or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/:+-]{0,200}@sha256:[a-f0-9]{64}", self.expected_image_reference)):
            raise ValueError("docker_observer_image_reference_not_pinned")
        if type(self.expected_image_id) is not str or not re.fullmatch(r"sha256:[a-f0-9]{64}", self.expected_image_id):
            raise ValueError("docker_observer_image_id_invalid")
        if (type(self.timeout_seconds) not in (int, float) or isinstance(self.timeout_seconds, bool)
                or not 0.1 <= self.timeout_seconds <= 15):
            raise ValueError("docker_observer_timeout_invalid")
        if type(self.challenge_ttl_seconds) is not int or not 1 <= self.challenge_ttl_seconds <= 300:
            raise ValueError("docker_observer_challenge_ttl_invalid")
        if type(self.evidence_validity_seconds) is not int or not 1 <= self.evidence_validity_seconds <= 30:
            raise ValueError("docker_observer_evidence_validity_invalid")


@dataclass(frozen=True, slots=True)
class DockerHostObservationEvidence:
    """Opaque signed evidence plus its challenge; contains no raw Docker payload."""

    challenge: SandboxAttestationChallenge
    signed_observation: SignedDockerObservation
    lifecycle_attempt_id: str
    lifecycle_version: int
    signing_key_id: str


class TrustedDockerHostObserver:
    """Collect one lifecycle-bound Docker observation using a single peer socket."""

    def __init__(
        self,
        *,
        config: DockerHostObserverConfig,
        lifecycle_store: SandboxLifecycleStore,
        challenge_store: SandboxAttestationChallengeStore,
        key_provider: DockerObserverKeyProvider,
    ) -> None:
        if not isinstance(config, DockerHostObserverConfig):
            raise TypeError("docker_observer_config_required")
        if not isinstance(lifecycle_store, SandboxLifecycleStore):
            raise TypeError("trusted_sandbox_lifecycle_store_required")
        if not isinstance(challenge_store, SandboxAttestationChallengeStore):
            raise TypeError("trusted_sandbox_challenge_store_required")
        if Path(lifecycle_store.database_path).resolve() != Path(challenge_store.database_path).resolve():
            raise ValueError("docker_observer_stores_must_share_database")
        if not callable(getattr(key_provider, "signing_key", None)):
            raise TypeError("docker_observer_key_provider_required")
        self._config = config
        self._lifecycle_store = lifecycle_store
        self._challenge_store = challenge_store
        self._key_provider = key_provider

    def collect(self, *, owner_id: str, attempt_id: str) -> DockerHostObservationEvidence:
        """Issue a short-lived challenge, observe the exact lifecycle container, sign it.

        The caller must deliver the returned opaque evidence to the independently
        configured verifier. This method never changes lifecycle state or enables
        workload execution.
        """
        if type(owner_id) is not str or not owner_id.strip() or len(owner_id) > 200:
            raise ValueError("docker_observer_owner_invalid")
        if type(attempt_id) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", attempt_id):
            raise ValueError("docker_observer_attempt_invalid")
        try:
            lifecycle = self._lifecycle_store.get_verified(owner_id=owner_id, attempt_id=attempt_id)
        except (ValueError, RuntimeError):
            raise RuntimeError("docker_observer_lifecycle_unavailable") from None
        record = lifecycle.record
        if (record.state not in {"started", "running"} or record.container_id is None
                or record.process_pid is None or record.process_start_time_ticks is None):
            raise RuntimeError("docker_observer_lifecycle_not_active")
        identity = record.identity
        # The operator's immutable image reference must carry the same digest
        # that the lifecycle contract bound when this attempt was created.
        if not self._config.expected_image_reference.endswith("@sha256:" + identity.image_digest):
            raise RuntimeError("docker_observer_image_pin_lifecycle_mismatch")
        key_id = identity.supervisor.signing_key_id
        try:
            key = self._key_provider.signing_key(key_id)
        except Exception:
            raise RuntimeError("docker_observer_key_unavailable") from None
        if not callable(getattr(key, "sign", None)):
            raise RuntimeError("docker_observer_key_provider_returned_invalid_signer")
        challenge = self._challenge_store.issue(
            manifest_digest=identity.manifest_digest,
            runtime_instance_id=record.container_id,
            process_pid=record.process_pid,
            process_start_time_ticks=record.process_start_time_ticks,
            host_boot_id=identity.supervisor.host_boot_id,
            ttl_seconds=self._config.challenge_ttl_seconds,
        )
        observation = observe_docker_api_over_authenticated_peer(
            socket_path=self._config.socket_path,
            expected_peer_uid=self._config.expected_peer_uid,
            expected_peer_gid=self._config.expected_peer_gid,
            expected_executable_path=self._config.expected_executable_path,
            expected_container_ids=(record.container_id,),
            expected_labels=dict(self._config.expected_labels),
            expected_image_reference=self._config.expected_image_reference,
            expected_image_id=self._config.expected_image_id,
            timeout_seconds=self._config.timeout_seconds,
        )
        try:
            signed = sign_authenticated_docker_observation(
                observation=observation,
                challenge=challenge,
                lifecycle_store=self._lifecycle_store,
                owner_id=owner_id,
                attempt_id=attempt_id,
                signing_key=key,
                validity_seconds=self._config.evidence_validity_seconds,
            )
        except Exception:
            raise RuntimeError("docker_observer_signing_failed") from None
        return DockerHostObservationEvidence(
            challenge=challenge,
            signed_observation=signed,
            lifecycle_attempt_id=attempt_id,
            lifecycle_version=lifecycle.version,
            signing_key_id=key_id,
        )

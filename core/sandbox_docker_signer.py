"""Trusted host-side construction and signing of Docker observation claims.

Private-key custody is external: callers inject an operator-provisioned
Ed25519 key object from a protected host service/HSM. This module never loads,
stores, exports, or provisions private key material.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import time
from typing import Any, Protocol


class Ed25519SigningHandle(Protocol):
    """Non-exporting signing interface; may be backed by a remote host service/HSM."""

    def sign(self, data: bytes) -> bytes:
        """Sign bytes with the provisioned Ed25519 key without exporting it."""

from core.sandbox_attestation_challenges import SandboxAttestationChallenge
from core.sandbox_docker_api import DockerAPIObservation
from core.sandbox_docker_attestation import docker_observation_digest
from core.sandbox_lifecycle_store import SandboxLifecycleStore


@dataclass(frozen=True, slots=True)
class SignedDockerObservation:
    payload: bytes
    signature: bytes
    payload_digest: str


def _peer_claim(peer: Any) -> dict[str, Any]:
    return {
        "pid": peer.pid,
        "uid": peer.uid,
        "gid": peer.gid,
        "start_time_ticks": peer.process_start_time_ticks,
        "host_boot_id": peer.host_boot_id,
        "executable_path": peer.executable_path,
        "executable_sha256": peer.executable_sha256,
        "socket_device": peer.socket_device,
        "socket_inode": peer.socket_inode,
    }


def sign_authenticated_docker_observation(
    *,
    observation: DockerAPIObservation,
    challenge: SandboxAttestationChallenge,
    lifecycle_store: SandboxLifecycleStore,
    owner_id: str,
    attempt_id: str,
    signing_key: Ed25519SigningHandle,
    now_unix: int | None = None,
    validity_seconds: int = 20,
) -> SignedDockerObservation:
    """Derive and sign claims from typed trusted inputs, never arbitrary claim dicts."""
    if not isinstance(observation, DockerAPIObservation):
        raise ValueError("docker_observation_type_invalid")
    if not isinstance(challenge, SandboxAttestationChallenge):
        raise ValueError("docker_observation_challenge_type_invalid")
    if not isinstance(lifecycle_store, SandboxLifecycleStore):
        raise ValueError("trusted_sandbox_lifecycle_store_required")
    if type(owner_id) is not str or not owner_id.strip():
        raise ValueError("docker_observation_owner_invalid")
    if type(attempt_id) is not str or not attempt_id.strip():
        raise ValueError("docker_observation_attempt_invalid")
    if not callable(getattr(signing_key, "sign", None)):
        raise ValueError("operator_provisioned_ed25519_signer_required")
    if type(validity_seconds) is not int or not 1 <= validity_seconds <= 30:
        raise ValueError("docker_observation_validity_invalid")
    now = int(time.time()) if now_unix is None else now_unix
    if type(now) is not int or now < challenge.issued_at_unix or now >= challenge.expires_at_unix:
        raise ValueError("docker_observation_challenge_not_current")

    # The signer itself obtains a transactionally verified owner-scoped snapshot.
    # Callers cannot supply a hand-constructed lifecycle dataclass as authority.
    try:
        lifecycle = lifecycle_store.get_verified(attempt_id=attempt_id, owner_id=owner_id)
    except (ValueError, RuntimeError):
        raise ValueError("docker_observation_lifecycle_not_verified") from None
    record = lifecycle.record
    identity = record.identity
    if record.state not in {"started", "running"}:
        raise ValueError("docker_observation_lifecycle_not_active")
    if record.container_id is None or record.process_pid is None or record.process_start_time_ticks is None:
        raise ValueError("docker_observation_lifecycle_runtime_identity_missing")
    if len(observation.containers) != 1 or observation.containers[0].container_id != record.container_id:
        raise ValueError("docker_observation_container_not_bound_to_lifecycle")
    if not observation.containers[0].running:
        raise ValueError("docker_observation_container_not_running")
    if observation.api_version != "1.41":
        raise ValueError("docker_observation_api_version_unsupported")
    if (challenge.manifest_digest != identity.manifest_digest
            or challenge.runtime_instance_id != record.container_id
            or challenge.process_pid != record.process_pid
            or challenge.process_start_time_ticks != record.process_start_time_ticks
            or challenge.host_boot_id != identity.supervisor.host_boot_id):
        raise ValueError("docker_observation_challenge_lifecycle_mismatch")
    if observation.peer.host_boot_id != identity.supervisor.host_boot_id:
        raise ValueError("docker_observation_peer_host_boot_mismatch")
    expected_paths = (("/version",) + tuple(
        f"/v1.41/containers/{item.container_id}/json"
        for item in sorted(observation.containers, key=lambda value: value.container_id)
    ))
    if (type(observation.response_sha256) is not tuple
            or tuple(path for path, _ in observation.response_sha256) != expected_paths):
        raise ValueError("docker_observation_response_paths_mismatch")
    peer = _peer_claim(observation.peer)
    aggregate = docker_observation_digest(
        peer=peer, api_version=observation.api_version,
        response_sha256=observation.response_sha256,
    )
    claims = {
        "schema_version": 1,
        "nonce": challenge.nonce,
        "manifest_digest": identity.manifest_digest,
        "runtime_instance_id": record.container_id,
        "process_pid": record.process_pid,
        "process_start_time_ticks": record.process_start_time_ticks,
        "host_boot_id": identity.supervisor.host_boot_id,
        "lifecycle_attempt_id": identity.attempt_id,
        "lifecycle_version": lifecycle.version,
        "peer": peer,
        "api_version": observation.api_version,
        "response_sha256": [
            {"path": path, "sha256": digest}
            for path, digest in observation.response_sha256
        ],
        "observation_digest": aggregate,
        "issued_at_unix": now,
        "expires_at_unix": min(now + validity_seconds, challenge.expires_at_unix),
    }
    payload = json.dumps(
        claims, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False,
    ).encode("ascii")
    signature = signing_key.sign(payload)
    return SignedDockerObservation(
        payload=payload, signature=signature,
        payload_digest=hashlib.sha256(payload).hexdigest(),
    )

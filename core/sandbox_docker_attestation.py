"""Challenge-bound signed Docker observation verification.

A verified result proves that the pinned Ed25519 key signed the exact
peer/response/lifecycle claims and that the challenge was consumed once.
It does not prove the host or daemon is uncompromised or observations truthful.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import posixpath
import re
import time
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from core.sandbox_attestation_challenges import SandboxAttestationChallengeStore
from core.sandbox_runtime import SandboxRuntimeError

_DIGEST = re.compile(r"^[a-f0-9]{64}$")
_NONCE = re.compile(r"^[a-f0-9]{64,128}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_PATH = re.compile(r"^/(?:version|v1\.41/containers/[a-f0-9]{64}/json)$")


@dataclass(frozen=True, slots=True)
class VerifiedDockerObservationAttestation:
    nonce: str
    manifest_digest: str
    runtime_instance_id: str
    lifecycle_attempt_id: str
    lifecycle_version: int
    peer_pid: int
    peer_uid: int
    peer_gid: int
    peer_start_time_ticks: int
    peer_host_boot_id: str
    peer_executable_path: str
    peer_executable_sha256: str
    peer_socket_device: int
    peer_socket_inode: int
    api_version: str
    response_sha256: tuple[tuple[str, str], ...]
    observation_digest: str
    issued_at_unix: int
    expires_at_unix: int
    payload_digest: str
    consumption: object


def docker_observation_digest(*, peer: dict[str, Any], api_version: str, response_sha256: tuple[tuple[str, str], ...]) -> str:
    """Canonical digest over the authenticated peer and raw response hashes."""
    if type(peer) is not dict or type(api_version) is not str or type(response_sha256) is not tuple:
        raise SandboxRuntimeError("docker observation digest inputs invalid")
    value = {
        "peer": peer,
        "api_version": api_version,
        "response_sha256": [{"path": path, "sha256": digest} for path, digest in response_sha256],
    }
    try:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")
    except (TypeError, ValueError):
        raise SandboxRuntimeError("docker observation digest inputs not canonicalizable") from None
    if len(encoded) > 64 * 1024:
        raise SandboxRuntimeError("docker observation digest input too large")
    return hashlib.sha256(encoded).hexdigest()


def _canonical(payload: bytes) -> dict[str, Any]:
    if type(payload) is not bytes or not payload or len(payload) > 64 * 1024:
        raise SandboxRuntimeError("docker observation attestation payload size invalid")
    def reject(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result
    try:
        parsed = json.loads(payload.decode("utf-8", errors="strict"), object_pairs_hook=reject)
        canonical = json.dumps(parsed, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise SandboxRuntimeError("docker observation attestation JSON invalid") from None
    if type(parsed) is not dict or canonical != payload:
        raise SandboxRuntimeError("docker observation attestation must be canonical JSON object")
    return parsed


def verify_docker_observation_attestation_once(
    *,
    challenge_store: SandboxAttestationChallengeStore,
    payload: bytes,
    signature: bytes,
    trusted_public_key: bytes,
    expected_nonce: str,
    expected_manifest_digest: str,
    expected_runtime_instance_id: str,
    expected_process_pid: int,
    expected_process_start_time_ticks: int,
    expected_host_boot_id: str,
    expected_lifecycle_attempt_id: str,
    expected_lifecycle_version: int,
    expected_peer_pid: int,
    expected_peer_uid: int,
    expected_peer_gid: int | None,
    expected_peer_start_time_ticks: int,
    expected_peer_executable_path: str,
    expected_peer_executable_sha256: str,
    expected_peer_host_boot_id: str,
    expected_peer_socket_device: int,
    expected_peer_socket_inode: int,
    expected_response_sha256: tuple[tuple[str, str], ...],
    expected_observation_digest: str,
    now_unix: int | None = None,
    max_validity_seconds: int = 30,
) -> VerifiedDockerObservationAttestation:
    """Verify every signed binding before atomically consuming its nonce."""
    if not isinstance(challenge_store, SandboxAttestationChallengeStore):
        raise SandboxRuntimeError("trusted challenge store required")
    if type(signature) is not bytes or len(signature) != 64:
        raise SandboxRuntimeError("docker observation signature size invalid")
    if type(trusted_public_key) is not bytes or len(trusted_public_key) != 32:
        raise SandboxRuntimeError("docker observation public key size invalid")
    if type(expected_nonce) is not str or not _NONCE.fullmatch(expected_nonce):
        raise SandboxRuntimeError("docker observation expected nonce invalid")
    for value in (expected_manifest_digest, expected_peer_executable_sha256, expected_observation_digest):
        if type(value) is not str or not _DIGEST.fullmatch(value):
            raise SandboxRuntimeError("docker observation expected digest invalid")
    if type(expected_runtime_instance_id) is not str or not _ID.fullmatch(expected_runtime_instance_id):
        raise SandboxRuntimeError("docker observation runtime ID invalid")
    if type(expected_lifecycle_attempt_id) is not str or not _ID.fullmatch(expected_lifecycle_attempt_id):
        raise SandboxRuntimeError("docker observation lifecycle attempt invalid")
    for value in (expected_process_pid, expected_peer_pid, expected_peer_uid, expected_peer_socket_device, expected_peer_socket_inode, expected_peer_start_time_ticks):
        if type(value) is not int or value < 0:
            raise SandboxRuntimeError("docker observation expected integer invalid")
    if expected_process_pid == 0 or expected_peer_pid == 0:
        raise SandboxRuntimeError("docker observation process PID invalid")
    if expected_peer_gid is not None and (type(expected_peer_gid) is not int or expected_peer_gid < 0):
        raise SandboxRuntimeError("docker observation expected peer GID invalid")
    if type(expected_process_start_time_ticks) is not int or expected_process_start_time_ticks < 0:
        raise SandboxRuntimeError("docker observation workload start time invalid")
    if type(expected_lifecycle_version) is not int or expected_lifecycle_version < 0:
        raise SandboxRuntimeError("docker observation lifecycle version invalid")
    if type(expected_peer_host_boot_id) is not str or not re.fullmatch(r"[A-Fa-f0-9-]{16,64}", expected_peer_host_boot_id):
        raise SandboxRuntimeError("docker observation peer boot ID invalid")
    if (type(expected_peer_executable_path) is not str
            or not expected_peer_executable_path.startswith("/")
            or posixpath.normpath(expected_peer_executable_path) != expected_peer_executable_path):
        raise SandboxRuntimeError("docker observation peer executable path invalid")
    if type(expected_response_sha256) is not tuple or not 1 <= len(expected_response_sha256) <= 129:
        raise SandboxRuntimeError("docker observation response digest set invalid")
    for path, digest in expected_response_sha256:
        if type(path) is not str or not _PATH.fullmatch(path) or type(digest) is not str or not _DIGEST.fullmatch(digest):
            raise SandboxRuntimeError("docker observation response digest entry invalid")
    if len({path for path, _ in expected_response_sha256}) != len(expected_response_sha256):
        raise SandboxRuntimeError("docker observation response paths duplicated")
    if type(max_validity_seconds) is not int or not 1 <= max_validity_seconds <= 300:
        raise SandboxRuntimeError("docker observation validity bound invalid")
    now = int(time.time()) if now_unix is None else now_unix
    if type(now) is not int or now < 0:
        raise SandboxRuntimeError("docker observation clock invalid")

    claims = _canonical(payload)
    required = {
        "schema_version", "nonce", "manifest_digest", "runtime_instance_id",
        "process_pid", "process_start_time_ticks", "host_boot_id",
        "lifecycle_attempt_id", "lifecycle_version", "peer", "api_version",
        "response_sha256", "observation_digest", "issued_at_unix", "expires_at_unix",
    }
    if set(claims) != required or type(claims.get("schema_version")) is not int or claims["schema_version"] != 1:
        raise SandboxRuntimeError("docker observation attestation schema invalid")
    try:
        Ed25519PublicKey.from_public_bytes(trusted_public_key).verify(signature, payload)
    except (InvalidSignature, ValueError):
        raise SandboxRuntimeError("docker observation signature invalid") from None

    exact = {
        "nonce": expected_nonce,
        "manifest_digest": expected_manifest_digest,
        "runtime_instance_id": expected_runtime_instance_id,
        "process_pid": expected_process_pid,
        "process_start_time_ticks": expected_process_start_time_ticks,
        "host_boot_id": expected_host_boot_id,
        "lifecycle_attempt_id": expected_lifecycle_attempt_id,
        "lifecycle_version": expected_lifecycle_version,
        "api_version": "1.41",
        "observation_digest": expected_observation_digest,
    }
    for key, expected in exact.items():
        if type(claims.get(key)) is not type(expected) or claims[key] != expected:
            raise SandboxRuntimeError("docker observation claim mismatch: " + key)
    peer_fields = {
        "pid", "uid", "gid", "start_time_ticks", "host_boot_id",
        "executable_path", "executable_sha256", "socket_device", "socket_inode",
    }
    peer = claims.get("peer")
    if type(peer) is not dict or set(peer) != peer_fields:
        raise SandboxRuntimeError("docker observation peer claim schema invalid")
    peer_expected = {
        "pid": expected_peer_pid,
        "uid": expected_peer_uid,
        "start_time_ticks": expected_peer_start_time_ticks,
        "host_boot_id": expected_peer_host_boot_id,
        "executable_path": expected_peer_executable_path,
        "executable_sha256": expected_peer_executable_sha256,
        "socket_device": expected_peer_socket_device,
        "socket_inode": expected_peer_socket_inode,
    }
    if expected_peer_gid is not None:
        peer_expected["gid"] = expected_peer_gid
    for key, expected in peer_expected.items():
        if type(peer.get(key)) is not type(expected) or peer[key] != expected:
            raise SandboxRuntimeError("docker observation peer claim mismatch: " + key)
    if type(peer.get("gid")) is not int or peer["gid"] < 0:
        raise SandboxRuntimeError("docker observation peer GID invalid")
    for key in ("pid", "start_time_ticks"):
        if type(peer.get(key)) is not int or peer[key] <= 0:
            raise SandboxRuntimeError("docker observation peer process identity invalid")
    if type(peer.get("socket_device")) is not int or type(peer.get("socket_inode")) is not int:
        raise SandboxRuntimeError("docker observation peer socket identity invalid")
    responses = claims.get("response_sha256")
    if type(responses) is not list:
        raise SandboxRuntimeError("docker observation response claims invalid")
    normalized = []
    for item in responses:
        if type(item) is not dict or set(item) != {"path", "sha256"}:
            raise SandboxRuntimeError("docker observation response entry invalid")
        normalized.append((item["path"], item["sha256"]))
    if tuple(normalized) != expected_response_sha256:
        raise SandboxRuntimeError("docker observation response digest mismatch")
    digest_peer = {key: peer[key] for key in sorted(peer_fields)}
    computed_observation_digest = docker_observation_digest(
        peer=digest_peer, api_version=claims["api_version"],
        response_sha256=tuple(normalized),
    )
    if computed_observation_digest != expected_observation_digest:
        raise SandboxRuntimeError("docker observation aggregate digest mismatch")

    issued, expires = claims.get("issued_at_unix"), claims.get("expires_at_unix")
    if (type(issued) is not int or type(expires) is not int or issued < 0
            or expires <= issued or expires - issued > max_validity_seconds
            or issued > now or expires <= now):
        raise SandboxRuntimeError("docker observation attestation stale or malformed")

    consumed = challenge_store.consume_verified(
        nonce=expected_nonce,
        manifest_digest=expected_manifest_digest,
        runtime_instance_id=expected_runtime_instance_id,
        process_pid=expected_process_pid,
        process_start_time_ticks=expected_process_start_time_ticks,
        host_boot_id=expected_host_boot_id,
        now_unix=now,
    )
    return VerifiedDockerObservationAttestation(
        nonce=expected_nonce, manifest_digest=expected_manifest_digest,
        runtime_instance_id=expected_runtime_instance_id,
        lifecycle_attempt_id=expected_lifecycle_attempt_id,
        lifecycle_version=expected_lifecycle_version,
        peer_pid=peer["pid"], peer_uid=peer["uid"], peer_gid=peer["gid"],
        peer_start_time_ticks=peer["start_time_ticks"],
        peer_host_boot_id=peer["host_boot_id"],
        peer_executable_path=peer["executable_path"],
        peer_executable_sha256=peer["executable_sha256"],
        peer_socket_device=peer["socket_device"], peer_socket_inode=peer["socket_inode"],
        api_version=claims["api_version"], response_sha256=tuple(normalized),
        observation_digest=expected_observation_digest,
        issued_at_unix=issued, expires_at_unix=expires,
        payload_digest=hashlib.sha256(payload).hexdigest(), consumption=consumed,
    )

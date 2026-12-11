"""Verify signed host-verifier attestations; no workload execution is performed.

The verifier public key must be provisioned by the trusted host operator. This
module validates a signed statement and exact caller expectations; it does not
collect host state, manage one-time challenges, or establish key custody.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import time
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from core.sandbox_runtime import SandboxRuntimeError

_MAX_ATTESTATION_BYTES = 64 * 1024
_DIGEST_RE = re.compile(r"^[a-f0-9]{64}$")
_NONCE_RE = re.compile(r"^[a-f0-9]{64,128}$")
_RUNTIME_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_REQUIRED_CONTROLS = frozenset({
    "rootless_runtime",
    "user_namespace",
    "pid_namespace",
    "mount_namespace",
    "ipc_namespace",
    "network_namespace",
    "seccomp_enforced",
    "mandatory_access_control_enforced",
    "cgroup_v2_limits_enforced",
    "network_egress_denied",
    "host_secrets_excluded",
    "runtime_socket_excluded",
    "read_only_root",
    "workspace_mount_policy",
    "process_tree_cleanup",
})


@dataclass(frozen=True, slots=True)
class VerifiedHostAttestation:
    """A signature-verified, expectation-bound host statement.

    The object proves only that the pinned key signed the validated payload.
    It does not independently prove the host verifier's implementation is sound.
    """

    schema_version: int
    verifier_id: str
    verifier_version: str
    nonce: str
    manifest_digest: str
    runtime_instance_id: str
    process_pid: int
    process_start_time_ticks: int
    host_boot_id: str
    issued_at_unix: int
    expires_at_unix: int
    controls: tuple[tuple[str, bool], ...]
    payload_digest: str
    signature_verified: bool = True
    verification_status: str = "signature_verified"


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _canonical_json(payload: bytes) -> tuple[dict[str, Any], bytes]:
    if type(payload) is not bytes or not payload or len(payload) > _MAX_ATTESTATION_BYTES:
        raise SandboxRuntimeError("attestation payload must be 1–65536 bytes")
    try:
        decoded = payload.decode("utf-8", errors="strict")
        parsed = json.loads(decoded, object_pairs_hook=_reject_duplicate_keys)
        canonical = json.dumps(
            parsed, sort_keys=True, separators=(",", ":"),
            ensure_ascii=True, allow_nan=False,
        ).encode("ascii")
    except (UnicodeError, ValueError, TypeError, RecursionError) as exc:
        raise SandboxRuntimeError("attestation payload is not unambiguous canonical JSON") from exc
    if type(parsed) is not dict or canonical != payload:
        raise SandboxRuntimeError("attestation payload must be a canonical JSON object")
    return parsed, canonical


def verify_host_attestation(
    *,
    payload: bytes,
    signature: bytes,
    trusted_public_key: bytes,
    expected_nonce: str,
    expected_manifest_digest: str,
    expected_runtime_instance_id: str,
    expected_process_pid: int,
    expected_process_start_time_ticks: int,
    expected_host_boot_id: str,
    now_unix: int | None = None,
    max_validity_seconds: int = 30,
) -> VerifiedHostAttestation:
    """Verify Ed25519 signature, freshness, exact binding, and required controls.

    The caller must atomically consume expected_nonce in a trusted one-time
    challenge store before accepting the returned attestation. This function
    alone does not prevent replay of a previously valid signed payload.
    """
    if type(signature) is not bytes or len(signature) != 64:
        raise SandboxRuntimeError("attestation signature must be exactly 64 bytes")
    if type(trusted_public_key) is not bytes or len(trusted_public_key) != 32:
        raise SandboxRuntimeError("trusted Ed25519 public key must be exactly 32 bytes")
    if type(expected_nonce) is not str or not _NONCE_RE.fullmatch(expected_nonce):
        raise SandboxRuntimeError("expected nonce is invalid")
    if type(expected_manifest_digest) is not str or not _DIGEST_RE.fullmatch(expected_manifest_digest):
        raise SandboxRuntimeError("expected manifest digest is invalid")
    if type(expected_runtime_instance_id) is not str or not _RUNTIME_ID_RE.fullmatch(expected_runtime_instance_id):
        raise SandboxRuntimeError("expected runtime instance ID is invalid")
    if type(expected_process_pid) is not int or expected_process_pid <= 0:
        raise SandboxRuntimeError("expected process PID is invalid")
    if type(expected_process_start_time_ticks) is not int or expected_process_start_time_ticks < 0:
        raise SandboxRuntimeError("expected process start time is invalid")
    if type(expected_host_boot_id) is not str or not re.fullmatch(r"[A-Fa-f0-9-]{16,64}", expected_host_boot_id):
        raise SandboxRuntimeError("expected host boot ID is invalid")
    if type(max_validity_seconds) is not int or not 1 <= max_validity_seconds <= 300:
        raise SandboxRuntimeError("maximum attestation validity must be between 1 and 300 seconds")
    current_time = int(time.time()) if now_unix is None else now_unix
    if type(current_time) is not int or current_time < 0:
        raise SandboxRuntimeError("current time is invalid")

    parsed, canonical = _canonical_json(payload)
    try:
        Ed25519PublicKey.from_public_bytes(trusted_public_key).verify(signature, canonical)
    except (InvalidSignature, ValueError) as exc:
        raise SandboxRuntimeError("host attestation signature verification failed") from exc

    required_fields = {
        "schema_version", "verifier_id", "verifier_version", "nonce",
        "manifest_digest", "runtime_instance_id", "process_pid",
        "process_start_time_ticks", "host_boot_id", "issued_at_unix",
        "expires_at_unix", "controls",
    }
    if set(parsed) != required_fields:
        raise SandboxRuntimeError("host attestation fields do not match the required schema")
    if parsed["schema_version"] != 1 or type(parsed["schema_version"]) is not int:
        raise SandboxRuntimeError("unsupported host attestation schema")
    for field, maximum in (("verifier_id", 128), ("verifier_version", 80)):
        value = parsed[field]
        if type(value) is not str or not value or len(value) > maximum:
            raise SandboxRuntimeError("host verifier identity is invalid")
    if parsed["nonce"] != expected_nonce:
        raise SandboxRuntimeError("host attestation nonce does not match the outstanding challenge")
    if parsed["manifest_digest"] != expected_manifest_digest:
        raise SandboxRuntimeError("host attestation manifest digest does not match")
    if parsed["runtime_instance_id"] != expected_runtime_instance_id:
        raise SandboxRuntimeError("host attestation runtime identity does not match")
    if parsed["process_pid"] != expected_process_pid or type(parsed["process_pid"]) is not int:
        raise SandboxRuntimeError("host attestation process PID does not match")
    if parsed["process_start_time_ticks"] != expected_process_start_time_ticks or type(parsed["process_start_time_ticks"]) is not int:
        raise SandboxRuntimeError("host attestation process start identity does not match")
    if parsed["host_boot_id"] != expected_host_boot_id:
        raise SandboxRuntimeError("host attestation host boot identity does not match")

    issued = parsed["issued_at_unix"]
    expires = parsed["expires_at_unix"]
    if type(issued) is not int or type(expires) is not int or issued < 0 or expires <= issued:
        raise SandboxRuntimeError("host attestation validity interval is malformed")
    if expires - issued > max_validity_seconds or issued > current_time or expires <= current_time:
        raise SandboxRuntimeError("host attestation is stale or outside its permitted validity interval")

    controls = parsed["controls"]
    if type(controls) is not dict or set(controls) != _REQUIRED_CONTROLS:
        raise SandboxRuntimeError("host attestation control set is incomplete or contains unknown controls")
    if any(type(value) is not bool for value in controls.values()):
        raise SandboxRuntimeError("host attestation controls must be boolean")
    if not all(controls.values()):
        raise SandboxRuntimeError("host attestation reports one or more required controls as unenforced")

    return VerifiedHostAttestation(
        schema_version=1,
        verifier_id=parsed["verifier_id"],
        verifier_version=parsed["verifier_version"],
        nonce=parsed["nonce"],
        manifest_digest=parsed["manifest_digest"],
        runtime_instance_id=parsed["runtime_instance_id"],
        process_pid=parsed["process_pid"],
        process_start_time_ticks=parsed["process_start_time_ticks"],
        host_boot_id=parsed["host_boot_id"],
        issued_at_unix=issued,
        expires_at_unix=expires,
        controls=tuple(sorted(controls.items())),
        payload_digest=hashlib.sha256(canonical).hexdigest(),
    )

@dataclass(frozen=True, slots=True)
class ConsumedHostAttestation:
    """Signature-verified host statement whose challenge was atomically consumed."""

    attestation: VerifiedHostAttestation
    consumption: object


def verify_host_attestation_once(
    *,
    challenge_store: object,
    payload: bytes,
    signature: bytes,
    trusted_public_key: bytes,
    expected_nonce: str,
    expected_manifest_digest: str,
    expected_runtime_instance_id: str,
    expected_process_pid: int,
    expected_process_start_time_ticks: int,
    expected_host_boot_id: str,
    now_unix: int | None = None,
    max_validity_seconds: int = 30,
) -> ConsumedHostAttestation:
    """Verify signature and expectations, then atomically consume the nonce.

    A failed signature or claim check never consumes the challenge. A successful
    verification is returned only if durable single-use consumption also succeeds.
    """
    from core.sandbox_attestation_challenges import SandboxAttestationChallengeStore

    if not isinstance(challenge_store, SandboxAttestationChallengeStore):
        raise SandboxRuntimeError("a trusted sandbox attestation challenge store is required")
    verified = verify_host_attestation(
        payload=payload,
        signature=signature,
        trusted_public_key=trusted_public_key,
        expected_nonce=expected_nonce,
        expected_manifest_digest=expected_manifest_digest,
        expected_runtime_instance_id=expected_runtime_instance_id,
        expected_process_pid=expected_process_pid,
        expected_process_start_time_ticks=expected_process_start_time_ticks,
        expected_host_boot_id=expected_host_boot_id,
        now_unix=now_unix,
        max_validity_seconds=max_validity_seconds,
    )
    consumed = challenge_store.consume_verified(
        nonce=verified.nonce,
        manifest_digest=verified.manifest_digest,
        runtime_instance_id=verified.runtime_instance_id,
        process_pid=verified.process_pid,
        process_start_time_ticks=verified.process_start_time_ticks,
        host_boot_id=verified.host_boot_id,
        now_unix=now_unix,
    )
    return ConsumedHostAttestation(attestation=verified, consumption=consumed)

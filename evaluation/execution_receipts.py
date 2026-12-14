"""Canonical Ed25519-verified runner receipt contract.

This verifier authenticates the exact signed payload against an operator-pinned
public key and caller-supplied challenge identity. It does not attest that the
runner's observations are truthful or that a sandbox was actually isolated.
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

_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_DIGEST = re.compile(r"^[a-f0-9]{64}$")
_NONCE = re.compile(r"^[a-f0-9]{64}$")
_MAX_PAYLOAD_BYTES = 32 * 1024
_MAX_CLOCK_SKEW_SECONDS = 300
_ALLOWED_STATUSES = frozenset({"succeeded", "failed", "cancelled", "timed_out"})
_SCHEMA = "yuki.verified-execution-receipt.v1"
_FIELDS = frozenset({
    "schema", "nonce", "owner_id", "experiment_id", "evaluation_run_id",
    "candidate_id", "candidate_digest", "benchmark_id", "benchmark_version",
    "benchmark_digest", "runner_id", "runner_version", "runtime_instance_id",
    "started_at_unix", "key_id", "runner_config_digest", "manifest_digest",
    "output_digest", "metrics_digest", "completed_at_unix", "status",
})


@dataclass(frozen=True, slots=True)
class VerifiedExecutionReceipt:
    nonce: str
    owner_id: str
    experiment_id: str
    evaluation_run_id: str
    candidate_id: str
    candidate_digest: str
    benchmark_id: str
    benchmark_version: int
    benchmark_digest: str
    runner_id: str
    runner_version: str
    runtime_instance_id: str
    started_at_unix: int
    key_id: str
    runner_config_digest: str
    manifest_digest: str
    output_digest: str
    metrics_digest: str
    completed_at_unix: int
    status: str
    payload_digest: str
    signature_verified: bool
    verification_status: str


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("execution receipt contains duplicate JSON keys")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ValueError("execution receipt contains a non-standard JSON constant")


def _identifier(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"execution receipt {field} is invalid")
    return value


def _digest(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ValueError(f"execution receipt {field} is invalid")
    return value


def verify_execution_receipt(
    *,
    payload: bytes,
    signature: bytes,
    trusted_public_key: bytes,
    expected_key_id: str,
    expected_nonce: str,
    expected_owner_id: str,
    expected_experiment_id: str,
    expected_evaluation_run_id: str,
    expected_candidate_id: str,
    expected_candidate_digest: str,
    expected_benchmark_id: str,
    expected_benchmark_version: int,
    expected_benchmark_digest: str,
    expected_runner_id: str,
    expected_runner_config_digest: str,
    expected_manifest_digest: str,
    now_unix: int | None = None,
) -> VerifiedExecutionReceipt:
    """Verify canonical receipt bytes and bind every field to the issued challenge.

    The signed JSON schema is intentionally exact and rejects unknown fields,
    duplicate keys, non-finite numbers, non-canonical encodings and identity
    mismatches. The caller must authenticate the runner transport separately.
    """
    if type(payload) is not bytes or not 1 <= len(payload) <= _MAX_PAYLOAD_BYTES:
        raise ValueError("execution receipt payload must be bounded bytes")
    if type(signature) is not bytes or len(signature) != 64:
        raise ValueError("execution receipt signature must be 64-byte Ed25519 data")
    if type(trusted_public_key) is not bytes or len(trusted_public_key) != 32:
        raise ValueError("trusted Ed25519 public key must be exactly 32 bytes")
    if not _NONCE.fullmatch(expected_nonce) if isinstance(expected_nonce, str) else True:
        raise ValueError("expected execution receipt nonce is invalid")
    expected = {
        "key_id": _identifier(expected_key_id, "key_id"),
        "owner_id": _identifier(expected_owner_id, "owner_id"),
        "experiment_id": _identifier(expected_experiment_id, "experiment_id"),
        "evaluation_run_id": _identifier(expected_evaluation_run_id, "evaluation_run_id"),
        "candidate_id": _identifier(expected_candidate_id, "candidate_id"),
        "candidate_digest": _digest(expected_candidate_digest, "candidate_digest"),
        "benchmark_id": _identifier(expected_benchmark_id, "benchmark_id"),
        "benchmark_version": expected_benchmark_version,
        "benchmark_digest": _digest(expected_benchmark_digest, "benchmark_digest"),
        "runner_id": _identifier(expected_runner_id, "runner_id"),
        "runner_config_digest": _digest(expected_runner_config_digest, "runner_config_digest"),
        "manifest_digest": _digest(expected_manifest_digest, "manifest_digest"),
    }
    if type(expected_benchmark_version) is not int or expected_benchmark_version < 1:
        raise ValueError("expected benchmark_version must be a positive integer")
    now = int(time.time()) if now_unix is None else now_unix
    if type(now) is not int or now < 0:
        raise ValueError("receipt verification time is invalid")

    def parse_payload() -> dict[str, Any]:
        try:
            value = json.loads(
                payload.decode("utf-8"),
                object_pairs_hook=_unique_object,
                parse_constant=_reject_constant,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
            raise ValueError("execution receipt payload is invalid JSON") from exc
        if not isinstance(value, dict) or set(value) != _FIELDS:
            raise ValueError("execution receipt payload schema is invalid")
        try:
            canonical = json.dumps(
                value, ensure_ascii=True, sort_keys=True,
                separators=(",", ":"), allow_nan=False,
            ).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise ValueError("execution receipt payload is not canonical JSON") from exc
        if canonical != payload:
            raise ValueError("execution receipt payload is not canonical JSON")
        return value

    value = parse_payload()
    if value.get("schema") != _SCHEMA:
        raise ValueError("execution receipt schema version is unsupported")
    if value.get("nonce") != expected_nonce:
        raise ValueError("execution receipt nonce does not match the challenge")

    for field, expected_value in expected.items():
        actual = value.get(field)
        if actual != expected_value or (field == "benchmark_version" and type(actual) is not int):
            raise ValueError(f"execution receipt {field} does not match the challenge")

    for field in ("output_digest", "metrics_digest"):
        _digest(value.get(field), field)
    for field in ("runner_version", "runtime_instance_id"):
        _identifier(value.get(field), field)
    for field in ("started_at_unix", "completed_at_unix"):
        number = value.get(field)
        if type(number) is not int or number < 0:
            raise ValueError(f"execution receipt {field} is invalid")
    if value["completed_at_unix"] < value["started_at_unix"]:
        raise ValueError("execution receipt timestamps are out of order")
    if value["started_at_unix"] > now + _MAX_CLOCK_SKEW_SECONDS:
        raise ValueError("execution receipt start time is too far in the future")
    if value["completed_at_unix"] > now + _MAX_CLOCK_SKEW_SECONDS:
        raise ValueError("execution receipt completion time is too far in the future")
    if value.get("status") not in _ALLOWED_STATUSES:
        raise ValueError("execution receipt status is unsupported")

    try:
        Ed25519PublicKey.from_public_bytes(trusted_public_key).verify(signature, payload)
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise ValueError("execution receipt signature verification failed") from exc

    return VerifiedExecutionReceipt(
        nonce=value["nonce"], owner_id=value["owner_id"],
        experiment_id=value["experiment_id"], evaluation_run_id=value["evaluation_run_id"],
        candidate_id=value["candidate_id"], candidate_digest=value["candidate_digest"],
        benchmark_id=value["benchmark_id"], benchmark_version=value["benchmark_version"],
        benchmark_digest=value["benchmark_digest"], runner_id=value["runner_id"],
        runner_version=value["runner_version"], runtime_instance_id=value["runtime_instance_id"],
        started_at_unix=value["started_at_unix"], key_id=value["key_id"],
        runner_config_digest=value["runner_config_digest"], manifest_digest=value["manifest_digest"],
        output_digest=value["output_digest"], metrics_digest=value["metrics_digest"],
        completed_at_unix=value["completed_at_unix"], status=value["status"],
        payload_digest=hashlib.sha256(payload).hexdigest(),
        signature_verified=True, verification_status="signature_verified",
    )

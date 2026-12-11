"""Verify host-signed execution receipts for research experiments.

This module verifies claims from a host-controlled runner using a public key
pinned by the host operator. It does not launch workloads, establish key
custody, consume the one-time nonce, or prove the runner's measurements are
truthful. Callers must consume the nonce in a durable single-use ledger before
accepting a receipt and must keep execution disabled without a trusted runner.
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

_MAX_RECEIPT_BYTES = 64 * 1024
_DIGEST = re.compile(r"^[a-f0-9]{64}$")
_NONCE = re.compile(r"^[a-f0-9]{64,128}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_REQUIRED_FIELDS = frozenset({
    "schema_version", "key_id", "nonce", "owner_id", "experiment_id", "evaluation_run_id",
    "candidate_id", "candidate_digest", "benchmark_id", "benchmark_version",
    "benchmark_digest", "runner_id", "runner_version", "runner_config_digest",
    "manifest_digest", "runtime_instance_id", "status", "started_at_unix",
    "completed_at_unix", "output_digest", "metrics_digest",
})


@dataclass(frozen=True, slots=True)
class VerifiedExecutionReceipt:
    """A signed, expectation-bound receipt; not independent proof of execution."""

    key_id: str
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
    runner_config_digest: str
    manifest_digest: str
    runtime_instance_id: str
    status: str
    started_at_unix: int
    completed_at_unix: int
    output_digest: str
    metrics_digest: str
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
    max_receipt_age_seconds: int = 300,
    max_execution_seconds: int = 3600,
) -> VerifiedExecutionReceipt:
    """Verify Ed25519 signature, freshness, and every caller-supplied binding.

    The caller must atomically consume expected_nonce in a durable one-time
    ledger after verification and before persisting/accepting this receipt.
    Only status='succeeded' is eligible to satisfy an evaluated experiment.
    """
    if type(payload) is not bytes or not payload or len(payload) > _MAX_RECEIPT_BYTES:
        raise SandboxRuntimeError("execution receipt payload must be 1–65536 bytes")
    if type(signature) is not bytes or len(signature) != 64:
        raise SandboxRuntimeError("execution receipt signature must be exactly 64 bytes")
    if type(trusted_public_key) is not bytes or len(trusted_public_key) != 32:
        raise SandboxRuntimeError("trusted runner Ed25519 public key must be exactly 32 bytes")
    if type(expected_key_id) is not str or not _IDENTIFIER.fullmatch(expected_key_id):
        raise SandboxRuntimeError("trusted runner key identity is invalid")
    if type(expected_nonce) is not str or not _NONCE.fullmatch(expected_nonce):
        raise SandboxRuntimeError("expected execution nonce is invalid")
    if type(max_receipt_age_seconds) is not int or not 1 <= max_receipt_age_seconds <= 3600:
        raise SandboxRuntimeError("maximum receipt age is outside permitted bounds")
    if type(max_execution_seconds) is not int or not 1 <= max_execution_seconds <= 86400:
        raise SandboxRuntimeError("maximum execution duration is outside permitted bounds")
    now = int(time.time()) if now_unix is None else now_unix
    if type(now) is not int or now < 0:
        raise SandboxRuntimeError("receipt verification time is invalid")

    try:
        parsed = json.loads(payload.decode("utf-8", errors="strict"),
                            object_pairs_hook=_reject_duplicate_keys)
        canonical = json.dumps(parsed, sort_keys=True, separators=(",", ":"),
                               ensure_ascii=True, allow_nan=False).encode("ascii")
    except (UnicodeError, ValueError, TypeError, RecursionError) as exc:
        raise SandboxRuntimeError("execution receipt is not unambiguous JSON") from exc
    if type(parsed) is not dict or canonical != payload or set(parsed) != _REQUIRED_FIELDS:
        raise SandboxRuntimeError("execution receipt is not canonical or does not match the exact schema")
    try:
        Ed25519PublicKey.from_public_bytes(trusted_public_key).verify(signature, canonical)
    except (InvalidSignature, ValueError) as exc:
        raise SandboxRuntimeError("execution receipt signature verification failed") from exc

    if parsed["schema_version"] != 2 or type(parsed["schema_version"]) is not int:
        raise SandboxRuntimeError("unsupported execution receipt schema")
    expected = {
        "key_id": expected_key_id,
        "nonce": expected_nonce,
        "owner_id": expected_owner_id,
        "experiment_id": expected_experiment_id,
        "evaluation_run_id": expected_evaluation_run_id,
        "candidate_id": expected_candidate_id,
        "candidate_digest": expected_candidate_digest,
        "benchmark_id": expected_benchmark_id,
        "benchmark_version": expected_benchmark_version,
        "benchmark_digest": expected_benchmark_digest,
        "runner_id": expected_runner_id,
        "runner_config_digest": expected_runner_config_digest,
        "manifest_digest": expected_manifest_digest,
    }
    for field, value in expected.items():
        if parsed.get(field) != value or type(parsed.get(field)) is not type(value):
            raise SandboxRuntimeError(f"execution receipt {field} does not match the trusted experiment contract")

    for field in ("owner_id", "experiment_id", "candidate_id", "benchmark_id",
                  "runner_id", "runtime_instance_id", "evaluation_run_id"):
        value = parsed[field]
        if type(value) is not str or not _IDENTIFIER.fullmatch(value):
            raise SandboxRuntimeError(f"execution receipt {field} is invalid")
    for field in ("key_id", "runner_version"):
        value = parsed[field]
        if type(value) is not str or not value or len(value) > 128:
            raise SandboxRuntimeError(f"execution receipt {field} is invalid")
    for field in ("candidate_digest", "benchmark_digest", "runner_config_digest",
                  "manifest_digest", "output_digest", "metrics_digest"):
        if type(parsed[field]) is not str or not _DIGEST.fullmatch(parsed[field]):
            raise SandboxRuntimeError(f"execution receipt {field} must be a lowercase SHA-256 digest")
    if type(parsed["benchmark_version"]) is not int or parsed["benchmark_version"] < 1:
        raise SandboxRuntimeError("execution receipt benchmark version is invalid")
    if type(parsed["status"]) is not str or parsed["status"] not in {"succeeded", "failed", "cancelled", "timed_out"}:
        raise SandboxRuntimeError("execution receipt status is invalid")

    started, completed = parsed["started_at_unix"], parsed["completed_at_unix"]
    if type(started) is not int or type(completed) is not int or started < 0 or completed < started:
        raise SandboxRuntimeError("execution receipt timestamps are invalid")
    if completed > now or now - completed > max_receipt_age_seconds:
        raise SandboxRuntimeError("execution receipt is stale or from the future")
    if completed - started > max_execution_seconds:
        raise SandboxRuntimeError("execution receipt exceeds the permitted execution duration")

    return VerifiedExecutionReceipt(
        key_id=parsed["key_id"], nonce=parsed["nonce"], owner_id=parsed["owner_id"],
        experiment_id=parsed["experiment_id"], evaluation_run_id=parsed["evaluation_run_id"],
        candidate_id=parsed["candidate_id"],
        candidate_digest=parsed["candidate_digest"], benchmark_id=parsed["benchmark_id"],
        benchmark_version=parsed["benchmark_version"], benchmark_digest=parsed["benchmark_digest"],
        runner_id=parsed["runner_id"], runner_version=parsed["runner_version"],
        runner_config_digest=parsed["runner_config_digest"], manifest_digest=parsed["manifest_digest"],
        runtime_instance_id=parsed["runtime_instance_id"], status=parsed["status"],
        started_at_unix=started, completed_at_unix=completed,
        output_digest=parsed["output_digest"], metrics_digest=parsed["metrics_digest"],
        payload_digest=hashlib.sha256(canonical).hexdigest(),
    )

"""Dedicated authenticated ingress for research-runner execution receipts.

This trust domain is deliberately separate from Docker observer evidence.
The HTTPS adapter must construct AuthenticatedResearchRunnerPeer only after
mTLS chain, client-auth EKU, SPIFFE SAN, and revocation validation.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Protocol

from evaluation.execution_receipt_store import ExecutionReceiptStore, StoredExecutionReceipt
from core.sandbox_runtime import SandboxRuntimeError

_MAX_ENVELOPE_BYTES = 96 * 1024
_MAX_SIGNED_PAYLOAD_BYTES = 64 * 1024
_HEX64 = re.compile(r"^[a-f0-9]{64}$")
_RUNNER_SPIFFE = re.compile(r"^spiffe://[A-Za-z0-9._-]{1,128}/yuki/research-runner/[A-Za-z0-9_.:-]{1,128}$")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")


@dataclass(frozen=True, slots=True)
class AuthenticatedResearchRunnerPeer:
    """Certificate-derived runner identity; never deserialize from HTTP input."""
    certificate_sha256: str
    spiffe_id: str

    def __post_init__(self) -> None:
        if type(self.certificate_sha256) is not str or not _HEX64.fullmatch(self.certificate_sha256):
            raise ValueError("research_runner_certificate_fingerprint_invalid")
        if type(self.spiffe_id) is not str or not _RUNNER_SPIFFE.fullmatch(self.spiffe_id):
            raise ValueError("research_runner_spiffe_identity_invalid")


@dataclass(frozen=True, slots=True)
class AuthorizedResearchRunner:
    owner_id: str
    runner_id: str
    key_id: str


class ResearchRunnerIdentityRegistry(Protocol):
    def authorize(self, *, certificate_sha256: str, spiffe_id: str) -> AuthorizedResearchRunner:
        """Return an active operator-provisioned mapping or raise PermissionError."""


class AuthenticatedResearchReceiptIngress:
    """Authenticate a runner peer, resolve its one-time challenge, and verify bytes."""

    def __init__(self, *, identities: ResearchRunnerIdentityRegistry, receipts: ExecutionReceiptStore):
        if not callable(getattr(identities, "authorize", None)):
            raise TypeError("research_runner_identity_registry_required")
        if not isinstance(receipts, ExecutionReceiptStore):
            raise TypeError("execution_receipt_store_required")
        self._identities = identities
        self._receipts = receipts

    @staticmethod
    def _decode(raw: bytes) -> tuple[str, bytes, bytes]:
        if type(raw) is not bytes or not 1 <= len(raw) <= _MAX_ENVELOPE_BYTES:
            raise ValueError("research_receipt_envelope_size_invalid")
        try:
            value = json.loads(raw.decode("ascii"), object_pairs_hook=AuthenticatedResearchReceiptIngress._unique)
            canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")
        except (UnicodeError, ValueError, TypeError, RecursionError):
            raise ValueError("research_receipt_envelope_invalid") from None
        if (type(value) is not dict or canonical != raw
                or set(value) != {"schema_version", "nonce", "payload", "signature"}
                or type(value["schema_version"]) is not int or value["schema_version"] != 1):
            raise ValueError("research_receipt_envelope_schema_invalid")
        nonce = value["nonce"]
        if type(nonce) is not str or not _HEX64.fullmatch(nonce):
            raise ValueError("research_receipt_nonce_invalid")
        try:
            payload = base64.b64decode(value["payload"], validate=True)
            signature = base64.b64decode(value["signature"], validate=True)
        except (TypeError, ValueError):
            raise ValueError("research_receipt_encoding_invalid") from None
        if not 1 <= len(payload) <= _MAX_SIGNED_PAYLOAD_BYTES or len(signature) != 64:
            raise ValueError("research_receipt_payload_or_signature_size_invalid")
        return nonce, payload, signature

    @staticmethod
    def _unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate_json_key")
            result[key] = value
        return result

    def receive(
        self, *, authenticated_peer: AuthenticatedResearchRunnerPeer, envelope: bytes,
    ) -> StoredExecutionReceipt:
        if not isinstance(authenticated_peer, AuthenticatedResearchRunnerPeer):
            raise PermissionError("research_runner_mtls_identity_required")
        authorized = self._identities.authorize(
            certificate_sha256=authenticated_peer.certificate_sha256,
            spiffe_id=authenticated_peer.spiffe_id,
        )
        if not isinstance(authorized, AuthorizedResearchRunner):
            raise PermissionError("research_runner_identity_mapping_invalid")
        for value, field in ((authorized.owner_id, "owner_id"), (authorized.runner_id, "runner_id"), (authorized.key_id, "key_id")):
            if type(value) is not str or not _ID.fullmatch(value):
                raise PermissionError("research_runner_" + field + "_mapping_invalid")
        nonce, payload, signature = self._decode(envelope)
        challenge = self._receipts.get_challenge(nonce=nonce)
        if (challenge.owner_id, challenge.runner_id, challenge.key_id) != (
            authorized.owner_id, authorized.runner_id, authorized.key_id,
        ):
            raise PermissionError("research_runner_challenge_scope_mismatch")
        return self._receipts.verify_and_record(
            payload=payload, signature=signature,
            expected_key_id=challenge.key_id, expected_nonce=challenge.nonce,
            expected_owner_id=challenge.owner_id, expected_experiment_id=challenge.experiment_id,
            expected_evaluation_run_id=challenge.evaluation_run_id,
            expected_candidate_id=challenge.candidate_id,
            expected_candidate_digest=challenge.candidate_digest,
            expected_benchmark_id=challenge.benchmark_id,
            expected_benchmark_version=challenge.benchmark_version,
            expected_benchmark_digest=challenge.benchmark_digest,
            expected_runner_id=challenge.runner_id,
            expected_runner_config_digest=challenge.runner_config_digest,
            expected_manifest_digest=challenge.manifest_digest,
        )


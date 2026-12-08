"""Signed, host-supervisor attestation for recovery sandbox termination."""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Mapping


@dataclass(frozen=True)
class VerifiedSandboxTermination:
    worker_host_id: str
    lease_token_sha256: str
    run_id: str
    evidence_ref: str
    observed_at: str
    receipt_sha256: str


class RecoverySandboxTerminationVerifier:
    """Verifies a receipt signed by a trusted local worker supervisor.

    The supervisor must query its container runtime for the exact lease/run
    labels and sign only after no matching container/process remains.
    """

    def __init__(self, *, worker_host_id: str, signing_keys: Mapping[str, bytes]):
        if not isinstance(worker_host_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", worker_host_id):
            raise ValueError("termination_worker_host_id_invalid")
        if not isinstance(signing_keys, Mapping) or not signing_keys:
            raise ValueError("termination_signing_keys_required")
        checked = {}
        for key_id, key in signing_keys.items():
            if not isinstance(key_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", key_id):
                raise ValueError("termination_key_id_invalid")
            if not isinstance(key, bytes) or len(key) < 32:
                raise ValueError("termination_signing_key_too_short")
            checked[key_id] = key
        self.worker_host_id = worker_host_id
        self._keys = checked

    @staticmethod
    def _canonical(payload):
        return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

    def verify(self, receipt: dict, *, lease_token: str, expected_run_id: str) -> VerifiedSandboxTermination:
        if not isinstance(receipt, dict) or set(receipt) != {"payload", "signature"}:
            raise ValueError("termination_receipt_shape_invalid")
        payload, signature = receipt["payload"], receipt["signature"]
        required = {"version", "algorithm", "key_id", "worker_host_id", "lease_token_sha256",
                    "run_id", "evidence_ref", "observed_at", "no_matching_processes", "no_matching_containers"}
        if not isinstance(payload, dict) or set(payload) != required:
            raise ValueError("termination_receipt_payload_invalid")
        if payload["version"] != 1 or payload["algorithm"] != "HMAC-SHA256":
            raise ValueError("termination_receipt_algorithm_invalid")
        key = self._keys.get(payload["key_id"])
        if key is None or not isinstance(signature, str):
            raise ValueError("termination_receipt_signer_unknown")
        expected_sig = hmac.new(key, self._canonical(payload).encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_sig, signature):
            raise ValueError("termination_receipt_signature_invalid")
        token_hash = hashlib.sha256(lease_token.encode()).hexdigest()
        if payload["worker_host_id"] != self.worker_host_id or payload["lease_token_sha256"] != token_hash:
            raise ValueError("termination_receipt_lease_binding_mismatch")
        if payload["run_id"] != expected_run_id or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", expected_run_id):
            raise ValueError("termination_receipt_run_binding_mismatch")
        if payload["no_matching_processes"] is not True or payload["no_matching_containers"] is not True:
            raise ValueError("termination_not_confirmed")
        evidence_ref = payload["evidence_ref"]
        if not isinstance(evidence_ref, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/#-]{0,299}", evidence_ref):
            raise ValueError("termination_evidence_ref_invalid")
        observed = payload["observed_at"]
        try:
            parsed = datetime.fromisoformat(observed)
        except (TypeError, ValueError):
            raise ValueError("termination_observed_at_invalid") from None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("termination_observed_at_invalid")
        if parsed.astimezone(timezone.utc) > datetime.now(timezone.utc):
            raise ValueError("termination_observed_at_in_future")
        digest = hashlib.sha256(self._canonical(payload).encode()).hexdigest()
        return VerifiedSandboxTermination(
            worker_host_id=self.worker_host_id, lease_token_sha256=token_hash,
            run_id=expected_run_id, evidence_ref=evidence_ref,
            observed_at=parsed.astimezone(timezone.utc).isoformat(), receipt_sha256=digest,
        )

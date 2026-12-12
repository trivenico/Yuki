"""Ed25519 verification for provider-signed MCP execution receipts."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import json
import re
from types import MappingProxyType

from core.approval_recovery import ApprovalRecoveryCandidate

_CLAIMS = frozenset({"provider_id", "account_id", "receipt_id", "execution_id", "call_id", "tool_hash", "payload_hash", "outcome", "issued_at"})
_HEX64 = re.compile(r"^[a-f0-9]{64}$")
_B64URL = re.compile(r"^[A-Za-z0-9_-]{86}$")

def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result

def _canonical(value: dict) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")

class Ed25519MCPProviderReceiptVerifier:
    """Verify provider signatures against host-pinned per-account public keys.

    The JSON receipt contains exactly claims and signature. Signature is unpadded
    base64url Ed25519 over canonical UTF-8 JSON claims. Keys are host-injected.
    """
    def __init__(self, trusted_public_keys: dict[tuple[str, str], bytes], *, replay_guard, clock_skew: timedelta = timedelta(minutes=5), max_age: timedelta = timedelta(hours=24)):
        if not isinstance(trusted_public_keys, dict) or not trusted_public_keys:
            raise ValueError("trusted_provider_receipt_keys_required")
        if not callable(replay_guard):
            raise ValueError("durable_provider_receipt_replay_guard_required")
        if not isinstance(clock_skew, timedelta) or clock_skew < timedelta(0) or clock_skew > timedelta(minutes=15):
            raise ValueError("provider_receipt_clock_skew_invalid")
        if not isinstance(max_age, timedelta) or max_age <= timedelta(0) or max_age > timedelta(days=7):
            raise ValueError("provider_receipt_max_age_invalid")
        normalized = {}
        for identity, key in trusted_public_keys.items():
            if (not isinstance(identity, tuple) or len(identity) != 2
                    or any(not isinstance(item, str) or not item.strip() or len(item) > 256 for item in identity)
                    or not isinstance(key, bytes) or len(key) != 32):
                raise ValueError("trusted_provider_receipt_key_invalid")
            normalized[identity] = bytes(key)
        self._keys = MappingProxyType(normalized)
        self._clock_skew = clock_skew
        self._max_age = max_age
        self._replay_guard = replay_guard

    def __call__(self, candidate: ApprovalRecoveryCandidate, decision: str, receipt: str) -> dict:
        if not isinstance(candidate, ApprovalRecoveryCandidate) or decision not in {"executed", "not_executed"}:
            raise ValueError("provider_receipt_candidate_or_decision_invalid")
        parts = candidate.skill_id.split(":") if isinstance(candidate.skill_id, str) else []
        if (len(parts) != 3 or not _HEX64.fullmatch(parts[1]) or not re.fullmatch(r"[a-f0-9]{32}", parts[2])
                or not isinstance(candidate.execution_id, str) or not _HEX64.fullmatch(candidate.execution_id)
                or not isinstance(candidate.call_id, str) or not isinstance(candidate.payload_hash, str)
                or not _HEX64.fullmatch(candidate.payload_hash)):
            raise ValueError("mcp_recovery_identity_incomplete")
        if not isinstance(receipt, str) or len(receipt.encode("utf-8")) > 16384:
            raise ValueError("provider_receipt_invalid")
        envelope = json.loads(receipt, object_pairs_hook=_unique_object)
        if not isinstance(envelope, dict) or set(envelope) != {"claims", "signature"}:
            raise ValueError("provider_receipt_envelope_invalid")
        claims, signature = envelope["claims"], envelope["signature"]
        if not isinstance(claims, dict) or set(claims) != _CLAIMS:
            raise ValueError("provider_receipt_claims_invalid")
        if any(not isinstance(value, str) or not value or len(value) > 256 for value in claims.values()):
            raise ValueError("provider_receipt_claims_invalid")
        provider_id, account_id = claims["provider_id"], claims["account_id"]
        key = self._keys.get((provider_id, account_id))
        if key is None:
            raise PermissionError("provider_receipt_signing_key_not_trusted")
        scope_digest = hashlib.sha256(json.dumps([provider_id, account_id], separators=(",", ":")).encode("utf-8")).hexdigest()[:32]
        if scope_digest != parts[2]:
            raise PermissionError("provider_receipt_account_scope_mismatch")
        expected = {"execution_id": candidate.execution_id, "call_id": candidate.call_id, "tool_hash": parts[1], "payload_hash": candidate.payload_hash, "outcome": decision}
        if any(claims[field] != value for field, value in expected.items()):
            raise PermissionError("provider_receipt_execution_binding_mismatch")
        try:
            issued_at = datetime.fromisoformat(claims["issued_at"].replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("provider_receipt_timestamp_invalid") from exc
        if issued_at.tzinfo is None:
            raise ValueError("provider_receipt_timestamp_invalid")
        now = datetime.now(timezone.utc)
        normalized_issued_at = issued_at.astimezone(timezone.utc)
        if normalized_issued_at > now + self._clock_skew:
            raise PermissionError("provider_receipt_timestamp_in_future")
        if now - normalized_issued_at > self._max_age:
            raise PermissionError("provider_receipt_expired")
        if not isinstance(signature, str) or not _B64URL.fullmatch(signature):
            raise ValueError("provider_receipt_signature_invalid")
        try:
            raw_signature = base64.urlsafe_b64decode(signature + "==")
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
            Ed25519PublicKey.from_public_bytes(key).verify(raw_signature, _canonical(claims))
        except Exception as exc:
            raise PermissionError("provider_receipt_signature_verification_failed") from exc
        try:
            first_use = self._replay_guard(provider_id, account_id, claims["receipt_id"], candidate.execution_id, candidate.call_id)
        except Exception as exc:
            raise PermissionError("provider_receipt_replay_check_unavailable") from exc
        if first_use is not True:
            raise PermissionError("provider_receipt_replayed")
        return {"provider_id": provider_id, "account_id": account_id, "receipt_id": claims["receipt_id"], "outcome": decision, "verified_at": now.isoformat()}
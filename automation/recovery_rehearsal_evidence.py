"""Verify independently signed, immutably archived recovery rehearsal evidence.

The verifier authenticates evidence provenance and bindings; it cannot prove that
the external rehearsal system was honest or that its environment was truly isolated.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol, runtime_checkable


@runtime_checkable
class ImmutableRehearsalEvidenceArchive(Protocol):
    supports_immutable_retention: bool

    def get(self, *, object_key: str, version_id: str) -> bytes: ...

    def get_retention_until(self, *, object_key: str, version_id: str) -> str | datetime: ...


@dataclass(frozen=True)
class VerifiedRecoveryRehearsalEvidence:
    run_id: str
    review_id: str
    candidate_sequence: int
    candidate_head_hash: str
    assessment_sha256: str
    backup_verification_ref: str
    isolated_environment_ref: str
    evidence_object_key: str
    evidence_version_id: str
    evidence_sha256: str
    signer_key_id: str
    completed_at: str


class RecoveryRehearsalEvidenceVerifier:
    """Verify exact immutable object version, signature, retention, and review binding."""

    _FIELDS = {
        "version", "algorithm", "key_id", "run_id", "review_id",
        "candidate_sequence", "candidate_head_hash", "assessment_sha256",
        "backup_verification_ref", "backup_verification_sha256", "isolated_environment_ref",
        "started_at", "completed_at", "result", "validation_sha256",
    }

    def __init__(self, *, archive: ImmutableRehearsalEvidenceArchive,
                 signing_keys: dict[str, bytes], minimum_retention_days: int = 30):
        if getattr(archive, "supports_immutable_retention", False) is not True:
            raise ValueError("rehearsal_archive_must_enforce_immutable_retention")
        if not callable(getattr(archive, "get", None)) or not callable(
            getattr(archive, "get_retention_until", None)
        ):
            raise TypeError("rehearsal_archive_adapter_invalid")
        if not isinstance(signing_keys, dict) or not signing_keys:
            raise ValueError("rehearsal_signing_keys_required")
        for key_id, key in signing_keys.items():
            if not isinstance(key_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", key_id):
                raise ValueError("rehearsal_key_id_invalid")
            if not isinstance(key, bytes) or len(key) < 32:
                raise ValueError("rehearsal_signing_key_too_short")
        if type(minimum_retention_days) is not int or not 1 <= minimum_retention_days <= 36500:
            raise ValueError("minimum_retention_days_out_of_range")
        self.archive = archive
        self.signing_keys = dict(signing_keys)
        self.minimum_retention_days = minimum_retention_days

    @staticmethod
    def _timestamp(value: object, field: str) -> datetime:
        if not isinstance(value, str):
            raise ValueError(f"{field}_invalid")
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ValueError(f"{field}_invalid") from None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError(f"{field}_must_be_timezone_aware")
        return parsed.astimezone(timezone.utc)

    def verify(self, *, receipt: dict, review: dict, now: datetime | None = None) -> VerifiedRecoveryRehearsalEvidence:
        if not isinstance(receipt, dict) or set(receipt) != {
            "object_key", "version_id", "content_sha256", "retention_until",
        }:
            raise ValueError("rehearsal_receipt_invalid")
        if not isinstance(review, dict):
            raise ValueError("recovery_review_invalid")
        required_review = ("review_id", "candidate_sequence", "candidate_head_hash", "assessment_sha256", "decision")
        if any(field not in review for field in required_review):
            raise ValueError("recovery_review_binding_incomplete")
        if review["decision"] != "approved_for_manual_recovery":
            raise ValueError("recovery_review_not_approved")
        object_key, version_id, digest = receipt["object_key"], receipt["version_id"], receipt["content_sha256"]
        if not isinstance(object_key, str) or not object_key.startswith("yuki/recovery-rehearsals/") or len(object_key) > 1024:
            raise ValueError("rehearsal_object_key_invalid")
        if not isinstance(version_id, str) or not version_id.strip() or len(version_id) > 512:
            raise ValueError("rehearsal_version_id_invalid")
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("rehearsal_digest_invalid")
        receipt_retention = self._timestamp(receipt["retention_until"], "retention_until")
        provider_retention_value = self.archive.get_retention_until(
            object_key=object_key, version_id=version_id,
        )
        if isinstance(provider_retention_value, datetime):
            provider_retention = self._timestamp(provider_retention_value.isoformat(), "provider_retention_until")
        else:
            provider_retention = self._timestamp(provider_retention_value, "provider_retention_until")
        if provider_retention != receipt_retention:
            raise ValueError("rehearsal_retention_receipt_mismatch")
        retention = provider_retention
        current = now or datetime.now(timezone.utc)
        current = self._timestamp(current.isoformat(), "now")
        if (retention - current).total_seconds() < self.minimum_retention_days * 86400:
            raise ValueError("rehearsal_retention_insufficient")
        raw = self.archive.get(object_key=object_key, version_id=version_id)
        if not isinstance(raw, bytes) or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("rehearsal_readback_digest_mismatch")
        try:
            envelope = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("rehearsal_evidence_invalid_json") from None
        if not isinstance(envelope, dict) or set(envelope) != {"payload", "signature"}:
            raise ValueError("rehearsal_evidence_envelope_invalid")
        payload, signature = envelope["payload"], envelope["signature"]
        if not isinstance(payload, dict) or set(payload) != self._FIELDS:
            raise ValueError("rehearsal_evidence_payload_invalid")
        if payload["version"] != 1 or payload["algorithm"] != "HMAC-SHA256":
            raise ValueError("rehearsal_evidence_algorithm_unsupported")
        key_id = payload["key_id"]
        key = self.signing_keys.get(key_id) if isinstance(key_id, str) else None
        if key is None or not isinstance(signature, str):
            raise ValueError("rehearsal_signer_untrusted")
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        expected = hmac.new(key, canonical, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise ValueError("rehearsal_signature_invalid")
        if payload["result"] != "PASS":
            raise ValueError("rehearsal_did_not_pass")
        for field in ("run_id", "review_id", "backup_verification_ref", "isolated_environment_ref"):
            value = payload[field]
            if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/#-]{0,299}", value):
                raise ValueError(f"rehearsal_{field}_invalid")
        if payload["review_id"] != review["review_id"]:
            raise ValueError("rehearsal_review_binding_mismatch")
        if type(payload["candidate_sequence"]) is not int or payload["candidate_sequence"] != review["candidate_sequence"]:
            raise ValueError("rehearsal_candidate_sequence_mismatch")
        for field in ("candidate_head_hash", "assessment_sha256", "backup_verification_sha256", "validation_sha256"):
            if not isinstance(payload[field], str) or not re.fullmatch(r"[a-f0-9]{64}", payload[field]):
                raise ValueError(f"rehearsal_{field}_invalid")
        if payload["candidate_head_hash"] != review["candidate_head_hash"]:
            raise ValueError("rehearsal_candidate_hash_mismatch")
        if payload["assessment_sha256"] != review["assessment_sha256"]:
            raise ValueError("rehearsal_assessment_binding_mismatch")
        started = self._timestamp(payload["started_at"], "started_at")
        completed = self._timestamp(payload["completed_at"], "completed_at")
        if completed < started or completed > current:
            raise ValueError("rehearsal_time_window_invalid")
        return VerifiedRecoveryRehearsalEvidence(
            run_id=payload["run_id"], review_id=payload["review_id"],
            candidate_sequence=payload["candidate_sequence"],
            candidate_head_hash=payload["candidate_head_hash"],
            assessment_sha256=payload["assessment_sha256"],
            backup_verification_ref=payload["backup_verification_ref"],
            isolated_environment_ref=payload["isolated_environment_ref"],
            evidence_object_key=object_key, evidence_version_id=version_id,
            evidence_sha256=digest, signer_key_id=key_id,
            completed_at=completed.isoformat(),
        )

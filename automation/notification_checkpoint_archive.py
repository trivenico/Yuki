"""Provider-neutral immutable archive for signed notification reconciliation checkpoints.

The host supplies an adapter backed by storage with enforceable create-only writes
and retention lock. This module deliberately contains no cloud SDK or credentials.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Protocol, runtime_checkable

from core.proactive_alerts import ProactiveAlertStore


@runtime_checkable
class ImmutableCheckpointArchive(Protocol):
    """Host adapter contract; guarantees must be enforced by the storage provider."""

    supports_immutable_retention: bool

    def put_immutable(
        self, *, object_key: str, content: bytes, retention_until: datetime,
        content_sha256: str, metadata: dict[str, str],
    ) -> dict: ...

    def get(self, *, object_key: str, version_id: str) -> bytes: ...


@dataclass(frozen=True)
class CheckpointArchiveReceipt:
    object_key: str
    version_id: str
    content_sha256: str
    retention_until: str
    archived_at: str
    checkpoint_sequence: int
    checkpoint_head_hash: str
    verification: str = "readback_and_local_prefix_verified"

    def as_dict(self) -> dict:
        return {
            "object_key": self.object_key,
            "version_id": self.version_id,
            "content_sha256": self.content_sha256,
            "retention_until": self.retention_until,
            "archived_at": self.archived_at,
            "checkpoint_sequence": self.checkpoint_sequence,
            "checkpoint_head_hash": self.checkpoint_head_hash,
            "verification": self.verification,
        }


class NotificationReconciliationCheckpointArchiver:
    """Create, read back, and verify immutable signed checkpoints."""

    def __init__(
        self, *, store: ProactiveAlertStore, archive: ImmutableCheckpointArchive,
        signing_key: bytes, key_id: str, retention_days: int = 365,
    ):
        if not isinstance(store, ProactiveAlertStore):
            raise TypeError("checkpoint_archive_store_invalid")
        if not isinstance(signing_key, bytes) or len(signing_key) < 32:
            raise ValueError("checkpoint_signing_key_must_be_at_least_32_bytes")
        if not isinstance(key_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", key_id):
            raise ValueError("checkpoint_key_id_invalid")
        if type(retention_days) is not int or not 1 <= retention_days <= 36500:
            raise ValueError("retention_days_out_of_range")
        if getattr(archive, "supports_immutable_retention", False) is not True:
            raise ValueError("archive_must_enforce_immutable_retention")
        if not callable(getattr(archive, "put_immutable", None)) or not callable(getattr(archive, "get", None)):
            raise TypeError("checkpoint_archive_adapter_invalid")
        self.store, self.archive = store, archive
        self.signing_key, self.key_id = signing_key, key_id
        self.retention_days = retention_days

    def archive_checkpoint(self, *, now: datetime | None = None) -> dict:
        current = now or datetime.now(timezone.utc)
        if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("now_must_be_timezone_aware")
        current = current.astimezone(timezone.utc)
        checkpoint = self.store.create_notification_reconciliation_checkpoint(
            signing_key=self.signing_key, key_id=self.key_id, now=current,
        )
        payload = checkpoint["payload"]
        content = json.dumps(checkpoint, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        digest = hashlib.sha256(content).hexdigest()
        object_key = (
            f"yuki/notification-reconciliation/{self.key_id}/"
            f"{payload['generated_at'].replace(':', '').replace('+00:00', 'Z')}/"
            f"{payload['sequence']}-{payload['head_hash']}.json"
        )
        retention_until = current + timedelta(days=self.retention_days)
        raw_receipt = self.archive.put_immutable(
            object_key=object_key, content=content, retention_until=retention_until,
            content_sha256=digest,
            metadata={"key_id": self.key_id, "sequence": str(payload["sequence"])},
        )
        if not isinstance(raw_receipt, dict) or set(raw_receipt) != {
            "object_key", "version_id", "content_sha256", "retention_until", "archived_at",
        }:
            raise ValueError("archive_receipt_invalid")
        if raw_receipt["object_key"] != object_key or raw_receipt["content_sha256"] != digest:
            raise ValueError("archive_receipt_content_mismatch")
        version_id = raw_receipt["version_id"]
        if not isinstance(version_id, str) or not version_id.strip() or len(version_id) > 512:
            raise ValueError("archive_receipt_version_invalid")
        try:
            returned_retention = datetime.fromisoformat(raw_receipt["retention_until"])
            archived_at = datetime.fromisoformat(raw_receipt["archived_at"])
        except (TypeError, ValueError):
            raise ValueError("archive_receipt_timestamp_invalid") from None
        if returned_retention.tzinfo is None or archived_at.tzinfo is None:
            raise ValueError("archive_receipt_timestamp_invalid")
        if returned_retention.astimezone(timezone.utc) < retention_until:
            raise ValueError("archive_retention_shorter_than_requested")

        readback = self.archive.get(object_key=object_key, version_id=version_id)
        if not isinstance(readback, bytes) or not hashlib.sha256(readback).hexdigest() == digest:
            raise ValueError("archive_readback_digest_mismatch")
        try:
            restored = json.loads(readback.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("archive_readback_invalid_json") from None
        if restored != checkpoint:
            raise ValueError("archive_readback_checkpoint_mismatch")
        verified = self.store.verify_notification_reconciliation_checkpoint_against_store(
            restored, signing_key=self.signing_key,
        )
        if not verified.get("valid"):
            raise ValueError("archive_checkpoint_local_prefix_verification_failed")
        return CheckpointArchiveReceipt(
            object_key=object_key, version_id=version_id, content_sha256=digest,
            retention_until=returned_retention.astimezone(timezone.utc).isoformat(),
            archived_at=archived_at.astimezone(timezone.utc).isoformat(),
            checkpoint_sequence=payload["sequence"], checkpoint_head_hash=payload["head_hash"],
        ).as_dict()

    def verify_archived_checkpoint(self, receipt: dict) -> dict:
        """Verify an exported receipt and the exact immutable object it identifies."""
        required = {
            "object_key", "version_id", "content_sha256", "retention_until",
            "archived_at", "checkpoint_sequence", "checkpoint_head_hash", "verification",
        }
        if not isinstance(receipt, dict) or set(receipt) != required:
            raise ValueError("archive_receipt_invalid")
        object_key = receipt["object_key"]
        version_id = receipt["version_id"]
        digest = receipt["content_sha256"]
        if not isinstance(object_key, str) or not object_key.startswith(
            f"yuki/notification-reconciliation/{self.key_id}/"
        ) or len(object_key) > 1024:
            raise ValueError("archive_receipt_object_key_invalid")
        if not isinstance(version_id, str) or not version_id.strip() or len(version_id) > 512:
            raise ValueError("archive_receipt_version_invalid")
        if not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("archive_receipt_digest_invalid")
        if type(receipt["checkpoint_sequence"]) is not int or receipt["checkpoint_sequence"] < 0:
            raise ValueError("archive_receipt_sequence_invalid")
        if not isinstance(receipt["checkpoint_head_hash"], str) or not re.fullmatch(
            r"[a-f0-9]{64}", receipt["checkpoint_head_hash"]
        ):
            raise ValueError("archive_receipt_head_hash_invalid")
        if receipt["verification"] != "readback_and_local_prefix_verified":
            raise ValueError("archive_receipt_verification_marker_invalid")
        try:
            retention_until = datetime.fromisoformat(receipt["retention_until"])
            archived_at = datetime.fromisoformat(receipt["archived_at"])
        except (TypeError, ValueError):
            raise ValueError("archive_receipt_timestamp_invalid") from None
        if retention_until.tzinfo is None or archived_at.tzinfo is None:
            raise ValueError("archive_receipt_timestamp_invalid")
        readback = self.archive.get(object_key=object_key, version_id=version_id)
        if not isinstance(readback, bytes) or hashlib.sha256(readback).hexdigest() != digest:
            raise ValueError("archive_readback_digest_mismatch")
        try:
            checkpoint = json.loads(readback.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("archive_readback_invalid_json") from None
        if not isinstance(checkpoint, dict) or not isinstance(checkpoint.get("payload"), dict):
            raise ValueError("archive_checkpoint_invalid")
        payload = checkpoint["payload"]
        if payload.get("key_id") != self.key_id:
            raise ValueError("archive_checkpoint_key_id_mismatch")
        if payload.get("sequence") != receipt["checkpoint_sequence"]:
            raise ValueError("archive_receipt_sequence_mismatch")
        if payload.get("head_hash") != receipt["checkpoint_head_hash"]:
            raise ValueError("archive_receipt_head_hash_mismatch")
        verified = self.store.verify_notification_reconciliation_checkpoint_against_store(
            checkpoint, signing_key=self.signing_key,
        )
        if not verified.get("valid"):
            return {
                "valid": False, "signature_verified": verified.get("reason") != "checkpoint_signature_invalid",
                "reason": verified.get("reason", "checkpoint_verification_failed"),
                "object_key": object_key, "checkpoint_sequence": payload.get("sequence"),
                "checkpoint_head_hash": payload.get("head_hash"),
                "local_chain_entries": verified.get("local_chain_entries"),
            }
        return {
            "valid": True, "signature_verified": True, "reason": None, "object_key": object_key,
            "version_id": version_id, "content_sha256": digest,
            "checkpoint_sequence": payload["sequence"],
            "checkpoint_head_hash": payload["head_hash"],
            "local_chain_entries": verified["local_chain_entries"],
            "checkpoint_is_current_head": verified["checkpoint_is_current_head"],
            "retention_until": retention_until.astimezone(timezone.utc).isoformat(),
            "archived_at": archived_at.astimezone(timezone.utc).isoformat(),
        }

    def assess_recovery_candidates(self, receipts: list[dict]) -> dict:
        """Assess bounded archived checkpoints without mutating or restoring local state."""
        if not isinstance(receipts, list) or not 1 <= len(receipts) <= 25:
            raise ValueError("recovery_receipts_must_contain_1_to_25_items")
        assessments = []
        for index, receipt in enumerate(receipts):
            try:
                result = self.verify_archived_checkpoint(receipt)
                assessments.append({
                    "index": index,
                    "valid": result["valid"],
                    "signature_verified": result.get("signature_verified", False),
                    "reason": result.get("reason"),
                    "checkpoint_sequence": result.get("checkpoint_sequence"),
                    "checkpoint_head_hash": result.get("checkpoint_head_hash"),
                    "local_chain_entries": result.get("local_chain_entries"),
                    "checkpoint_is_current_head": result.get("checkpoint_is_current_head", False),
                    "object_key": result.get("object_key"),
                    "version_id": result.get("version_id"),
                    "retention_until": result.get("retention_until"),
                })
            except (KeyError, TypeError, ValueError) as exc:
                assessments.append({
                    "index": index, "valid": False, "signature_verified": False,
                    "reason": str(exc)[:100], "checkpoint_sequence": None,
                })
            except Exception as exc:
                assessments.append({
                    "index": index, "valid": False, "signature_verified": False,
                    "reason": "archive_object_unavailable",
                    "error_class": type(exc).__name__,
                    "checkpoint_sequence": None,
                })
        authenticated = [
            item for item in assessments
            if item["signature_verified"] and isinstance(item.get("checkpoint_sequence"), int)
        ]
        sequence_hashes = {}
        for item in authenticated:
            sequence_hashes.setdefault(item["checkpoint_sequence"], set()).add(
                item.get("checkpoint_head_hash")
            )
        conflicts = sorted(sequence for sequence, hashes in sequence_hashes.items() if len(hashes) > 1)
        if conflicts:
            recommendation = "no_candidate_conflicting_signed_checkpoints"
            candidate = None
        elif not authenticated:
            recommendation = "no_authenticated_recovery_candidate"
            candidate = None
        else:
            candidate = max(
                authenticated,
                key=lambda item: (item["checkpoint_sequence"], item.get("retention_until") or ""),
            )
            if candidate["reason"] == "checkpoint_ahead_of_local_chain":
                recommendation = "candidate_verified_but_local_history_is_missing"
            elif candidate["reason"] in ("checkpoint_chain_prefix_mismatch", "checkpoint_sequence_missing"):
                recommendation = "candidate_verified_but_local_history_diverges"
            elif candidate["valid"]:
                recommendation = (
                    "candidate_matches_current_local_head"
                    if candidate["checkpoint_is_current_head"]
                    else "candidate_matches_historical_local_prefix"
                )
            else:
                recommendation = "candidate_requires_operator_review"
        return {
            "read_only": True,
            "automatic_restore_performed": False,
            "receipts_assessed": len(assessments),
            "authenticated_checkpoints": len(authenticated),
            "conflicting_signed_sequences": conflicts,
            "recommendation": recommendation,
            "candidate": candidate,
            "assessments": assessments,
        }

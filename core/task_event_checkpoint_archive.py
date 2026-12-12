"""Independent signatures and immutable archival for durable task-event anchors.

The host supplies a signer backed by a protected private key, a verifier backed by
an independently provisioned public-key trust store, and an immutable archive.
No private key, cloud SDK, or provider credential is stored in TaskStore.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol, runtime_checkable

from yuki_agent_runtime import TaskStore


@runtime_checkable
class TaskEventCheckpointSigner(Protocol):
    """Private-key signing adapter; key material must live outside the task DB."""

    @property
    def key_id(self) -> str: ...

    def sign(self, payload: bytes) -> bytes: ...


@runtime_checkable
class TaskEventCheckpointVerifier(Protocol):
    """Verifier backed by an independently provisioned trusted public key."""

    def verify(self, *, key_id: str, payload: bytes, signature: bytes) -> bool: ...


@runtime_checkable
class ImmutableTaskEventArchive(Protocol):
    """Provider adapter must enforce retention and deterministic create-only writes."""

    supports_immutable_retention: bool

    def put_immutable(
        self, *, object_key: str, content: bytes, retention_until: datetime,
        content_sha256: str, metadata: dict[str, str],
    ) -> dict[str, str]: ...

    def get(self, *, object_key: str, version_id: str) -> bytes: ...

    def get_retention_metadata(
        self, *, object_key: str, version_id: str,
    ) -> dict[str, Any]: ...


def _canonical(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8", errors="strict")


class TaskEventCheckpointArchiver:
    """Sign, immutably archive, read back, verify, then receipt an event anchor."""

    def __init__(
        self, *, store: TaskStore, signer: TaskEventCheckpointSigner,
        verifier: TaskEventCheckpointVerifier, archive: ImmutableTaskEventArchive,
        retention_days: int = 365,
    ):
        if not isinstance(store, TaskStore):
            raise TypeError("task_event_checkpoint_store_invalid")
        key_id = getattr(signer, "key_id", None)
        if not isinstance(key_id, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", key_id,
        ):
            raise ValueError("task_event_checkpoint_key_id_invalid")
        if not callable(getattr(signer, "sign", None)):
            raise TypeError("task_event_checkpoint_signer_invalid")
        if not callable(getattr(verifier, "verify", None)):
            raise TypeError("task_event_checkpoint_verifier_invalid")
        if getattr(archive, "supports_immutable_retention", False) is not True:
            raise ValueError("task_event_archive_must_enforce_immutable_retention")
        if (not callable(getattr(archive, "put_immutable", None))
                or not callable(getattr(archive, "get", None))
                or not callable(getattr(archive, "get_retention_metadata", None))):
            raise TypeError("task_event_archive_adapter_invalid")
        if type(retention_days) is not int or not 1 <= retention_days <= 36500:
            raise ValueError("task_event_retention_days_out_of_range")
        self.store, self.signer, self.verifier, self.archive = store, signer, verifier, archive
        self.key_id, self.retention_days = key_id, retention_days

    def archive_pending(self, *, limit: int = 100, now: datetime | None = None) -> dict[str, Any]:
        current = now or datetime.now(timezone.utc)
        if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("task_event_archive_now_must_be_timezone_aware")
        current = current.astimezone(timezone.utc)
        claim_token = secrets.token_urlsafe(32)
        items = self.store.claim_task_event_anchors(
            claim_token=claim_token, limit=limit, lease_seconds=300, now=current,
        )
        results = []
        for item in items:
            results.append(self._archive_one(item, current, claim_token))
        return {
            "processed": len(results),
            "archived": sum(result["status"] == "archived" for result in results),
            "failed": sum(result["status"] == "failed" for result in results),
            "results": results,
        }

    def _archive_one(
        self, item: dict[str, Any], current: datetime, claim_token: str,
    ) -> dict[str, Any]:
        sequence = item["event_sequence"]
        payload = {
            "schema_version": 1,
            "key_id": self.key_id,
            "task_id": item["task_id"],
            "event_sequence": sequence,
            "chain_version": item["chain_version"],
            "previous_hash": item["previous_hash"],
            "event_hash": item["event_hash"],
            "created_at": item["created_at"],
            "event": {
                "at": item["at"],
                "name": item["event"],
                "details": item["details"],
            },
        }
        payload_bytes = _canonical(payload)
        try:
            signature = self.signer.sign(payload_bytes)
            if not isinstance(signature, bytes) or not signature:
                raise ValueError("task_event_checkpoint_signature_invalid")
        except Exception as exc:
            try:
                self.store.release_task_event_anchor_claim(
                    event_sequence=sequence, claim_token=claim_token,
                )
            except Exception:
                pass
            return {
                "event_sequence": sequence, "task_id": item["task_id"],
                "status": "failed", "reason": str(exc)[:160],
            }
        envelope = {
            "payload": payload,
            "signature": base64.b64encode(signature).decode("ascii"),
        }
        content = _canonical(envelope)
        digest = hashlib.sha256(content).hexdigest()
        object_key = (
            f"yuki/task-event-checkpoints/{self.key_id}/"
            f"{item['task_id']}/{sequence}-{item['event_hash']}.json"
        )
        retention_until = current + timedelta(days=self.retention_days)
        try:
            raw = self.archive.put_immutable(
                object_key=object_key, content=content, retention_until=retention_until,
                content_sha256=digest,
                metadata={
                    "key_id": self.key_id,
                    "task_id": item["task_id"],
                    "event_sequence": str(sequence),
                    "event_hash": item["event_hash"],
                },
            )
            required = {
                "object_key", "version_id", "content_sha256", "retention_until",
                "archived_at", "write_mode", "retention_enforced", "retention_mode",
            }
            if not isinstance(raw, dict) or set(raw) != required:
                raise ValueError("task_event_archive_receipt_invalid")
            if raw["object_key"] != object_key or raw["content_sha256"] != digest:
                raise ValueError("task_event_archive_receipt_mismatch")
            if (raw["write_mode"] != "create_only" or raw["retention_enforced"] is not True
                    or raw["retention_mode"] != "compliance"):
                raise ValueError("task_event_archive_immutability_not_attested")
            version_id = raw["version_id"]
            if not isinstance(version_id, str) or not version_id.strip() or len(version_id) > 512:
                raise ValueError("task_event_archive_version_invalid")
            try:
                returned_retention = datetime.fromisoformat(raw["retention_until"])
                archived_at = datetime.fromisoformat(raw["archived_at"])
            except (TypeError, ValueError):
                raise ValueError("task_event_archive_receipt_timestamp_invalid") from None
            observed_at = datetime.now(timezone.utc)
            if (returned_retention.tzinfo is None or archived_at.tzinfo is None
                    or returned_retention.astimezone(timezone.utc) < retention_until
                    or archived_at.astimezone(timezone.utc) > observed_at + timedelta(minutes=5)
                    or returned_retention.astimezone(timezone.utc)
                    < archived_at.astimezone(timezone.utc) + timedelta(days=self.retention_days)):
                raise ValueError("task_event_archive_retention_invalid")

            retention_metadata = self.archive.get_retention_metadata(
                object_key=object_key, version_id=version_id,
            )
            self._validate_provider_retention_metadata(
                retention_metadata, object_key=object_key, version_id=version_id,
                minimum_retention=retention_until,
            )
            readback = self.archive.get(object_key=object_key, version_id=version_id)
            if not isinstance(readback, bytes) or hashlib.sha256(readback).hexdigest() != digest:
                raise ValueError("task_event_archive_readback_digest_mismatch")
            restored = json.loads(readback.decode("utf-8"))
            if restored != envelope:
                raise ValueError("task_event_archive_readback_content_mismatch")
            restored_payload = _canonical(restored["payload"])
            restored_signature = base64.b64decode(restored["signature"], validate=True)
            if not self.verifier.verify(
                key_id=self.key_id, payload=restored_payload, signature=restored_signature,
            ):
                raise ValueError("task_event_checkpoint_signature_verification_failed")
            if restored["payload"] != payload:
                raise ValueError("task_event_checkpoint_identity_mismatch")

            receipt = {
                "object_key": object_key,
                "version_id": version_id,
                "content_sha256": digest,
                "key_id": self.key_id,
                "signature": envelope["signature"],
                "retention_until": returned_retention.astimezone(timezone.utc).isoformat(),
                "archived_at": archived_at.astimezone(timezone.utc).isoformat(),
                "write_mode": raw["write_mode"],
                "retention_enforced": raw["retention_enforced"],
                "retention_mode": raw["retention_mode"],
            }
            persisted = self.store.mark_task_event_anchor_archived(
                event_sequence=sequence,
                expected_event_hash=item["event_hash"],
                receipt=receipt,
                claim_token=claim_token,
            )
            return {
                "event_sequence": sequence,
                "task_id": item["task_id"],
                "status": persisted["status"],
                "object_key": object_key,
                "version_id": version_id,
            }
        except Exception as exc:
            try:
                self.store.release_task_event_anchor_claim(
                    event_sequence=sequence, claim_token=claim_token,
                )
            except Exception:
                # The lease expiry is the crash-safe fallback when release itself fails.
                pass
            return {
                "event_sequence": sequence,
                "task_id": item["task_id"],
                "status": "failed",
                "reason": str(exc)[:160],
            }

    @staticmethod
    def _validate_provider_retention_metadata(
        metadata: dict[str, Any], *, object_key: str, version_id: str,
        minimum_retention: datetime,
    ) -> None:
        """Require independent, version-specific provider retention readback."""
        required = {
            "object_key", "version_id", "retention_mode",
            "retention_enforced", "retention_until",
        }
        if not isinstance(metadata, dict) or set(metadata) != required:
            raise ValueError("task_event_archive_provider_retention_metadata_invalid")
        if (metadata["object_key"] != object_key or metadata["version_id"] != version_id
                or metadata["retention_mode"] != "compliance"
                or metadata["retention_enforced"] is not True):
            raise ValueError("task_event_archive_provider_retention_not_compliant")
        try:
            actual_until = datetime.fromisoformat(metadata["retention_until"])
        except (TypeError, ValueError):
            raise ValueError("task_event_archive_provider_retention_timestamp_invalid") from None
        if (actual_until.tzinfo is None or minimum_retention.tzinfo is None
                or actual_until.astimezone(timezone.utc)
                < minimum_retention.astimezone(timezone.utc)):
            raise ValueError("task_event_archive_provider_retention_too_short")

    def verify_receipt(self, receipt: dict[str, Any]) -> dict[str, Any]:
        """Verify an archived object using the external public-key trust adapter."""
        required = {
            "object_key", "version_id", "content_sha256", "key_id",
            "signature", "retention_until", "archived_at",
            "write_mode", "retention_enforced", "retention_mode",
        }
        if not isinstance(receipt, dict) or set(receipt) != required:
            raise ValueError("task_event_archive_receipt_invalid")
        if receipt["key_id"] != self.key_id:
            raise ValueError("task_event_archive_key_id_untrusted")
        if (receipt["write_mode"] != "create_only"
                or receipt["retention_enforced"] is not True
                or receipt["retention_mode"] != "compliance"):
            raise ValueError("task_event_archive_immutability_not_attested")
        object_key, version_id = receipt["object_key"], receipt["version_id"]
        digest = receipt["content_sha256"]
        if (not isinstance(object_key, str) or len(object_key) > 1024
                or not object_key.startswith(
                    f"yuki/task-event-checkpoints/{self.key_id}/"
                )):
            raise ValueError("task_event_archive_object_key_invalid")
        if not isinstance(version_id, str) or not version_id.strip() or len(version_id) > 512:
            raise ValueError("task_event_archive_version_invalid")
        if not isinstance(digest, str) or re.fullmatch(r"[a-f0-9]{64}", digest) is None:
            raise ValueError("task_event_archive_digest_invalid")
        self._validate_provider_retention_metadata(
            self.archive.get_retention_metadata(object_key=object_key, version_id=version_id),
            object_key=object_key, version_id=version_id,
            minimum_retention=datetime.fromisoformat(receipt["retention_until"]),
        )
        content = self.archive.get(object_key=object_key, version_id=version_id)
        if not isinstance(content, bytes) or hashlib.sha256(content).hexdigest() != digest:
            raise ValueError("task_event_archive_readback_digest_mismatch")
        try:
            envelope = json.loads(content.decode("utf-8", errors="strict"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError("task_event_checkpoint_envelope_invalid") from None
        if not isinstance(envelope, dict) or set(envelope) != {"payload", "signature"}:
            raise ValueError("task_event_checkpoint_envelope_invalid")
        payload = envelope["payload"]
        signature_text = envelope["signature"]
        if (not isinstance(signature_text, str) or not signature_text
                or len(signature_text) > 2048 or signature_text != receipt["signature"]):
            raise ValueError("task_event_checkpoint_receipt_identity_mismatch")
        try:
            signature = base64.b64decode(signature_text, validate=True)
        except (ValueError, TypeError):
            raise ValueError("task_event_checkpoint_signature_encoding_invalid") from None
        required_payload = {
            "schema_version", "key_id", "task_id", "event_sequence",
            "chain_version", "previous_hash", "event_hash", "created_at", "event",
        }
        if (not isinstance(payload, dict) or set(payload) != required_payload
                or type(payload.get("schema_version")) is not int
                or payload["schema_version"] != 1):
            raise ValueError("task_event_checkpoint_payload_invalid")
        if payload.get("key_id") != self.key_id:
            raise ValueError("task_event_checkpoint_receipt_identity_mismatch")
        if (type(payload.get("chain_version")) is not int or payload["chain_version"] < 1
                or not isinstance(payload.get("previous_hash"), str)
                or re.fullmatch(r"[a-f0-9]{64}", payload["previous_hash"]) is None
                or not isinstance(payload.get("created_at"), str)
                or not isinstance(payload.get("event"), dict)
                or set(payload["event"]) != {"at", "name", "details"}
                or not isinstance(payload["event"]["at"], str)
                or not isinstance(payload["event"]["name"], str)
                or not isinstance(payload["event"]["details"], dict)):
            raise ValueError("task_event_checkpoint_payload_identity_invalid")
        if (not isinstance(payload.get("task_id"), str) or not payload["task_id"]
                or len(payload["task_id"]) > 256
                or type(payload.get("event_sequence")) is not int or payload["event_sequence"] < 1
                or not isinstance(payload.get("event_hash"), str)
                or re.fullmatch(r"[a-f0-9]{64}", payload["event_hash"]) is None):
            raise ValueError("task_event_checkpoint_payload_identity_invalid")
        try:
            retention_until = datetime.fromisoformat(receipt["retention_until"])
            archived_at = datetime.fromisoformat(receipt["archived_at"])
        except (TypeError, ValueError):
            raise ValueError("task_event_archive_receipt_timestamp_invalid") from None
        if (retention_until.tzinfo is None or archived_at.tzinfo is None
                or retention_until.astimezone(timezone.utc)
                < archived_at.astimezone(timezone.utc) + timedelta(days=self.retention_days)
                or archived_at.astimezone(timezone.utc)
                > datetime.now(timezone.utc) + timedelta(minutes=5)):
            raise ValueError("task_event_archive_receipt_timestamp_invalid")
        if not self.verifier.verify(
            key_id=self.key_id, payload=_canonical(payload), signature=signature,
        ):
            raise ValueError("task_event_checkpoint_signature_verification_failed")
        if not object_key.endswith(
            f"/{payload.get('task_id')}/{payload.get('event_sequence')}-{payload.get('event_hash')}.json"
        ):
            raise ValueError("task_event_checkpoint_object_identity_mismatch")
        return {
            "valid": True,
            "signature_verified": True,
            "task_id": payload["task_id"],
            "event_sequence": payload["event_sequence"],
            "event_hash": payload["event_hash"],
            "object_key": object_key,
            "version_id": version_id,
            "content_sha256": digest,
        }

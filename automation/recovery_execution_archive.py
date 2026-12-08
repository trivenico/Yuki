"""Signed immutable archival for prepared sandbox-recovery evidence.

The host supplies a storage adapter that enforces create-only writes, versioned
reads, and provider-side retention. This module never restores or replays work.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Protocol


class ImmutableRecoveryEvidenceArchive(Protocol):
    supports_immutable_retention: bool

    def put_immutable(self, *, object_key: str, content: bytes, retention_until: datetime,
                      content_sha256: str, metadata: dict[str, str]) -> dict: ...

    def get(self, *, object_key: str, version_id: str) -> bytes: ...

    def get_retention_until(self, *, object_key: str, version_id: str) -> datetime: ...


class ImmutableRecoveryArchiveInventory(Protocol):
    def list_versions(self, *, prefix: str, limit: int, cursor: str | None = None) -> dict: ...


class RecoveryEvidenceArchiver:
    def __init__(self, *, store, archive: ImmutableRecoveryEvidenceArchive,
                 signing_key: bytes, key_id: str, retention_days: int = 365):
        if not callable(getattr(store, "export_prepared_evidence_archive", None)):
            raise TypeError("recovery_evidence_store_invalid")
        if not isinstance(signing_key, bytes) or len(signing_key) < 32:
            raise ValueError("recovery_archive_signing_key_too_short")
        if not isinstance(key_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}", key_id):
            raise ValueError("recovery_archive_key_id_invalid")
        if type(retention_days) is not int or not 1 <= retention_days <= 36500:
            raise ValueError("recovery_archive_retention_days_invalid")
        if getattr(archive, "supports_immutable_retention", False) is not True:
            raise ValueError("recovery_archive_immutable_retention_required")
        for method in ("put_immutable", "get", "get_retention_until"):
            if not callable(getattr(archive, method, None)):
                raise TypeError("recovery_archive_adapter_incomplete")
        self.store, self.archive = store, archive
        self.signing_key, self.key_id = signing_key, key_id
        self.retention_days = retention_days

    @staticmethod
    def _canonical(value) -> bytes:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")

    def archive_prepared_evidence(self, *, limit: int = 100, after: dict | None = None, now: datetime | None = None) -> dict:
        current = now or datetime.now(timezone.utc)
        if not isinstance(current, datetime) or current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("recovery_archive_time_must_be_aware")
        current = current.astimezone(timezone.utc)
        bundle = self.store.export_prepared_evidence_archive(limit=limit, after=after)
        content = self._canonical(bundle)
        digest = hashlib.sha256(content).hexdigest()
        object_key = f"yuki/recovery-execution/{self.key_id}/{digest}.json"
        requested_retention = current + timedelta(days=self.retention_days)
        archived_at_requested = current.isoformat()
        raw = self.archive.put_immutable(
            object_key=object_key, content=content, retention_until=requested_retention,
            content_sha256=digest,
            metadata={
                "key_id": self.key_id, "records_sha256": bundle["records_sha256"],
                "content_sha256": digest, "record_count": str(bundle["record_count"]),
                "has_more": str(bundle["has_more"]).lower(),
                "after": json.dumps(bundle["after"], sort_keys=True, separators=(",", ":")),
                "next_cursor": json.dumps(bundle["next_cursor"], sort_keys=True, separators=(",", ":")),
                "archived_at": archived_at_requested,
            },
        )
        if not isinstance(raw, dict) or set(raw) != {
            "object_key", "version_id", "content_sha256", "retention_until", "archived_at",
        }:
            raise ValueError("recovery_archive_provider_receipt_invalid")
        if raw["object_key"] != object_key or raw["content_sha256"] != digest:
            raise ValueError("recovery_archive_provider_receipt_mismatch")
        version = raw["version_id"]
        if not isinstance(version, str) or not version.strip() or len(version) > 512:
            raise ValueError("recovery_archive_version_invalid")
        provider_retention = self.archive.get_retention_until(object_key=object_key, version_id=version)
        if not isinstance(provider_retention, datetime) or provider_retention.tzinfo is None:
            raise ValueError("recovery_archive_provider_retention_invalid")
        if provider_retention.astimezone(timezone.utc) < requested_retention:
            raise ValueError("recovery_archive_provider_retention_too_short")
        readback = self.archive.get(object_key=object_key, version_id=version)
        if not isinstance(readback, bytes) or hashlib.sha256(readback).hexdigest() != digest or readback != content:
            raise ValueError("recovery_archive_readback_mismatch")
        try:
            archived_at = datetime.fromisoformat(raw["archived_at"])
            returned_retention = datetime.fromisoformat(raw["retention_until"])
        except (TypeError, ValueError):
            raise ValueError("recovery_archive_provider_timestamp_invalid") from None
        if archived_at.tzinfo is None or returned_retention.tzinfo is None:
            raise ValueError("recovery_archive_provider_timestamp_invalid")
        payload = {
            "version": 1, "algorithm": "HMAC-SHA256", "key_id": self.key_id,
            "object_key": object_key, "version_id": version,
            "content_sha256": digest, "records_sha256": bundle["records_sha256"],
            "record_count": bundle["record_count"], "has_more": bundle["has_more"],
            "after": bundle["after"], "next_cursor": bundle["next_cursor"],
            "retention_until": provider_retention.astimezone(timezone.utc).isoformat(),
            "archived_at": archived_at_requested,
        }
        signature = hmac.new(self.signing_key, self._canonical(payload), hashlib.sha256).hexdigest()
        return {"payload": payload, "signature": signature}

    def discover_archive_receipts(self, *, limit: int = 100, cursor: str | None = None) -> dict:
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("recovery_archive_inventory_limit_invalid")
        if cursor is not None and (not isinstance(cursor, str) or not cursor or len(cursor) > 2048):
            raise ValueError("recovery_archive_inventory_cursor_invalid")
        listing = getattr(self.archive, "list_versions", None)
        if not callable(listing):
            raise TypeError("recovery_archive_inventory_not_supported")
        page = listing(prefix=f"yuki/recovery-execution/{self.key_id}/", limit=limit, cursor=cursor)
        if not isinstance(page, dict) or set(page) != {"items", "next_cursor"} or not isinstance(page["items"], list) or len(page["items"]) > limit:
            raise ValueError("recovery_archive_inventory_page_invalid")
        next_cursor = page["next_cursor"]
        if next_cursor is not None and (not isinstance(next_cursor, str) or not next_cursor or len(next_cursor) > 2048):
            raise ValueError("recovery_archive_inventory_next_cursor_invalid")
        if next_cursor is not None and next_cursor == cursor:
            raise ValueError("recovery_archive_inventory_cursor_cycle")
        receipts = []
        seen_versions = set()
        for item in page["items"]:
            if not isinstance(item, dict) or set(item) != {"object_key", "version_id", "metadata"}:
                raise ValueError("recovery_archive_inventory_item_invalid")
            key, version, metadata = item["object_key"], item["version_id"], item["metadata"]
            required = {"key_id", "records_sha256", "content_sha256", "record_count", "has_more", "after", "next_cursor", "archived_at"}
            if (not isinstance(key, str) or not key.startswith(f"yuki/recovery-execution/{self.key_id}/")
                    or not isinstance(version, str) or not version or len(version) > 512
                    or not isinstance(metadata, dict) or not required.issubset(metadata)
                    or metadata["key_id"] != self.key_id):
                raise ValueError("recovery_archive_inventory_metadata_invalid")
            identity = (key, version)
            if identity in seen_versions:
                raise ValueError("recovery_archive_inventory_duplicate_version")
            seen_versions.add(identity)
            try:
                retention = self.archive.get_retention_until(object_key=key, version_id=version)
                after = json.loads(metadata["after"])
                page_next = json.loads(metadata["next_cursor"])
                count = int(metadata["record_count"])
                archived_at = datetime.fromisoformat(metadata["archived_at"])
            except (TypeError, ValueError, KeyError, json.JSONDecodeError):
                raise ValueError("recovery_archive_inventory_metadata_invalid") from None
            if (not isinstance(retention, datetime) or retention.tzinfo is None
                    or metadata["has_more"] not in ("true", "false") or count < 0
                    or archived_at.tzinfo is None or not isinstance(after, (dict, type(None)))
                    or not isinstance(page_next, (dict, type(None)))
                    or not re.fullmatch(r"[a-f0-9]{64}", str(metadata["content_sha256"]))
                    or not re.fullmatch(r"[a-f0-9]{64}", str(metadata["records_sha256"]))):
                raise ValueError("recovery_archive_inventory_metadata_invalid")
            payload = {
                "version": 1, "algorithm": "HMAC-SHA256", "key_id": self.key_id,
                "object_key": key, "version_id": version,
                "content_sha256": metadata["content_sha256"],
                "records_sha256": metadata["records_sha256"], "record_count": count,
                "has_more": metadata["has_more"] == "true", "after": after,
                "next_cursor": page_next,
                "retention_until": retention.astimezone(timezone.utc).isoformat(),
                "archived_at": archived_at.astimezone(timezone.utc).isoformat(),
            }
            signature = hmac.new(self.signing_key, self._canonical(payload), hashlib.sha256).hexdigest()
            reconstructed = {"payload": payload, "signature": signature}
            verified = self.verify_archive(reconstructed)
            if not verified.get("valid"):
                raise ValueError("recovery_archive_inventory_object_verification_failed")
            receipts.append(reconstructed)
        return {"receipts": receipts, "next_cursor": next_cursor, "count": len(receipts)}

    def verify_archive(self, receipt: dict) -> dict:
        if not isinstance(receipt, dict) or set(receipt) != {"payload", "signature"}:
            raise ValueError("recovery_archive_receipt_invalid")
        payload, signature = receipt["payload"], receipt["signature"]
        if not isinstance(payload, dict) or set(payload) != {
            "version", "algorithm", "key_id", "object_key", "version_id",
            "content_sha256", "records_sha256", "record_count", "has_more",
            "after", "next_cursor", "retention_until", "archived_at",
        }:
            raise ValueError("recovery_archive_payload_invalid")
        if payload["version"] != 1 or payload["algorithm"] != "HMAC-SHA256" or payload["key_id"] != self.key_id:
            raise ValueError("recovery_archive_signing_identity_mismatch")
        expected = hmac.new(self.signing_key, self._canonical(payload), hashlib.sha256).hexdigest()
        if not isinstance(signature, str) or not hmac.compare_digest(signature, expected):
            return {"valid": False, "reason": "archive_receipt_signature_invalid"}
        if (not isinstance(payload["object_key"], str)
                or not payload["object_key"].startswith(f"yuki/recovery-execution/{self.key_id}/")
                or not payload["object_key"].endswith(f"{payload['content_sha256']}.json")
                or not isinstance(payload["version_id"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", str(payload["content_sha256"]))
                or not re.fullmatch(r"[a-f0-9]{64}", str(payload["records_sha256"]))
                or type(payload["record_count"]) is not int or payload["record_count"] < 0
                or type(payload["has_more"]) is not bool):
            raise ValueError("recovery_archive_payload_fields_invalid")
        retention = self.archive.get_retention_until(
            object_key=payload["object_key"], version_id=payload["version_id"],
        )
        if not isinstance(retention, datetime) or retention.tzinfo is None:
            raise ValueError("recovery_archive_provider_retention_invalid")
        signed_retention = datetime.fromisoformat(payload["retention_until"])
        if signed_retention.tzinfo is None or retention.astimezone(timezone.utc) < signed_retention.astimezone(timezone.utc):
            return {"valid": False, "reason": "archive_retention_metadata_mismatch"}
        content = self.archive.get(object_key=payload["object_key"], version_id=payload["version_id"])
        if not isinstance(content, bytes) or hashlib.sha256(content).hexdigest() != payload["content_sha256"]:
            return {"valid": False, "reason": "archive_object_digest_mismatch"}
        try:
            bundle = json.loads(content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {"valid": False, "reason": "archive_object_invalid_json"}
        records = bundle.get("records") if isinstance(bundle, dict) else None
        if not isinstance(records, list) or len(records) != payload["record_count"]:
            return {"valid": False, "reason": "archive_record_count_mismatch"}
        records_digest = hashlib.sha256(self._canonical(records)).hexdigest()
        if (records_digest != payload["records_sha256"]
                or bundle.get("records_sha256") != records_digest
                or bundle.get("version") != 1
                or bundle.get("record_count") != payload["record_count"]
                or bundle.get("has_more") != payload["has_more"]
                or bundle.get("after") != payload["after"]
                or bundle.get("next_cursor") != payload["next_cursor"]):
            return {"valid": False, "reason": "archive_records_digest_mismatch"}
        return {
            "valid": True, "object_key": payload["object_key"],
            "version_id": payload["version_id"], "record_count": len(records),
            "has_more": payload["has_more"], "after": payload["after"],
            "next_cursor": payload["next_cursor"],
            "run_ids": [record["run_id"] for record in records],
            "record_fingerprints": {record["run_id"]: record["receipt_sha256"] for record in records},
            "retention_until": signed_retention.astimezone(timezone.utc).isoformat(),
            "automatic_restore_performed": False,
        }

    def assess_archives(self, receipts: list[dict]) -> dict:
        """Compare signed archive pages with local evidence; never mutates either."""
        if not isinstance(receipts, list) or not 1 <= len(receipts) <= 25:
            raise ValueError("recovery_archive_assessment_requires_1_to_25_receipts")
        verified, rejected = [], []
        object_versions = set()
        fingerprints: dict[str, set[str]] = {}
        occurrences: dict[str, int] = {}
        for receipt in receipts:
            try:
                result = self.verify_archive(receipt)
                if not result.get("valid"):
                    rejected.append(result.get("reason", "archive_invalid"))
                    continue
                identity = (result["object_key"], result["version_id"])
                if identity in object_versions:
                    rejected.append("duplicate_archive_object_version")
                    continue
                object_versions.add(identity)
                verified.append(result)
                for run_id, fingerprint in result["record_fingerprints"].items():
                    fingerprints.setdefault(run_id, set()).add(fingerprint)
                    occurrences[run_id] = occurrences.get(run_id, 0) + 1
            except (ValueError, TypeError, KeyError, LookupError):
                rejected.append("archive_invalid")

        conflicts = sorted(run_id for run_id, values in fingerprints.items() if len(values) > 1)
        duplicates = sorted(run_id for run_id, count in occurrences.items() if count > 1 and run_id not in conflicts)
        pagination_gaps = []
        if verified and verified[0].get("after") is not None:
            pagination_gaps.append("first_archive_page_cursor_missing")
        for index, page in enumerate(verified):
            if page.get("has_more"):
                expected = page.get("next_cursor")
                following = verified[index + 1].get("after") if index + 1 < len(verified) else None
                if expected is None or following != expected:
                    pagination_gaps.append("archive_page_sequence_gap")
            elif index + 1 < len(verified) and verified[index + 1].get("after") is not None:
                pagination_gaps.append("archive_page_sequence_discontinuity")
        try:
            inventory = self.store.prepared_evidence_inventory()
            local = {entry["run_id"]: entry["receipt_sha256"] for entry in inventory["entries"]}
            archived = set(fingerprints)
            missing = sorted(set(local) - archived)
            foreign = sorted(archived - set(local))
            mismatched = sorted(
                run_id for run_id in set(local) & archived
                if local[run_id] not in fingerprints[run_id]
            )
            local_inventory = {
                "record_count": inventory["record_count"],
                "inventory_sha256": inventory["inventory_sha256"],
            }
        except (AttributeError, RuntimeError, TypeError):
            missing, foreign, mismatched = [], [], []
            local_inventory = {"available": False}

        complete = (not missing and not foreign and not duplicates and not conflicts
                    and not mismatched and not rejected and not pagination_gaps
                    and local_inventory.get("available", True))
        if not verified:
            recommendation = "no_authenticated_archive"
        elif conflicts or mismatched:
            recommendation = "conflicting_archive_evidence_requires_operator_review"
        elif missing or pagination_gaps:
            recommendation = "archive_coverage_incomplete"
        elif duplicates or foreign:
            recommendation = "duplicate_or_foreign_archive_records_require_review"
        elif rejected:
            recommendation = "some_archive_receipts_rejected"
        elif not local_inventory.get("available", True):
            recommendation = "local_inventory_unavailable"
        else:
            recommendation = "local_prepared_evidence_coverage_verified"
        return {
            "read_only": True, "automatic_restore_performed": False,
            "candidate_count": len(verified), "rejected_count": len(rejected),
            "verified_archives": verified, "rejected_reasons": rejected,
            "local_inventory": local_inventory,
            "covered_record_count": len(set(fingerprints)),
            "missing_run_ids": missing, "foreign_or_stale_run_ids": foreign,
            "duplicate_run_ids": duplicates, "conflicting_run_ids": conflicts,
            "mismatched_run_ids": mismatched, "pagination_gaps": pagination_gaps,
            "coverage_complete": complete,
            "recommendation": recommendation,
        }

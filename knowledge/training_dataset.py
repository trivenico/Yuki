"""Fail-closed validation and deterministic splitting for agent training JSONL.

This module validates eligibility metadata before examples enter a training split.
It does not establish legal consent or independently verify source licenses; those
claims remain the responsibility of the dataset owner and reviewer.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any

MAX_DATASET_BYTES = 10 * 1024 * 1024
MAX_RECORDS = 10_000
MAX_LINE_BYTES = 64 * 1024
MAX_MESSAGES = 64
MAX_MESSAGE_CHARS = 16_000
_ALLOWED_FIELDS = frozenset({
    "record_id", "category", "leakage_group", "provenance", "consent_status",
    "license_id", "license_status", "privacy_classification", "redaction_status",
    "review_status", "messages",
})
_ALLOWED_ROLES = frozenset({"system", "user", "assistant"})
_ALLOWED_FIELDS = frozenset({
    "record_id", "category", "leakage_group", "provenance", "consent_status",
    "license_id", "license_status", "privacy_classification", "redaction_status",
    "review_status", "messages",
})
_ALLOWED_PROVENANCE = frozenset({"owner_authored", "licensed", "explicitly_consented"})
_ALLOWED_PRIVACY = frozenset({"public", "sanitized"})
_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|password)\s*[:=]\s*[^\s]{8,}"),
)


class TrainingDatasetError(ValueError):
    """Raised when a training record is malformed or ineligible."""


@dataclass(frozen=True, slots=True)
class ValidatedTrainingDataset:
    schema_version: int
    records: tuple[dict[str, Any], ...]
    splits: tuple[tuple[str, str], ...]
    source_sha256: str
    manifest_sha256: str
    counts: tuple[tuple[str, int], ...]


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise TrainingDatasetError("duplicate JSON object key")
        result[key] = value
    return result


def _canonical(value: Any) -> bytes:
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise TrainingDatasetError("record is not canonical JSON data") from exc


def _required_text(record, field, limit=256):
    value = record.get(field)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise TrainingDatasetError(f"invalid or missing {field}")
    return value.strip()


def _validate_record(record, seen_ids):
    if not isinstance(record, dict):
        raise TrainingDatasetError("each JSONL record must be an object")
    if set(record) != _ALLOWED_FIELDS:
        raise TrainingDatasetError("record contains missing or unsupported fields")
    record_id = _required_text(record, "record_id", 128)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", record_id):
        raise TrainingDatasetError("invalid record_id")
    if record_id in seen_ids:
        raise TrainingDatasetError("duplicate record_id")
    seen_ids.add(record_id)

    category = _required_text(record, "category", 64)
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", category):
        raise TrainingDatasetError("invalid category")
    leakage_group = _required_text(record, "leakage_group", 256)
    provenance = _required_text(record, "provenance", 32)
    if provenance not in _ALLOWED_PROVENANCE:
        raise TrainingDatasetError("unknown or unsupported provenance")
    if _required_text(record, "consent_status", 32) != "approved":
        raise TrainingDatasetError("training consent is not approved")
    license_id = _required_text(record, "license_id", 128)
    if license_id.lower() in {"unknown", "none", "unverified", "restricted"}:
        raise TrainingDatasetError("source license or owner-authored basis is not eligible")
    if _required_text(record, "license_status", 32) != "approved":
        raise TrainingDatasetError("source license has not been approved")
    if _required_text(record, "privacy_classification", 32) not in _ALLOWED_PRIVACY:
        raise TrainingDatasetError("record is not public or sanitized")
    if _required_text(record, "redaction_status", 32) != "complete":
        raise TrainingDatasetError("record has not passed redaction")
    if _required_text(record, "review_status", 32) != "approved":
        raise TrainingDatasetError("record has not passed human review")

    messages = record.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_MESSAGES:
        raise TrainingDatasetError("messages must be a non-empty bounded list")
    normalized_messages = []
    for message in messages:
        if not isinstance(message, dict) or set(message) != {"role", "content"}:
            raise TrainingDatasetError("each message must contain only role and content")
        role = message.get("role")
        content = message.get("content")
        if not isinstance(role, str) or role not in _ALLOWED_ROLES:
            raise TrainingDatasetError("unsupported message role")
        if not isinstance(content, str) or not content.strip() or len(content) > MAX_MESSAGE_CHARS:
            raise TrainingDatasetError("invalid or oversized message content")
        if any(pattern.search(content) for pattern in _SECRET_PATTERNS):
            raise TrainingDatasetError("possible credential detected; record excluded")
        normalized_messages.append({"role": role, "content": content})

    return {
        "record_id": record_id,
        "category": category,
        "leakage_group": leakage_group,
        "provenance": provenance,
        "consent_status": "approved",
        "license_id": license_id,
        "license_status": "approved",
        "privacy_classification": record["privacy_classification"].strip(),
        "redaction_status": "complete",
        "review_status": "approved",
        "messages": normalized_messages,
    }


def _split_for_group(group: str) -> str:
    bucket = int.from_bytes(hashlib.sha256(group.encode("utf-8")).digest()[:8], "big") % 100
    if bucket < 80:
        return "train"
    if bucket < 90:
        return "validation"
    return "test"


def validate_training_jsonl(payload: bytes) -> ValidatedTrainingDataset:
    """Validate JSONL eligibility, hash all training metadata, and split by group.

    Unknown consent/provenance, unreviewed or unredacted content, unsupported
    privacy classifications, malformed records, duplicate IDs, and common
    credential patterns fail closed. This is not a comprehensive PII detector.
    """
    if not isinstance(payload, bytes) or not payload:
        raise TrainingDatasetError("dataset payload must be non-empty bytes")
    if len(payload) > MAX_DATASET_BYTES:
        raise TrainingDatasetError("dataset exceeds the byte limit")
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TrainingDatasetError("dataset must be UTF-8") from exc

    seen_ids = set()
    records = []
    for line_number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        if len(line.encode("utf-8")) > MAX_LINE_BYTES:
            raise TrainingDatasetError(f"line {line_number} exceeds the byte limit")
        try:
            raw = json.loads(line, object_pairs_hook=_reject_duplicate_keys)
        except (json.JSONDecodeError, TrainingDatasetError, RecursionError) as exc:
            raise TrainingDatasetError(f"invalid JSON on line {line_number}") from exc
        records.append(_validate_record(raw, seen_ids))
        if len(records) > MAX_RECORDS:
            raise TrainingDatasetError("dataset exceeds the record limit")
    if not records:
        raise TrainingDatasetError("dataset contains no records")

    records.sort(key=lambda item: item["record_id"])
    group_splits = {}
    for record in records:
        split = _split_for_group(record["leakage_group"])
        previous = group_splits.setdefault(record["leakage_group"], split)
        if previous != split:
            raise TrainingDatasetError("leakage group split inconsistency")
    splits = tuple((record["record_id"], group_splits[record["leakage_group"]]) for record in records)
    counts = tuple((name, sum(split == name for _, split in splits)) for name in ("train", "validation", "test"))
    source_sha256 = hashlib.sha256(_canonical(records)).hexdigest()
    manifest_payload = {
        "schema_version": 1,
        "source_sha256": source_sha256,
        "splits": splits,
        "counts": counts,
        "eligibility_policy": "consent-provenance-license-redaction-review-v1",
    }
    manifest_sha256 = hashlib.sha256(_canonical(manifest_payload)).hexdigest()
    return ValidatedTrainingDataset(
        schema_version=1,
        records=tuple(records),
        splits=splits,
        source_sha256=source_sha256,
        manifest_sha256=manifest_sha256,
        counts=counts,
    )

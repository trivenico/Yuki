"""Create and verify signed, tamper-evident worker lifecycle archive bundles.

This module never deletes or marks source rows archived. It creates portable,
content-free snapshots whose integrity can be verified before a future
checkpoint/retention protocol is designed.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
from datetime import datetime
from typing import Callable, Iterable

from automation.worker_health_store import (
    WorkerLifecycleEvent, _EVENT_KINDS, _ID,
    WorkerHealthEventStore,
)


_ARCHIVE_VERSION = 1
_MAX_ARCHIVE_EVENTS = 1000
_DOMAIN = b"YUKI-WORKER-LIFECYCLE-ARCHIVE-ED25519\x00"
_HASH = re.compile(r"^[0-9a-f]{64}$")


def _canonical(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")


def _event_payload(event: WorkerLifecycleEvent) -> dict:
    return {
        "sequence": event.sequence,
        "worker_id": event.worker_id,
        "kind": event.kind,
        "actor_id": event.actor_id,
        "occurred_at": event.occurred_at,
        "metadata": event.metadata,
    }


def create_worker_event_archive(
    *, owner_id: str, events: Iterable[WorkerLifecycleEvent],
    signing_key_id: str, sign: Callable[[bytes], bytes],
    previous_archive_hash: str | None = None,
) -> dict:
    """Build a signed archive; caller supplies an OS/hardware-backed signer.

    The signer receives domain-separated canonical manifest bytes. Private key
    material is deliberately not loaded or persisted by this module.
    """
    if not isinstance(owner_id, str) or not _ID.fullmatch(owner_id):
        raise ValueError("invalid_archive_owner")
    if not isinstance(signing_key_id, str) or not _ID.fullmatch(signing_key_id):
        raise ValueError("invalid_archive_signing_key_id")
    if not callable(sign):
        raise TypeError("archive_signer_required")
    if previous_archive_hash is not None and (
        not isinstance(previous_archive_hash, str) or not _HASH.fullmatch(previous_archive_hash)
    ):
        raise ValueError("invalid_previous_archive_hash")

    ordered = tuple(events)
    if len(ordered) > _MAX_ARCHIVE_EVENTS:
        raise ValueError("archive_event_limit_exceeded")
    previous_sequence = 0
    previous_event_hash = previous_archive_hash or ("0" * 64)
    archived = []
    for event in ordered:
        if not isinstance(event, WorkerLifecycleEvent):
            raise TypeError("worker_lifecycle_events_required")
        if type(event.sequence) is not int or event.sequence <= previous_sequence:
            raise ValueError("archive_sequences_must_be_strictly_increasing")
        if not _ID.fullmatch(event.worker_id) or not _ID.fullmatch(event.actor_id):
            raise ValueError("invalid_archive_event_identity")
        if event.kind not in _EVENT_KINDS:
            raise ValueError("invalid_archive_event_kind")
        try:
            WorkerHealthEventStore._metadata(event.kind, event.metadata)
            occurred_at = datetime.fromisoformat(event.occurred_at)
            if occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
                raise ValueError
        except Exception:
            raise ValueError("invalid_archive_event_metadata_or_timestamp") from None
        payload = _event_payload(event)
        event_hash = hashlib.sha256(
            b"YUKI-WORKER-LIFECYCLE-EVENT\x00" + bytes.fromhex(previous_event_hash) + _canonical(payload)
        ).hexdigest()
        archived.append({"event": payload, "previous_hash": previous_event_hash, "hash": event_hash})
        previous_event_hash = event_hash
        previous_sequence = event.sequence

    manifest = {
        "version": _ARCHIVE_VERSION,
        "domain": "YUKI-WORKER-LIFECYCLE-ARCHIVE-ED25519",
        "owner_id": owner_id,
        "signing_key_id": signing_key_id,
        "previous_archive_hash": previous_archive_hash,
        "first_sequence": ordered[0].sequence if ordered else None,
        "last_sequence": ordered[-1].sequence if ordered else None,
        "event_count": len(ordered),
        "final_event_hash": previous_event_hash,
        "events": archived,
    }
    manifest_bytes = _canonical(manifest)
    manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
    signature = sign(_DOMAIN + bytes.fromhex(manifest_hash))
    if not isinstance(signature, bytes) or len(signature) != 64:
        raise ValueError("ed25519_signature_required")
    return {
        "manifest": manifest,
        "manifest_sha256": manifest_hash,
        "signature_ed25519": base64.b64encode(signature).decode("ascii"),
    }


def verify_worker_event_archive(
    archive: dict, *, public_key, expected_owner_id: str,
    expected_previous_archive_hash: str | None = None,
    expected_after_sequence: int | None = None,
) -> dict:
    """Verify signature, owner, event chain and optional continuity anchors."""
    if not isinstance(archive, dict) or set(archive) != {
        "manifest", "manifest_sha256", "signature_ed25519",
    }:
        raise ValueError("invalid_archive_envelope")
    manifest = archive["manifest"]
    required = {
        "version", "domain", "owner_id", "signing_key_id", "previous_archive_hash",
        "first_sequence", "last_sequence", "event_count", "final_event_hash", "events",
    }
    if not isinstance(manifest, dict) or set(manifest) != required:
        raise ValueError("invalid_archive_manifest")
    if manifest["version"] != _ARCHIVE_VERSION or manifest["domain"] != "YUKI-WORKER-LIFECYCLE-ARCHIVE-ED25519":
        raise ValueError("unsupported_archive_version_or_domain")
    if manifest["owner_id"] != expected_owner_id:
        raise ValueError("archive_owner_mismatch")
    if expected_previous_archive_hash is not None and manifest["previous_archive_hash"] != expected_previous_archive_hash:
        raise ValueError("archive_chain_anchor_mismatch")
    if manifest["previous_archive_hash"] is not None and (
        not isinstance(manifest["previous_archive_hash"], str)
        or not _HASH.fullmatch(manifest["previous_archive_hash"])
    ):
        raise ValueError("invalid_previous_archive_hash")
    if expected_after_sequence is not None:
        if type(expected_after_sequence) is not int or expected_after_sequence < 0:
            raise ValueError("invalid_expected_after_sequence")
        if manifest["first_sequence"] is not None and manifest["first_sequence"] <= expected_after_sequence:
            raise ValueError("archive_sequence_overlap")
    if not isinstance(manifest["signing_key_id"], str) or not _ID.fullmatch(manifest["signing_key_id"]):
        raise ValueError("invalid_archive_signing_key_id")
    events = manifest["events"]
    if not isinstance(events, list) or type(manifest["event_count"]) is not int or manifest["event_count"] != len(events):
        raise ValueError("archive_event_count_mismatch")

    previous_hash = manifest["previous_archive_hash"] or ("0" * 64)
    previous_sequence = 0
    for item in events:
        if not isinstance(item, dict) or set(item) != {"event", "previous_hash", "hash"}:
            raise ValueError("invalid_archive_event_envelope")
        payload = item["event"]
        if not isinstance(payload, dict) or set(payload) != {
            "sequence", "worker_id", "kind", "actor_id", "occurred_at", "metadata",
        }:
            raise ValueError("invalid_archive_event")
        sequence = payload["sequence"]
        if type(sequence) is not int or sequence <= previous_sequence:
            raise ValueError("archive_sequences_must_be_strictly_increasing")
        if not isinstance(payload["worker_id"], str) or not _ID.fullmatch(payload["worker_id"]):
            raise ValueError("invalid_archive_event_worker")
        if not isinstance(payload["actor_id"], str) or not _ID.fullmatch(payload["actor_id"]):
            raise ValueError("invalid_archive_event_actor")
        if payload["kind"] not in _EVENT_KINDS:
            raise ValueError("invalid_archive_event_kind")
        try:
            canonical_metadata = WorkerHealthEventStore._metadata(payload["kind"], payload["metadata"])
            if json.loads(canonical_metadata) != payload["metadata"]:
                raise ValueError
            occurred_at = datetime.fromisoformat(payload["occurred_at"])
            if occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
                raise ValueError
        except Exception:
            raise ValueError("invalid_archive_event_metadata_or_timestamp") from None
        if item["previous_hash"] != previous_hash or not isinstance(item["hash"], str) or not _HASH.fullmatch(item["hash"]):
            raise ValueError("archive_event_chain_mismatch")
        calculated = hashlib.sha256(
            b"YUKI-WORKER-LIFECYCLE-EVENT\x00" + bytes.fromhex(previous_hash) + _canonical(payload)
        ).hexdigest()
        if calculated != item["hash"]:
            raise ValueError("archive_event_hash_mismatch")
        previous_hash = calculated
        previous_sequence = sequence

    first = events[0]["event"]["sequence"] if events else None
    last = events[-1]["event"]["sequence"] if events else None
    if manifest["first_sequence"] != first or manifest["last_sequence"] != last:
        raise ValueError("archive_sequence_bounds_mismatch")
    if manifest["final_event_hash"] != previous_hash:
        raise ValueError("archive_final_hash_mismatch")
    manifest_hash = hashlib.sha256(_canonical(manifest)).hexdigest()
    if archive["manifest_sha256"] != manifest_hash:
        raise ValueError("archive_manifest_hash_mismatch")
    try:
        signature = base64.b64decode(archive["signature_ed25519"], validate=True)
        public_key.verify(signature, _DOMAIN + bytes.fromhex(manifest_hash))
    except Exception:
        raise ValueError("archive_signature_invalid") from None
    return {
        "valid": True,
        "owner_id": expected_owner_id,
        "event_count": len(events),
        "first_sequence": first,
        "last_sequence": last,
        "final_event_hash": previous_hash,
        "signing_key_id": manifest["signing_key_id"],
    }

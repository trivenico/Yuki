"""Bounded evidence envelope and mTLS-authenticated verifier ingress.

This module is the application boundary behind an HTTP/mTLS adapter. The adapter
must construct AuthenticatedObserverPeer only after certificate-chain, EKU,
SAN and revocation checks; request JSON never supplies that identity.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import json
import re
from pathlib import Path
from typing import Protocol

from core.sandbox_attestation_challenges import SandboxAttestationChallenge
from core.sandbox_docker_host_observer import DockerHostObservationEvidence
from core.sandbox_docker_signer import SignedDockerObservation
from core.sandbox_docker_verifier_service import TrustedDockerObservationVerifier
from core.sandbox_docker_delivery_receipts import (
    DeliveryReceiptConflict, SQLiteDockerEvidenceDeliveryReceipts,
)

_MAX_ENVELOPE_BYTES = 96 * 1024
_MAX_PAYLOAD_BYTES = 64 * 1024
_HEX64 = re.compile(r"^[a-f0-9]{64}$")
_KEY_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_URI_SAN = re.compile(r"^spiffe://[A-Za-z0-9._-]{1,128}/yuki/observer/[A-Za-z0-9_.:-]{1,128}$")


@dataclass(frozen=True, slots=True)
class AuthenticatedObserverPeer:
    """Identity extracted from a successfully authenticated mTLS connection.

    Only a trusted HTTP/TLS adapter may create this value. Never deserialize it
    from request headers, JSON, query parameters, or a bearer token.
    """

    certificate_sha256: str
    spiffe_id: str

    def __post_init__(self) -> None:
        if type(self.certificate_sha256) is not str or not _HEX64.fullmatch(self.certificate_sha256):
            raise ValueError("observer_transport_certificate_identity_invalid")
        if type(self.spiffe_id) is not str or not _URI_SAN.fullmatch(self.spiffe_id):
            raise ValueError("observer_transport_spiffe_identity_invalid")


@dataclass(frozen=True, slots=True)
class AuthorizedObserverAttempt:
    owner_id: str
    attempt_id: str
    signing_key_id: str


class ObserverIdentityRegistry(Protocol):
    """Control-plane mapping from authenticated certificate identity to scope."""

    def authorize(
        self, *, certificate_sha256: str, spiffe_id: str,
    ) -> AuthorizedObserverAttempt:
        """Resolve active, non-revoked observer identity to one owner/attempt/key."""


def encode_docker_evidence(evidence: DockerHostObservationEvidence) -> bytes:
    """Encode only bounded signed bytes and challenge bindings for transport."""
    if not isinstance(evidence, DockerHostObservationEvidence):
        raise ValueError("observer_transport_evidence_type_invalid")
    challenge = evidence.challenge
    signed = evidence.signed_observation
    if (type(signed.payload) is not bytes or not 1 <= len(signed.payload) <= _MAX_PAYLOAD_BYTES
            or type(signed.signature) is not bytes or len(signed.signature) != 64
            or hashlib.sha256(signed.payload).hexdigest() != signed.payload_digest):
        raise ValueError("observer_transport_signed_evidence_invalid")
    value = {
        "schema_version": 1,
        "signing_key_id": evidence.signing_key_id,
        "lifecycle_attempt_id": evidence.lifecycle_attempt_id,
        "lifecycle_version": evidence.lifecycle_version,
        "challenge": {
            "nonce": challenge.nonce,
            "manifest_digest": challenge.manifest_digest,
            "runtime_instance_id": challenge.runtime_instance_id,
            "process_pid": challenge.process_pid,
            "process_start_time_ticks": challenge.process_start_time_ticks,
            "host_boot_id": challenge.host_boot_id,
            "issued_at_unix": challenge.issued_at_unix,
            "expires_at_unix": challenge.expires_at_unix,
        },
        "payload": base64.b64encode(signed.payload).decode("ascii"),
        "signature": base64.b64encode(signed.signature).decode("ascii"),
        "payload_digest": signed.payload_digest,
    }
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")
    if len(encoded) > _MAX_ENVELOPE_BYTES:
        raise ValueError("observer_transport_envelope_too_large")
    return encoded


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_key")
        result[key] = value
    return result


def _decode_envelope(raw: bytes) -> DockerHostObservationEvidence:
    if type(raw) is not bytes or not 1 <= len(raw) <= _MAX_ENVELOPE_BYTES:
        raise ValueError("observer_transport_envelope_size_invalid")
    try:
        value = json.loads(raw.decode("ascii"), object_pairs_hook=_reject_duplicate_keys)
        canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise ValueError("observer_transport_envelope_invalid") from None
    if type(value) is not dict or canonical != raw or set(value) != {
        "schema_version", "signing_key_id", "lifecycle_attempt_id", "lifecycle_version",
        "challenge", "payload", "signature", "payload_digest",
    } or type(value["schema_version"]) is not int or value["schema_version"] != 1:
        raise ValueError("observer_transport_envelope_schema_invalid")
    key_id, attempt_id, version = value["signing_key_id"], value["lifecycle_attempt_id"], value["lifecycle_version"]
    if type(key_id) is not str or not _KEY_ID.fullmatch(key_id):
        raise ValueError("observer_transport_key_id_invalid")
    if type(attempt_id) is not str or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", attempt_id):
        raise ValueError("observer_transport_attempt_invalid")
    if type(version) is not int or version < 0:
        raise ValueError("observer_transport_lifecycle_version_invalid")
    raw_challenge = value["challenge"]
    fields = {
        "nonce", "manifest_digest", "runtime_instance_id", "process_pid",
        "process_start_time_ticks", "host_boot_id", "issued_at_unix", "expires_at_unix",
    }
    if type(raw_challenge) is not dict or set(raw_challenge) != fields:
        raise ValueError("observer_transport_challenge_schema_invalid")
    try:
        challenge = SandboxAttestationChallenge(**raw_challenge)
        payload = base64.b64decode(value["payload"], validate=True)
        signature = base64.b64decode(value["signature"], validate=True)
    except (TypeError, ValueError):
        raise ValueError("observer_transport_encoding_invalid") from None
    if (len(payload) > _MAX_PAYLOAD_BYTES or not payload or len(signature) != 64
            or type(value["payload_digest"]) is not str
            or not _HEX64.fullmatch(value["payload_digest"])
            or hashlib.sha256(payload).hexdigest() != value["payload_digest"]):
        raise ValueError("observer_transport_digest_or_signature_invalid")
    return DockerHostObservationEvidence(
        challenge=challenge,
        signed_observation=SignedDockerObservation(
            payload=payload, signature=signature, payload_digest=value["payload_digest"],
        ),
        lifecycle_attempt_id=attempt_id,
        lifecycle_version=version,
        signing_key_id=key_id,
    )


class AuthenticatedDockerEvidenceIngress:
    """Accept evidence only under certificate-derived identity and mapped scope."""

    def __init__(
        self, *, identities: ObserverIdentityRegistry,
        verifier: TrustedDockerObservationVerifier,
        receipts: SQLiteDockerEvidenceDeliveryReceipts,
    ) -> None:
        if not callable(getattr(identities, "authorize", None)):
            raise TypeError("observer_transport_identity_registry_required")
        if not callable(getattr(verifier, "verify", None)):
            raise TypeError("trusted_docker_observation_verifier_required")
        if not isinstance(receipts, SQLiteDockerEvidenceDeliveryReceipts):
            raise TypeError("durable_docker_delivery_receipts_required")
        challenge_store = getattr(verifier, "_challenge_store", None)
        challenge_path = getattr(challenge_store, "database_path", None)
        if (challenge_path is None
                or Path(challenge_path).resolve() != Path(receipts.database_path).resolve()):
            raise ValueError("docker_delivery_receipts_must_share_challenge_database")
        self._identities = identities
        self._verifier = verifier
        self._receipts = receipts

    def receive(
        self, *, authenticated_peer: AuthenticatedObserverPeer, envelope: bytes,
        delivery_id: str,
    ) -> dict:
        if not isinstance(authenticated_peer, AuthenticatedObserverPeer):
            raise PermissionError("observer_transport_mutual_tls_identity_required")
        envelope_digest = hashlib.sha256(envelope).hexdigest()
        try:
            prior = self._receipts.begin(
                certificate_sha256=authenticated_peer.certificate_sha256,
                delivery_id=delivery_id, envelope_sha256=envelope_digest,
            )
        except DeliveryReceiptConflict:
            raise PermissionError("observer_transport_delivery_conflict") from None
        if prior.status == "accepted" and prior.receipt_json is not None:
            try:
                return json.loads(prior.receipt_json)
            except (TypeError, ValueError):
                raise RuntimeError("observer_transport_receipt_corrupt") from None
        try:
            evidence = _decode_envelope(envelope)
        except Exception:
            self._receipts.mark_unknown(
                certificate_sha256=authenticated_peer.certificate_sha256,
                delivery_id=delivery_id, envelope_sha256=envelope_digest,
            )
            raise
        try:
            scope = self._identities.authorize(
                certificate_sha256=authenticated_peer.certificate_sha256,
                spiffe_id=authenticated_peer.spiffe_id,
            )
        except Exception:
            self._receipts.mark_unknown(
                certificate_sha256=authenticated_peer.certificate_sha256,
                delivery_id=delivery_id, envelope_sha256=envelope_digest,
            )
            raise PermissionError("observer_transport_peer_not_authorized") from None
        if (not isinstance(scope, AuthorizedObserverAttempt)
                or scope.attempt_id != evidence.lifecycle_attempt_id
                or scope.signing_key_id != evidence.signing_key_id):
            self._receipts.mark_unknown(
                certificate_sha256=authenticated_peer.certificate_sha256,
                delivery_id=delivery_id, envelope_sha256=envelope_digest,
            )
            raise PermissionError("observer_transport_scope_mismatch")
        # Owner ID comes only from the trusted identity registry, never envelope.
        try:
            verified = self._verifier.verify(
                evidence=evidence, owner_id=scope.owner_id, attempt_id=scope.attempt_id,
            )
            receipt = {
                "lifecycle_attempt_id": verified.lifecycle_attempt_id,
                "lifecycle_version": verified.lifecycle_version,
                "payload_digest": verified.payload_digest,
            }
            self._receipts.finish(
                certificate_sha256=authenticated_peer.certificate_sha256,
                delivery_id=delivery_id, envelope_sha256=envelope_digest,
                receipt=receipt,
            )
            return receipt
        except Exception:
            self._receipts.mark_unknown(
                certificate_sha256=authenticated_peer.certificate_sha256,
                delivery_id=delivery_id, envelope_sha256=envelope_digest,
            )
            raise

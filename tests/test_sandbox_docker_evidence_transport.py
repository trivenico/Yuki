"""mTLS-bound Docker evidence ingress tests; authored, not run."""
import unittest
import tempfile
import json
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from core.sandbox_attestation_challenges import SandboxAttestationChallenge
from core.sandbox_docker_host_observer import DockerHostObservationEvidence
from core.sandbox_docker_signer import SignedDockerObservation
from core.sandbox_docker_evidence_transport import (
    AuthenticatedDockerEvidenceIngress,
    AuthenticatedObserverPeer,
    AuthorizedObserverAttempt,
    encode_docker_evidence,
)
from core.sandbox_docker_delivery_receipts import SQLiteDockerEvidenceDeliveryReceipts, DeliveryReceiptConflict


class _IdentityRegistry:
    def __init__(self, scope):
        self.scope = scope
        self.calls = []

    def authorize(self, *, certificate_sha256, spiffe_id):
        self.calls.append((certificate_sha256, spiffe_id))
        return self.scope


class AuthenticatedDockerEvidenceIngressTests(unittest.TestCase):
    def setUp(self):
        self.peer = AuthenticatedObserverPeer(
            certificate_sha256="a" * 64,
            spiffe_id="spiffe://yuki.example/yuki/observer/host-1",
        )
        self.challenge = SandboxAttestationChallenge(
            nonce="b" * 64, manifest_digest="c" * 64,
            runtime_instance_id="d" * 64, process_pid=1234,
            process_start_time_ticks=5678,
            host_boot_id="01234567-89ab-cdef-0123-456789abcdef",
            issued_at_unix=100, expires_at_unix=130,
        )
        self.evidence = DockerHostObservationEvidence(
            challenge=self.challenge,
            signed_observation=SignedDockerObservation(
                payload=b'{"signed":true}', signature=b"s" * 64,
                payload_digest=__import__("hashlib").sha256(b'{"signed":true}').hexdigest(),
            ),
            lifecycle_attempt_id="attempt-1", lifecycle_version=3,
            signing_key_id="observer-key",
        )
        self.scope = AuthorizedObserverAttempt(
            owner_id="owner-from-registry", attempt_id="attempt-1",
            signing_key_id="observer-key",
        )
        self.registry = _IdentityRegistry(self.scope)
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.receipts = SQLiteDockerEvidenceDeliveryReceipts(
            Path(self.temp.name) / "delivery-receipts.db",
        )
        self.verifier = Mock()
        self.verifier._challenge_store = SimpleNamespace(
            database_path=str(Path(self.temp.name) / "delivery-receipts.db"),
        )
        self.verifier.verify.side_effect = self._verify_and_commit_receipt
        self.ingress = AuthenticatedDockerEvidenceIngress(
            identities=self.registry, verifier=self.verifier, receipts=self.receipts,
        )
        self.delivery_id = "delivery-identifier-0001"

    def _verify_and_commit_receipt(self, **kwargs):
        receipt = SimpleNamespace(
            lifecycle_attempt_id="attempt-1", lifecycle_version=3,
            payload_digest=self.evidence.signed_observation.payload_digest,
        )
        with sqlite3.connect(self.receipts.database_path) as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                UPDATE sandbox_docker_delivery_receipts
                SET status='accepted', receipt_json=?, updated_at_unix=?
                WHERE certificate_sha256=? AND delivery_id=?
                  AND envelope_sha256=? AND status='started'
            """, (
                json.dumps({
                    "lifecycle_attempt_id": receipt.lifecycle_attempt_id,
                    "lifecycle_version": receipt.lifecycle_version,
                    "payload_digest": receipt.payload_digest,
                }, sort_keys=True, separators=(",", ":")),
                int(time.time()), kwargs["delivery_certificate_sha256"],
                kwargs["delivery_id"], kwargs["delivery_envelope_sha256"],
            ))
        return receipt

    def test_round_trip_uses_registry_owner_not_request_envelope(self):
        envelope = encode_docker_evidence(self.evidence)
        result = self.ingress.receive(
            authenticated_peer=self.peer, envelope=envelope, delivery_id=self.delivery_id,
        )
        self.assertEqual(result["lifecycle_attempt_id"], "attempt-1")
        self.assertEqual(self.registry.calls, [
            ("a" * 64, "spiffe://yuki.example/yuki/observer/host-1"),
        ])
        kwargs = self.verifier.verify.call_args.kwargs
        self.assertEqual(kwargs["owner_id"], "owner-from-registry")
        self.assertEqual(kwargs["attempt_id"], "attempt-1")
        self.assertEqual(kwargs["evidence"].signed_observation.payload, b'{"signed":true}')

    def test_untrusted_transport_identity_object_is_rejected(self):
        with self.assertRaisesRegex(PermissionError, "mutual_tls_identity_required"):
            self.ingress.receive(authenticated_peer=object(), envelope=encode_docker_evidence(self.evidence), delivery_id=self.delivery_id)
        self.registry.authorize = Mock()
        self.registry.authorize.assert_not_called()

    def test_identity_scope_cannot_select_another_attempt_or_key(self):
        self.registry.scope = AuthorizedObserverAttempt(
            owner_id="owner-from-registry", attempt_id="different-attempt",
            signing_key_id="observer-key",
        )
        with self.assertRaisesRegex(PermissionError, "scope_mismatch"):
            self.ingress.receive(authenticated_peer=self.peer, envelope=encode_docker_evidence(self.evidence), delivery_id=self.delivery_id)
        self.verifier.verify.assert_not_called()

    def test_oversized_or_noncanonical_envelopes_fail_before_authorization(self):
        with self.assertRaisesRegex(ValueError, "envelope_size_invalid"):
            self.ingress.receive(authenticated_peer=self.peer, envelope=b"x" * (96 * 1024 + 1), delivery_id=self.delivery_id)
        self.assertEqual(self.registry.calls, [])

    def test_exact_retry_returns_receipt_without_reverifying(self):
        envelope = encode_docker_evidence(self.evidence)
        first = self.ingress.receive(
            authenticated_peer=self.peer, envelope=envelope, delivery_id=self.delivery_id,
        )
        second = self.ingress.receive(
            authenticated_peer=self.peer, envelope=envelope, delivery_id=self.delivery_id,
        )
        self.assertEqual(first, second)
        self.verifier.verify.assert_called_once()

    def test_delivery_id_reuse_with_different_payload_is_rejected(self):
        envelope = encode_docker_evidence(self.evidence)
        self.ingress.receive(
            authenticated_peer=self.peer, envelope=envelope, delivery_id=self.delivery_id,
        )
        changed = envelope.replace(b'"lifecycle_version":3', b'"lifecycle_version":4')
        with self.assertRaisesRegex(PermissionError, "delivery_conflict"):
            self.ingress.receive(
                authenticated_peer=self.peer, envelope=changed, delivery_id=self.delivery_id,
            )
        self.verifier.verify.assert_called_once()

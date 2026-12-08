import tempfile
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:
    Ed25519PrivateKey = None

from automation.signed_delegation import (
    DelegationEnvelopeError, DelegationReplayStore,
    Ed25519DelegationSigner, Ed25519DelegationVerifier,
    SignedDelegationStore, DelegationExecutionReceiptStore,
)


@unittest.skipIf(Ed25519PrivateKey is None, "cryptography extra is not installed")
class SignedDelegationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
        self.private = Ed25519PrivateKey.generate()
        self.signer = Ed25519DelegationSigner(
            issuer_id="jarvis", key_id="jarvis-ed25519-v1",
            private_key=self.private,
        )
        self.replays = DelegationReplayStore(
            str(Path(self.tmp.name) / "delegation.sqlite3")
        )
        self.verifier = Ed25519DelegationVerifier(
            resolve_public_key=lambda owner, issuer, key_id: (
                self.private.public_key()
                if (owner, issuer, key_id) == ("owner-1", "jarvis", "jarvis-ed25519-v1")
                else (_ for _ in ()).throw(KeyError("unknown key"))
            ),
            replay_store=self.replays, clock=lambda: self.now,
        )
        self.payload = b'{"action":"review","task_id":"task-123"}'
        self.envelope = self.issue()

    def issue(self, **kwargs):
        values = {
            "recipient_id": "reviewer-agent",
            "owner_id": "owner-1",
            "task_id": "task-123",
            "action_id": "independent-review",
            "permission_scope": ("agent:review:execute", "evidence:read"),
            "payload": self.payload,
            "idempotency_key": "review-task-123",
            "audience": "yuki-specialist-worker",
            "ttl": timedelta(minutes=5),
            "now": self.now,
        }
        values.update(kwargs)
        return self.signer.issue(**values)

    def verify(self, envelope=None, **kwargs):
        values = {
            "recipient_id": "reviewer-agent",
            "owner_id": "owner-1",
            "task_id": "task-123",
            "action_id": "independent-review",
            "audience": "yuki-specialist-worker",
            "required_permission": "agent:review:execute",
            "payload": self.payload,
        }
        values.update(kwargs)
        return self.verifier.verify_and_consume(envelope or self.envelope, **values)

    def test_valid_envelope_verifies_once(self):
        self.verify()
        with self.assertRaisesRegex(DelegationEnvelopeError, "replay"):
            self.verify()

    def test_modified_signed_fields_are_rejected(self):
        changed = replace(self.envelope, recipient_id="other-agent")
        with self.assertRaisesRegex(DelegationEnvelopeError, "recipient_mismatch"):
            self.verify(changed)

    def test_modified_signature_is_rejected(self):
        changed = replace(self.envelope, signature="A" * len(self.envelope.signature))
        with self.assertRaisesRegex(DelegationEnvelopeError, "signature_invalid"):
            self.verify(changed)

    def test_payload_mismatch_is_rejected_before_consumption(self):
        with self.assertRaisesRegex(DelegationEnvelopeError, "payload_mismatch"):
            self.verify(payload=b'{"action":"delete"}')
        self.verify()

    def test_owner_task_and_action_are_bound(self):
        for field, value in (
            ("owner_id", "owner-2"),
            ("task_id", "task-456"),
            ("action_id", "other-action"),
        ):
            with self.subTest(field=field):
                with self.assertRaises(DelegationEnvelopeError):
                    self.verify(**{field: value})

    def test_wrong_audience_is_rejected(self):
        with self.assertRaisesRegex(DelegationEnvelopeError, "audience_mismatch"):
            self.verify(audience="other-worker")

    def test_permission_scope_must_match_authoritative_task_policy_exactly(self):
        with self.assertRaisesRegex(DelegationEnvelopeError, "scope_mismatch"):
            self.verify(expected_permission_scope=(
                "agent:review:execute", "evidence:read",
            ))

    def test_permission_scope_does_not_grant_unlisted_action(self):
        with self.assertRaisesRegex(DelegationEnvelopeError, "scope_mismatch"):
            self.verify(required_permission="system:admin")

    def test_expired_and_overlong_envelopes_are_rejected(self):
        self.now += timedelta(minutes=6)
        with self.assertRaisesRegex(DelegationEnvelopeError, "expired"):
            self.verify()
        with self.assertRaisesRegex(DelegationEnvelopeError, "ttl"):
            self.issue(ttl=timedelta(hours=1))

    def test_future_issued_envelope_is_rejected(self):
        future = self.issue(now=self.now + timedelta(minutes=2))
        with self.assertRaisesRegex(DelegationEnvelopeError, "not_yet_valid"):
            self.verify(future)

    def test_unknown_issuer_key_fails_closed(self):
        unknown = replace(self.envelope, key_id="unknown-key-v1")
        with self.assertRaisesRegex(DelegationEnvelopeError, "signature_invalid"):
            self.verify(unknown)

    def test_nonce_replay_is_persisted_across_store_instances(self):
        self.verify()
        second = DelegationReplayStore(
            str(Path(self.tmp.name) / "delegation.sqlite3")
        )
        verifier = Ed25519DelegationVerifier(
            resolve_public_key=lambda _owner, _issuer, _key_id: self.private.public_key(),
            replay_store=second, clock=lambda: self.now,
        )
        with self.assertRaisesRegex(DelegationEnvelopeError, "replay"):
            verifier.verify_and_consume(
                self.envelope, recipient_id="reviewer-agent",
                owner_id="owner-1", task_id="task-123",
                action_id="independent-review", audience="yuki-specialist-worker",
                required_permission="agent:review:execute", payload=self.payload,
            )

    def test_signed_envelope_store_round_trips_owner_scoped_record(self):
        store = SignedDelegationStore(str(Path(self.tmp.name) / "envelopes.sqlite3"))
        store.put(self.envelope, created_at=self.now)
        loaded = store.get(owner_id="owner-1", task_id="task-123")
        self.assertEqual(loaded, self.envelope)
        store.put(self.envelope, created_at=self.now)

    def test_signed_envelope_store_rejects_conflicting_task_signature(self):
        store = SignedDelegationStore(str(Path(self.tmp.name) / "envelopes.sqlite3"))
        store.put(self.envelope, created_at=self.now)
        replacement = self.issue()
        with self.assertRaisesRegex(DelegationEnvelopeError, "already_signed"):
            store.put(replacement, created_at=self.now)

    def test_signed_envelope_store_is_owner_scoped_and_immutable(self):
        store = SignedDelegationStore(str(Path(self.tmp.name) / "envelopes.sqlite3"))
        store.put(self.envelope, created_at=self.now)
        with self.assertRaisesRegex(DelegationEnvelopeError, "not_found"):
            store.get(owner_id="owner-2", task_id="task-123")
        import sqlite3
        with sqlite3.connect(store.database_path) as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "immutable"):
                db.execute(
                    "UPDATE signed_delegations SET envelope_json='{}' "
                    "WHERE owner_id=? AND task_id=?",
                    ("owner-1", "task-123"),
                )
            with self.assertRaisesRegex(sqlite3.IntegrityError, "delete_forbidden"):
                db.execute(
                    "DELETE FROM signed_delegations WHERE owner_id=? AND task_id=?",
                    ("owner-1", "task-123"),
                )

    def test_execution_receipt_is_at_most_once_and_terminal(self):
        store = DelegationExecutionReceiptStore(
            str(Path(self.tmp.name) / "execution-receipts.sqlite3")
        )
        digest = store.begin(
            self.envelope, worker_id="worker-1", started_at=self.now,
        )
        receipt = store.get(owner_id="owner-1", task_id="task-123")
        self.assertEqual(receipt["state"], "started")
        self.assertEqual(receipt["worker_id"], "worker-1")
        self.assertEqual(receipt["envelope_sha256"], digest)
        with self.assertRaisesRegex(DelegationEnvelopeError, "already_started"):
            store.begin(self.envelope, worker_id="worker-2", started_at=self.now)
        result_digest = hashlib.sha256(b"bounded result").hexdigest()
        store.finish(
            owner_id="owner-1", task_id="task-123",
            envelope_sha256=digest, state="completed",
            finished_at=self.now, result_sha256=result_digest,
        )
        self.assertEqual(
            store.get(owner_id="owner-1", task_id="task-123")["state"],
            "completed",
        )
        with self.assertRaisesRegex(DelegationEnvelopeError, "already_started"):
            store.begin(self.envelope, worker_id="worker-3", started_at=self.now)
        with self.assertRaisesRegex(DelegationEnvelopeError, "not_started"):
            store.finish(
                owner_id="owner-1", task_id="task-123",
                envelope_sha256=digest, state="failed", finished_at=self.now,
            )

    def test_execution_receipt_rejects_wrong_digest_and_invalid_transition(self):
        store = DelegationExecutionReceiptStore(
            str(Path(self.tmp.name) / "execution-receipts.sqlite3")
        )
        digest = store.begin(self.envelope, worker_id="worker-1", started_at=self.now)
        with self.assertRaisesRegex(DelegationEnvelopeError, "not_started"):
            store.finish(
                owner_id="owner-1", task_id="task-123",
                envelope_sha256="0" * 64, state="failed", finished_at=self.now,
            )
        store.finish(
            owner_id="owner-1", task_id="task-123",
            envelope_sha256=digest, state="interrupted", finished_at=self.now,
            error_code="worker_crashed",
        )
        with self.assertRaisesRegex(DelegationEnvelopeError, "already_started"):
            store.begin(self.envelope, worker_id="worker-retry", started_at=self.now)

    def test_preview_verification_does_not_consume_nonce(self):
        self.verify(consume=False)
        self.verify()


if __name__ == "__main__":
    unittest.main()

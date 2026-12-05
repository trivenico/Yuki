import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

try:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
except ImportError:
    Ed25519PrivateKey = None

from automation.agent_identity_registry import AgentIdentityError, AgentIdentityRegistry
from automation.signed_delegation import (
    DelegationEnvelopeError, DelegationReplayStore,
    Ed25519DelegationSigner, Ed25519DelegationVerifier,
    SignedDelegationStore, DelegationExecutionReceiptStore,
    build_worker_delegation_verifier,
)


@unittest.skipIf(Ed25519PrivateKey is None, "cryptography extra is not installed")
class AgentIdentityRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = str(Path(self.tmp.name) / "identities.sqlite3")
        self.authorized = True
        self.calls = []
        def authorize(actor, owner, action):
            self.calls.append((actor, owner, action))
            return self.authorized
        self.registry = AgentIdentityRegistry(
            self.path, authorize=authorize,
            clock=lambda: datetime(2026, 12, 5, tzinfo=timezone.utc),
        )
        self.key1 = Ed25519PrivateKey.generate()
        self.key2 = Ed25519PrivateKey.generate()

    def register(self, key_id, key):
        self.registry.register(
            owner_id="owner-1", agent_id="jarvis", key_id=key_id,
            public_key=key.public_key(), actor_id="owner-1", confirm=True,
        )

    def test_registration_requires_explicit_confirmation_and_owner_authority(self):
        with self.assertRaisesRegex(AgentIdentityError, "confirmation"):
            self.registry.register(
                owner_id="owner-1", agent_id="jarvis", key_id="key-v1",
                public_key=self.key1.public_key(), actor_id="owner-1",
            )
        self.authorized = False
        with self.assertRaisesRegex(AgentIdentityError, "not_authorized"):
            self.register("key-v1", self.key1)

    def test_key_rotation_retains_old_key_and_switches_active(self):
        self.register("key-v1", self.key1)
        self.registry.activate(
            owner_id="owner-1", agent_id="jarvis", key_id="key-v1",
            actor_id="owner-1", confirm=True,
        )
        self.register("key-v2", self.key2)
        with self.assertRaisesRegex(AgentIdentityError, "key_rotation_proof_required"):
            self.registry.activate(
                owner_id="owner-1", agent_id="jarvis", key_id="key-v2",
                actor_id="owner-1", confirm=True,
            )
        from cryptography.hazmat.primitives import serialization
        def raw(public_key):
            return public_key.public_bytes(
                encoding=serialization.Encoding.Raw,
                format=serialization.PublicFormat.Raw,
            )
        self.assertEqual(
            raw(self.registry.resolve_public_key("owner-1", "jarvis", "key-v1")),
            raw(self.key1.public_key()),
        )
        self.assertEqual(
            raw(self.registry.resolve_public_key("owner-1", "jarvis", "key-v2")),
            raw(self.key2.public_key()),
        )
        self.assertEqual(
            [item["state"] for item in self.registry.inventory(
                owner_id="owner-1", agent_id="jarvis"
            )],
            ["active", "retired"],
        )

    def test_two_key_rotation_requires_both_proofs_owner_approval_and_is_single_use(self):
        self.register("key-v1", self.key1)
        self.registry.activate(
            owner_id="owner-1", agent_id="jarvis", key_id="key-v1",
            actor_id="owner-1", confirm=True,
        )
        self.register("key-v2", self.key2)
        challenge, expires_at = self.registry.begin_rotation(
            owner_id="owner-1", agent_id="jarvis",
            old_key_id="key-v1", new_key_id="key-v2",
            actor_id="owner-1", confirm=True,
        )
        proof = self.registry.rotation_proof_bytes(
            owner_id="owner-1", agent_id="jarvis",
            old_key_id="key-v1", new_key_id="key-v2",
            challenge=challenge,
        )
        old_signature = self.key1.sign(proof)
        new_signature = self.key2.sign(proof)
        with self.assertRaisesRegex(AgentIdentityError, "explicit_confirmation"):
            self.registry.complete_rotation(
                owner_id="owner-1", agent_id="jarvis",
                old_key_id="key-v1", new_key_id="key-v2",
                challenge=challenge, old_signature=old_signature,
                new_signature=new_signature, actor_id="owner-1",
            )
        with self.assertRaisesRegex(AgentIdentityError, "rotation_proof_invalid"):
            self.registry.complete_rotation(
                owner_id="owner-1", agent_id="jarvis",
                old_key_id="key-v1", new_key_id="key-v2",
                challenge=challenge, old_signature=b"\\x00" * 64,
                new_signature=new_signature, actor_id="owner-1", confirm=True,
            )
        self.registry.complete_rotation(
            owner_id="owner-1", agent_id="jarvis",
            old_key_id="key-v1", new_key_id="key-v2",
            challenge=challenge, old_signature=old_signature,
            new_signature=new_signature, actor_id="owner-1", confirm=True,
        )
        inventory = self.registry.inventory(owner_id="owner-1", agent_id="jarvis")
        states = {item["key_id"]: item["state"] for item in inventory}
        self.assertEqual(states, {"key-v1": "retired", "key-v2": "active"})
        with sqlite3.connect(self.path) as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM agent_key_rotation_events"
            ).fetchone()[0], 1)
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM agent_key_rotations"
            ).fetchone()[0], 0)
        with self.assertRaisesRegex(AgentIdentityError, "rotation_challenge_unavailable"):
            self.registry.complete_rotation(
                owner_id="owner-1", agent_id="jarvis",
                old_key_id="key-v1", new_key_id="key-v2",
                challenge=challenge, old_signature=old_signature,
                new_signature=new_signature, actor_id="owner-1", confirm=True,
            )

    def test_rotated_key_is_not_authorized_for_new_delegations(self):
        self.register("key-v1", self.key1)
        self.registry.activate(
            owner_id="owner-1", agent_id="jarvis", key_id="key-v1",
            actor_id="owner-1", confirm=True,
        )
        self.register("key-v2", self.key2)
        challenge, _ = self.registry.begin_rotation(
            owner_id="owner-1", agent_id="jarvis",
            old_key_id="key-v1", new_key_id="key-v2",
            actor_id="owner-1", confirm=True,
        )
        proof = self.registry.rotation_proof_bytes(
            owner_id="owner-1", agent_id="jarvis",
            old_key_id="key-v1", new_key_id="key-v2", challenge=challenge,
        )
        self.registry.complete_rotation(
            owner_id="owner-1", agent_id="jarvis",
            old_key_id="key-v1", new_key_id="key-v2",
            challenge=challenge, old_signature=self.key1.sign(proof),
            new_signature=self.key2.sign(proof), actor_id="owner-1", confirm=True,
        )
        with self.assertRaisesRegex(AgentIdentityError, "active_signing_key_unavailable"):
            self.registry.resolve_active_public_key("owner-1", "jarvis", "key-v1")
        self.registry.resolve_active_public_key("owner-1", "jarvis", "key-v2")

    def test_revoking_rotation_key_cancels_pending_challenge(self):
        self.register("key-v1", self.key1)
        self.registry.activate(
            owner_id="owner-1", agent_id="jarvis", key_id="key-v1",
            actor_id="owner-1", confirm=True,
        )
        self.register("key-v2", self.key2)
        challenge, _ = self.registry.begin_rotation(
            owner_id="owner-1", agent_id="jarvis",
            old_key_id="key-v1", new_key_id="key-v2",
            actor_id="owner-1", confirm=True,
        )
        self.registry.revoke(
            owner_id="owner-1", agent_id="jarvis", key_id="key-v2",
            actor_id="owner-1", confirm=True,
        )
        proof = self.registry.rotation_proof_bytes(
            owner_id="owner-1", agent_id="jarvis",
            old_key_id="key-v1", new_key_id="key-v2", challenge=challenge,
        )
        with self.assertRaisesRegex(AgentIdentityError, "rotation_challenge_unavailable"):
            self.registry.complete_rotation(
                owner_id="owner-1", agent_id="jarvis",
                old_key_id="key-v1", new_key_id="key-v2",
                challenge=challenge, old_signature=self.key1.sign(proof),
                new_signature=self.key2.sign(proof), actor_id="owner-1", confirm=True,
            )

    def test_rotation_rejects_cross_owner_or_missing_new_key_proof(self):
        self.register("key-v1", self.key1)
        self.registry.activate(
            owner_id="owner-1", agent_id="jarvis", key_id="key-v1",
            actor_id="owner-1", confirm=True,
        )
        self.register("key-v2", self.key2)
        challenge, _ = self.registry.begin_rotation(
            owner_id="owner-1", agent_id="jarvis",
            old_key_id="key-v1", new_key_id="key-v2",
            actor_id="owner-1", confirm=True,
        )
        proof = self.registry.rotation_proof_bytes(
            owner_id="owner-1", agent_id="jarvis",
            old_key_id="key-v1", new_key_id="key-v2", challenge=challenge,
        )
        with self.assertRaisesRegex(AgentIdentityError, "rotation_proof_invalid"):
            self.registry.complete_rotation(
                owner_id="owner-1", agent_id="jarvis",
                old_key_id="key-v1", new_key_id="key-v2",
                challenge=challenge, old_signature=self.key1.sign(proof),
                new_signature=self.key1.sign(proof), actor_id="owner-1", confirm=True,
            )
        with self.assertRaisesRegex(AgentIdentityError, "rotation_challenge_unavailable"):
            self.registry.complete_rotation(
                owner_id="owner-2", agent_id="jarvis",
                old_key_id="key-v1", new_key_id="key-v2",
                challenge=challenge, old_signature=self.key1.sign(proof),
                new_signature=self.key2.sign(proof), actor_id="owner-2", confirm=True,
            )

    def test_key_revocation_is_recorded_in_append_only_audit(self):
        self.register("key-v1", self.key1)
        self.registry.revoke(
            owner_id="owner-1", agent_id="jarvis", key_id="key-v1",
            actor_id="owner-1", confirm=True,
        )
        with sqlite3.connect(self.path) as db:
            event = db.execute(
                "SELECT owner_id,agent_id,key_id,actor_id FROM agent_key_revocation_events"
            ).fetchone()
            self.assertEqual(event, ("owner-1", "jarvis", "key-v1", "owner-1"))
            with self.assertRaisesRegex(sqlite3.IntegrityError, "agent_revocation_event_immutable"):
                db.execute("UPDATE agent_key_revocation_events SET actor_id='attacker'")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "agent_revocation_event_immutable"):
                db.execute("DELETE FROM agent_key_revocation_events")

    def test_revoked_key_is_never_resolved(self):
        self.register("key-v1", self.key1)
        self.registry.activate(
            owner_id="owner-1", agent_id="jarvis", key_id="key-v1",
            actor_id="owner-1", confirm=True,
        )
        self.registry.revoke(
            owner_id="owner-1", agent_id="jarvis", key_id="key-v1",
            actor_id="owner-1", confirm=True,
        )
        with self.assertRaisesRegex(AgentIdentityError, "unavailable"):
            self.registry.resolve_public_key("owner-1", "jarvis", "key-v1")

    def test_owner_scope_prevents_cross_owner_key_resolution(self):
        self.register("key-v1", self.key1)
        with self.assertRaisesRegex(AgentIdentityError, "unavailable"):
            self.registry.resolve_public_key("owner-2", "jarvis", "key-v1")

    def test_revoked_key_id_cannot_be_re_registered(self):
        self.register("key-v1", self.key1)
        self.registry.revoke(
            owner_id="owner-1", agent_id="jarvis", key_id="key-v1",
            actor_id="owner-1", confirm=True,
        )
        with self.assertRaisesRegex(AgentIdentityError, "already_registered"):
            self.register("key-v1", self.key1)

    def test_registry_resolver_verifies_envelopes_and_revocation_takes_effect(self):
        self.register("jarvis-v1", self.key1)
        self.registry.activate(
            owner_id="owner-1", agent_id="jarvis", key_id="jarvis-v1",
            actor_id="owner-1", confirm=True,
        )
        signer = Ed25519DelegationSigner(
            issuer_id="jarvis", key_id="jarvis-v1", private_key=self.key1,
        )
        replay_store = DelegationReplayStore(
            str(Path(self.tmp.name) / "replay.sqlite3")
        )
        verifier = Ed25519DelegationVerifier(
            resolve_public_key=self.registry.resolve_public_key,
            replay_store=replay_store,
            clock=lambda: datetime(2026, 12, 5, tzinfo=timezone.utc),
        )
        def envelope():
            return signer.issue(
                recipient_id="reviewer-agent", owner_id="owner-1",
                task_id="task-123", action_id="independent-review",
                permission_scope=("agent:review:execute",),
                payload=b'{"task":"review"}', idempotency_key="review-123",
                audience="yuki-specialist-worker",
                now=datetime(2026, 12, 5, tzinfo=timezone.utc),
            )
        def verify(value):
            verifier.verify_and_consume(
                value, recipient_id="reviewer-agent", owner_id="owner-1",
                task_id="task-123", action_id="independent-review",
                audience="yuki-specialist-worker",
                required_permission="agent:review:execute",
                payload=b'{"task":"review"}',
            )
        verify(envelope())
        self.registry.revoke(
            owner_id="owner-1", agent_id="jarvis", key_id="jarvis-v1",
            actor_id="owner-1", confirm=True,
        )
        with self.assertRaisesRegex(DelegationEnvelopeError, "signature_invalid"):
            verify(envelope())

    def test_revoked_key_state_is_terminal_even_at_database_boundary(self):
        self.register("key-v1", self.key1)
        self.registry.revoke(
            owner_id="owner-1", agent_id="jarvis", key_id="key-v1",
            actor_id="owner-1", confirm=True,
        )
        with sqlite3.connect(self.path) as db:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "state_transition_invalid"):
                db.execute(
                    "UPDATE agent_signing_keys SET state='active' "
                    "WHERE owner_id=? AND agent_id=? AND key_id=?",
                    ("owner-1", "jarvis", "key-v1"),
                )

    def test_worker_verifier_uses_authoritative_owner_and_task_policy(self):
        self.register("jarvis-v1", self.key1)
        self.registry.activate(
            owner_id="owner-1", agent_id="jarvis", key_id="jarvis-v1",
            actor_id="owner-1", confirm=True,
        )
        steps = [{
            "name": "review", "action": "emit",
            "argument": "Review the bounded task", "requires_approval": False,
        }]
        import json
        payload = json.dumps(
            steps, sort_keys=True, separators=(",", ":"),
            ensure_ascii=False, allow_nan=False,
        ).encode("utf-8")
        signer = Ed25519DelegationSigner(
            issuer_id="jarvis", key_id="jarvis-v1", private_key=self.key1,
        )
        now = datetime(2026, 12, 5, tzinfo=timezone.utc)
        envelope = signer.issue(
            recipient_id="research", owner_id="owner-1", task_id="task-123",
            action_id="emit", permission_scope=("web:read",),
            payload=payload, idempotency_key="plan:collect",
            audience="yuki-specialist-worker", now=now,
        )
        envelopes = SignedDelegationStore(
            str(Path(self.tmp.name) / "envelopes.sqlite3")
        )
        envelopes.put(envelope, created_at=now)
        shared_journal = str(Path(self.tmp.name) / "delegation-journal.sqlite3")
        replay = DelegationReplayStore(shared_journal)
        callback = build_worker_delegation_verifier(
            envelope_store=envelopes, identity_registry=self.registry,
            replay_store=replay, owner_for_task=lambda task_id: "owner-1",
            permission_scope_for_task=lambda task_id: ("web:read",),
            execution_receipts=DelegationExecutionReceiptStore(
                shared_journal
            ),
            clock=lambda: now,
        )
        task = type("Task", (), {"task_id": "task-123", "steps": steps})()
        callback(task, "research")
        with self.assertRaisesRegex(DelegationEnvelopeError, "already_started"):
            callback(task, "research")

    def test_worker_verifier_rejects_owner_from_untrusted_task_context(self):
        self.register("jarvis-v1", self.key1)
        self.registry.activate(
            owner_id="owner-1", agent_id="jarvis", key_id="jarvis-v1",
            actor_id="owner-1", confirm=True,
        )
        signer = Ed25519DelegationSigner(
            issuer_id="jarvis", key_id="jarvis-v1", private_key=self.key1,
        )
        now = datetime(2026, 12, 5, tzinfo=timezone.utc)
        steps = [{"name": "review", "action": "emit", "argument": "review"}]
        import json
        payload = json.dumps(steps, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=False, allow_nan=False).encode("utf-8")
        envelope = signer.issue(
            recipient_id="research", owner_id="owner-1", task_id="task-123",
            action_id="emit", permission_scope=("web:read",), payload=payload,
            idempotency_key="plan:collect", audience="yuki-specialist-worker", now=now,
        )
        envelopes = SignedDelegationStore(str(Path(self.tmp.name) / "envelopes.sqlite3"))
        envelopes.put(envelope, created_at=now)
        shared_journal = str(Path(self.tmp.name) / "delegation-journal.sqlite3")
        callback = build_worker_delegation_verifier(
            envelope_store=envelopes, identity_registry=self.registry,
            replay_store=DelegationReplayStore(shared_journal),
            owner_for_task=lambda task_id: "owner-2",
            permission_scope_for_task=lambda task_id: ("web:read",),
            execution_receipts=DelegationExecutionReceiptStore(
                shared_journal
            ),
            clock=lambda: now,
        )
        task = type("Task", (), {"task_id": "task-123", "steps": steps})()
        with self.assertRaisesRegex(DelegationEnvelopeError, "not_found"):
            callback(task, "research")

    def test_key_material_and_identity_are_immutable(self):
        self.register("key-v1", self.key1)
        with sqlite3.connect(self.path) as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "UPDATE agent_signing_keys SET public_key=? "
                    "WHERE owner_id=? AND agent_id=? AND key_id=?",
                    (b"x" * 32, "owner-1", "jarvis", "key-v1"),
                )
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "DELETE FROM agent_signing_keys WHERE owner_id=?",
                    ("owner-1",),
                )


if __name__ == "__main__":
    unittest.main()

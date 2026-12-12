"""Tests for independently signed immutable task-event checkpoints."""
import hashlib
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import threading

from core.task_event_checkpoint_archive import TaskEventCheckpointArchiver
from core.task_event_archive_worker import TaskEventArchiveWorker
from core.task_event_signing import (
    OSKeyringEd25519Signer, OSKeyringTaskEventKeyProvider,
    PinnedEd25519Verifier, TaskEventKeyStoreError,
)
from yuki_agent_runtime import TaskStore


class TestSigner:
    key_id = "test-task-event-key"

    def sign(self, payload: bytes) -> bytes:
        return hashlib.sha256(b"test-public-key" + payload).digest()


class TestVerifier:
    def verify(self, *, key_id: str, payload: bytes, signature: bytes) -> bool:
        return (
            key_id == TestSigner.key_id
            and signature == hashlib.sha256(b"test-public-key" + payload).digest()
        )


class MemoryImmutableTaskArchive:
    supports_immutable_retention = True

    def __init__(self):
        self.objects = {}

    def put_immutable(self, *, object_key, content, retention_until, content_sha256, metadata):
        digest = hashlib.sha256(content).hexdigest()
        if digest != content_sha256:
            raise ValueError("provided digest mismatch")
        existing = self.objects.get(object_key)
        if existing is not None and existing["content"] != content:
            raise ValueError("immutable object conflict")
        if existing is None:
            existing = {
                "content": content,
                "version_id": "immutable-v1",
                "retention_until": retention_until.isoformat(),
                "archived_at": datetime.now(timezone.utc).isoformat(),
                "content_sha256": digest,
                "write_mode": "create_only",
                "retention_enforced": True,
                "retention_mode": "compliance",
            }
            self.objects[object_key] = existing
        return {
            "object_key": object_key,
            "version_id": existing["version_id"],
            "content_sha256": existing["content_sha256"],
            "retention_until": existing["retention_until"],
            "archived_at": existing["archived_at"],
            "write_mode": existing["write_mode"],
            "retention_enforced": existing["retention_enforced"],
            "retention_mode": existing["retention_mode"],
        }

    def get_retention_metadata(self, *, object_key, version_id):
        item = self.objects[object_key]
        if item["version_id"] != version_id:
            raise KeyError("version not found")
        return {
            "object_key": object_key,
            "version_id": version_id,
            "retention_mode": item["retention_mode"],
            "retention_enforced": item["retention_enforced"],
            "retention_until": item["retention_until"],
        }

    def get(self, *, object_key, version_id):
        item = self.objects[object_key]
        if item["version_id"] != version_id:
            raise KeyError("version not found")
        return item["content"]


class MemoryKeyringBackend:
    def __init__(self):
        self.values = {}

    def get_password(self, service, username):
        return self.values.get((service, username))

    def set_password(self, service, username, password):
        self.values[(service, username)] = password


class TaskEventSigningTests(unittest.TestCase):
    def test_os_keyring_signer_and_independently_pinned_verifier(self):
        backend = MemoryKeyringBackend()
        provider = OSKeyringTaskEventKeyProvider(
            service_name="test-yuki", key_id="test-event-key", backend=backend,
        )
        with self.assertRaisesRegex(TaskEventKeyStoreError, "not_initialized"):
            provider.load_private_key()
        public_key = provider.initialize()
        signer = OSKeyringEd25519Signer(provider=provider)
        verifier = PinnedEd25519Verifier(
            trusted_public_keys={"test-event-key": public_key},
        )
        payload = b"canonical task event checkpoint"
        signature = signer.sign(payload)
        self.assertTrue(verifier.verify(
            key_id="test-event-key", payload=payload, signature=signature,
        ))
        self.assertFalse(verifier.verify(
            key_id="untrusted-key", payload=payload, signature=signature,
        ))
        self.assertFalse(verifier.verify(
            key_id="test-event-key", payload=payload + b"tampered", signature=signature,
        ))
        restarted = OSKeyringTaskEventKeyProvider(
            service_name="test-yuki", key_id="test-event-key", backend=backend,
        )
        self.assertEqual(restarted.export_public_key(), public_key)
        self.assertEqual(
            OSKeyringEd25519Signer(provider=restarted).sign(payload) != signature,
            False,
        )

    def test_key_provider_does_not_repair_interrupted_initialization(self):
        backend = MemoryKeyringBackend()
        provider = OSKeyringTaskEventKeyProvider(
            service_name="test-yuki", key_id="interrupted-key", backend=backend,
        )
        backend.values[(provider._service, provider._state_name)] = "initializing"
        with self.assertRaisesRegex(TaskEventKeyStoreError, "initialization_incomplete"):
            provider.initialize()


class TaskEventCheckpointArchiverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = TaskStore(Path(self.temp.name) / "tasks.sqlite3")
        self.archive = MemoryImmutableTaskArchive()
        self.archiver = TaskEventCheckpointArchiver(
            store=self.store, signer=TestSigner(), verifier=TestVerifier(),
            archive=self.archive, retention_days=30,
        )

    def tearDown(self):
        with self.store._session():
            pass
        self.temp.cleanup()

    def test_archives_and_verifies_signed_event_anchor(self):
        task = self.store.submit("checkpoint", {"input": "untrusted"}, approval_required=False)
        result = self.archiver.archive_pending(
            now=datetime.now(timezone.utc),
        )
        self.assertEqual(result["processed"], 1)
        self.assertEqual(result["archived"], 1)
        self.assertEqual(result["failed"], 0)
        status = self.store.task_event_anchor_status(task_id=task["id"])
        self.assertEqual(status["counts"]["archived"], 1)
        with self.store._session() as db:
            row = db.execute(
                "SELECT receipt_json FROM agent_task_event_anchor_outbox WHERE task_id=?",
                (task["id"],),
            ).fetchone()
        receipt = json.loads(row["receipt_json"])
        verified = self.archiver.verify_receipt(receipt)
        self.assertTrue(verified["valid"])
        self.assertTrue(verified["signature_verified"])
        self.assertEqual(verified["task_id"], task["id"])

    def _archive_one_and_load_receipt(self, task_name):
        task = self.store.submit(task_name, {}, approval_required=False)
        result = self.archiver.archive_pending()
        self.assertEqual(result["archived"], 1)
        with self.store._session() as db:
            row = db.execute(
                "SELECT receipt_json FROM agent_task_event_anchor_outbox WHERE task_id=?",
                (task["id"],),
            ).fetchone()
        return task, json.loads(row["receipt_json"])

    def test_receipt_verification_rejects_retention_shorter_than_policy(self):
        _, receipt = self._archive_one_and_load_receipt("checkpoint-short-retention")
        archived_at = datetime.fromisoformat(receipt["archived_at"])
        receipt["retention_until"] = (
            archived_at + timedelta(days=self.archiver.retention_days - 1)
        ).isoformat()
        with self.assertRaisesRegex(ValueError, "receipt_timestamp_invalid"):
            self.archiver.verify_receipt(receipt)

    def test_receipt_verification_rejects_future_archive_timestamp(self):
        _, receipt = self._archive_one_and_load_receipt("checkpoint-future-archive")
        future = datetime.now(timezone.utc) + timedelta(days=1)
        receipt["archived_at"] = future.isoformat()
        receipt["retention_until"] = (
            future + timedelta(days=self.archiver.retention_days)
        ).isoformat()
        with self.assertRaisesRegex(ValueError, "receipt_timestamp_invalid"):
            self.archiver.verify_receipt(receipt)

    def test_receipt_verification_rejects_extra_signed_payload_fields(self):
        _, receipt = self._archive_one_and_load_receipt("checkpoint-extra-payload")
        stored = self.archive.objects[receipt["object_key"]]
        envelope = json.loads(stored["content"].decode("utf-8"))
        envelope["payload"]["unexpected"] = "untrusted"
        tampered = json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode("utf-8")
        stored["content"] = tampered
        receipt["content_sha256"] = hashlib.sha256(tampered).hexdigest()
        with self.assertRaisesRegex(ValueError, "payload_invalid"):
            self.archiver.verify_receipt(receipt)

    def test_archive_rejects_provider_retention_metadata_not_in_compliance_mode(self):
        original = self.archive.get_retention_metadata

        def governance_metadata(**kwargs):
            metadata = original(**kwargs)
            metadata["retention_mode"] = "governance"
            return metadata

        self.archive.get_retention_metadata = governance_metadata
        try:
            task = self.store.submit("checkpoint-noncompliance-retention", {}, approval_required=False)
            result = self.archiver.archive_pending()
            self.assertEqual(result["failed"], 1)
            self.assertEqual(
                self.store.task_event_anchor_status(task_id=task["id"])["counts"]["pending"], 1,
            )
        finally:
            self.archive.get_retention_metadata = original

    def test_receipt_verification_rechecks_live_provider_retention_metadata(self):
        task, receipt = self._archive_one_and_load_receipt("checkpoint-provider-retention-readback")
        original = self.archive.get_retention_metadata

        def shortened_metadata(**kwargs):
            metadata = original(**kwargs)
            metadata["retention_until"] = (
                datetime.now(timezone.utc) + timedelta(days=1)
            ).isoformat()
            return metadata

        self.archive.get_retention_metadata = shortened_metadata
        try:
            with self.assertRaisesRegex(ValueError, "provider_retention_too_short"):
                self.archiver.verify_receipt(receipt)
        finally:
            self.archive.get_retention_metadata = original

    def test_archive_rejects_provider_receipt_without_immutability_attestation(self):
        original = self.archive.put_immutable

        def untrusted_receipt(**kwargs):
            receipt = original(**kwargs)
            receipt.pop("write_mode")
            return receipt

        self.archive.put_immutable = untrusted_receipt
        try:
            task = self.store.submit("checkpoint-unattested-write", {}, approval_required=False)
            result = self.archiver.archive_pending()
            self.assertEqual(result["failed"], 1)
            self.assertEqual(
                self.store.task_event_anchor_status(task_id=task["id"])["counts"]["pending"], 1,
            )
        finally:
            self.archive.put_immutable = original

    def test_claims_exclude_concurrent_workers_and_expire_for_recovery(self):
        task = self.store.submit("checkpoint-claim", {}, approval_required=False)
        now = datetime.now(timezone.utc)
        first = self.store.claim_task_event_anchors(
            claim_token="worker_one_claim_token_1234567890",
            limit=10, lease_seconds=30, now=now,
        )
        self.assertEqual(len(first), 1)
        second = self.store.claim_task_event_anchors(
            claim_token="worker_two_claim_token_1234567890",
            limit=10, lease_seconds=30, now=now,
        )
        self.assertEqual(second, [])
        recovered = self.store.claim_task_event_anchors(
            claim_token="worker_two_claim_token_1234567890",
            limit=10, lease_seconds=30, now=now + timedelta(seconds=31),
        )
        self.assertEqual([item["task_id"] for item in recovered], [task["id"]])

    def test_archive_write_is_reconciled_after_receipt_persistence_failure(self):
        self.store.submit("checkpoint-reconcile", {}, approval_required=False)
        original = self.store.mark_task_event_anchor_archived
        calls = {"count": 0}

        def fail_once(**kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("simulated_receipt_write_failure")
            return original(**kwargs)

        self.store.mark_task_event_anchor_archived = fail_once
        first = self.archiver.archive_pending()
        self.assertEqual(first["failed"], 1)
        self.assertEqual(len(self.archive.objects), 1)
        self.store.mark_task_event_anchor_archived = original
        second = self.archiver.archive_pending(
            now=datetime.now(timezone.utc) + timedelta(seconds=3),
        )
        self.assertEqual(second["archived"], 1)
        self.assertEqual(len(self.archive.objects), 1)

    def test_signature_tampering_fails_independent_verification(self):
        self.store.submit("checkpoint-tamper", {}, approval_required=False)
        result = self.archiver.archive_pending()
        self.assertEqual(result["archived"], 1)
        object_key = next(iter(self.archive.objects))
        stored = self.archive.objects[object_key]
        envelope = json.loads(stored["content"].decode("utf-8"))
        envelope["payload"]["event"]["name"] = "forged_event"
        stored["content"] = json.dumps(
            envelope, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")
        # A forged body also breaks the independently recorded content digest.
        with self.assertRaisesRegex(ValueError, "readback_digest_mismatch"):
            self.archiver.verify_receipt({
                "object_key": object_key,
                "version_id": stored["version_id"],
                "content_sha256": hashlib.sha256(b"original").hexdigest(),
                "key_id": TestSigner.key_id,
                "signature": envelope["signature"],
                "retention_until": stored["retention_until"],
                "archived_at": stored["archived_at"],
                "write_mode": stored["write_mode"],
                "retention_enforced": stored["retention_enforced"],
                "retention_mode": stored["retention_mode"],
            })

    def test_supervised_worker_is_inert_until_explicit_start_and_stops_cleanly(self):
        worker = TaskEventArchiveWorker(
            self.archiver, idle_interval_seconds=0.05,
            error_backoff_initial_seconds=0.05,
            error_backoff_max_seconds=0.1,
        )
        self.assertEqual(worker.health().status, "idle")
        self.assertFalse(worker.health().thread_alive)
        worker.start()
        with self.assertRaisesRegex(RuntimeError, "already_started"):
            worker.start()
        self.assertTrue(worker.stop(timeout_seconds=2))
        self.assertEqual(worker.health().status, "stopped")
        self.assertFalse(worker.health().thread_alive)

    def test_supervised_worker_run_once_archives_bounded_batch(self):
        task = self.store.submit("checkpoint-worker", {}, approval_required=False)
        worker = TaskEventArchiveWorker(self.archiver, batch_size=1)
        result = worker.run_once()
        self.assertEqual(result["archived"], 1)
        self.assertEqual(worker.health().processed, 1)
        self.assertEqual(worker.health().archived, 1)
        self.assertEqual(
            self.store.task_event_anchor_status(task_id=task["id"])["counts"]["archived"], 1,
        )

    def test_run_once_serializes_concurrent_archive_drains(self):
        worker = TaskEventArchiveWorker(self.archiver)
        entered = threading.Event()
        release = threading.Event()
        state_lock = threading.Lock()
        state = {"active": 0, "maximum": 0}

        def blocked_archive_pending(*, limit, now=None):
            with state_lock:
                state["active"] += 1
                state["maximum"] = max(state["maximum"], state["active"])
            entered.set()
            if not release.wait(2):
                raise RuntimeError("test_archive_release_timeout")
            with state_lock:
                state["active"] -= 1
            return {"processed": 0, "archived": 0, "failed": 0, "results": []}

        original = self.archiver.archive_pending
        self.archiver.archive_pending = blocked_archive_pending
        errors = []
        first = threading.Thread(target=lambda: self._run_worker_once(worker, errors))
        second = threading.Thread(target=lambda: self._run_worker_once(worker, errors))
        try:
            first.start()
            self.assertTrue(entered.wait(1))
            second.start()
            release.set()
            first.join(2)
            second.join(2)
        finally:
            release.set()
            self.archiver.archive_pending = original
        self.assertFalse(first.is_alive())
        self.assertFalse(second.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(state["maximum"], 1)
        self.assertEqual(worker.health().cycles, 2)

    @staticmethod
    def _run_worker_once(worker, errors):
        try:
            worker.run_once()
        except Exception as exc:
            errors.append(exc)

    def test_worker_retains_failed_health_after_terminal_authorization_error(self):
        failed = threading.Event()
        worker = TaskEventArchiveWorker(
            self.archiver, on_health=lambda health: failed.set() if health.status == "failed" else None,
        )
        original = self.archiver.archive_pending

        def denied(**kwargs):
            raise PermissionError("credentials unavailable")

        self.archiver.archive_pending = denied
        try:
            worker.start()
            self.assertTrue(failed.wait(2))
            self.assertEqual(worker.health().status, "failed")
            self.assertFalse(worker.health().thread_alive)
            self.assertTrue(worker.stop(timeout_seconds=1))
            self.assertEqual(worker.health().status, "failed")
        finally:
            self.archiver.archive_pending = original

    def test_legacy_unverified_chain_is_not_archived(self):
        task = self.store.submit("legacy-checkpoint", {}, approval_required=False)
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_event_chain_state SET integrity_status='legacy_unverified' "
                "WHERE task_id=?", (task["id"],),
            )
            db.execute(
                "UPDATE agent_task_event_anchor_outbox SET status='blocked_legacy' WHERE task_id=?",
                (task["id"],),
            )
        result = self.archiver.archive_pending()
        self.assertEqual(result["processed"], 0)
        self.assertEqual(self.store.task_event_anchor_status(task_id=task["id"])["counts"]["blocked_legacy"], 1)


if __name__ == "__main__":
    unittest.main()

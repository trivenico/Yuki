import copy
import tempfile
import unittest
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from automation.worker_health_archive import (
    create_worker_event_archive,
    verify_worker_event_archive,
)
from automation.worker_health_store import WorkerHealthEventStore


class WorkerHealthArchiveTests(unittest.TestCase):
    def setUp(self):
        self.private_key = Ed25519PrivateKey.generate()
        self.public_key = self.private_key.public_key()

    def _archive(self, events, previous_archive_hash=None):
        return create_worker_event_archive(
            owner_id="owner-a", events=events, signing_key_id="owner-archive-key-1",
            sign=self.private_key.sign, previous_archive_hash=previous_archive_hash,
        )

    def test_signed_archive_round_trip_and_chain_verification(self):
        with tempfile.TemporaryDirectory() as root:
            store = WorkerHealthEventStore(str(Path(root) / "missions.sqlite3"))
            store.append(owner_id="owner-a", worker_id="worker-1", kind="worker_configured",
                         actor_id="owner-a", metadata={"status": "disabled"})
            store.append(owner_id="owner-b", worker_id="worker-2", kind="worker_stopped",
                         actor_id="owner-b")
            store.append(owner_id="owner-a", worker_id="worker-1", kind="lease_heartbeat_lost",
                         actor_id="worker-1", metadata={"error_code": "lease_lost"})
            events = store.list_for_owner(owner_id="owner-a")
            archive = self._archive(events)
            result = verify_worker_event_archive(
                archive, public_key=self.public_key, expected_owner_id="owner-a",
                expected_after_sequence=0,
            )
            self.assertTrue(result["valid"])
            self.assertEqual(result["event_count"], 2)
            self.assertEqual(result["first_sequence"], events[0].sequence)
            self.assertEqual(result["last_sequence"], events[-1].sequence)
            self.assertEqual(result["signing_key_id"], "owner-archive-key-1")

    def test_tampering_with_event_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            store = WorkerHealthEventStore(str(Path(root) / "missions.sqlite3"))
            store.append(owner_id="owner-a", worker_id="worker-1", kind="worker_stopped",
                         actor_id="owner-a")
            archive = self._archive(store.list_for_owner(owner_id="owner-a"))
            changed = copy.deepcopy(archive)
            changed["manifest"]["events"][0]["event"]["kind"] = "worker_configured"
            with self.assertRaisesRegex(ValueError, "archive_event_hash_mismatch|archive_manifest_hash_mismatch"):
                verify_worker_event_archive(changed, public_key=self.public_key, expected_owner_id="owner-a")

    def test_wrong_owner_key_or_archive_anchor_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            store = WorkerHealthEventStore(str(Path(root) / "missions.sqlite3"))
            store.append(owner_id="owner-a", worker_id="worker-1", kind="worker_stopped",
                         actor_id="owner-a")
            archive = self._archive(store.list_for_owner(owner_id="owner-a"))
            with self.assertRaisesRegex(ValueError, "owner_mismatch"):
                verify_worker_event_archive(archive, public_key=self.public_key, expected_owner_id="owner-b")
            with self.assertRaisesRegex(ValueError, "signature_invalid"):
                verify_worker_event_archive(archive, public_key=Ed25519PrivateKey.generate().public_key(), expected_owner_id="owner-a")
            with self.assertRaisesRegex(ValueError, "chain_anchor_mismatch"):
                verify_worker_event_archive(archive, public_key=self.public_key, expected_owner_id="owner-a", expected_previous_archive_hash="f" * 64)

    def test_archive_sequence_overlap_and_invalid_signature_are_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            store = WorkerHealthEventStore(str(Path(root) / "missions.sqlite3"))
            store.append(owner_id="owner-a", worker_id="worker-1", kind="worker_stopped",
                         actor_id="owner-a")
            events = store.list_for_owner(owner_id="owner-a")
            archive = self._archive(events)
            with self.assertRaisesRegex(ValueError, "sequence_overlap"):
                verify_worker_event_archive(archive, public_key=self.public_key, expected_owner_id="owner-a", expected_after_sequence=events[0].sequence)
            broken = copy.deepcopy(archive)
            broken["signature_ed25519"] = "not-base64!"
            with self.assertRaisesRegex(ValueError, "signature_invalid"):
                verify_worker_event_archive(broken, public_key=self.public_key, expected_owner_id="owner-a")

    def test_archive_segments_chain_to_prior_final_event_hash(self):
        with tempfile.TemporaryDirectory() as root:
            store = WorkerHealthEventStore(str(Path(root) / "missions.sqlite3"))
            store.append(owner_id="owner-a", worker_id="worker-1", kind="worker_stopped",
                         actor_id="owner-a")
            first = self._archive(store.list_for_owner(owner_id="owner-a"))
            first_result = verify_worker_event_archive(
                first, public_key=self.public_key, expected_owner_id="owner-a",
            )
            store.append(owner_id="owner-a", worker_id="worker-1", kind="worker_stopping",
                         actor_id="owner-a")
            second = self._archive(
                store.list_for_owner(owner_id="owner-a", after_sequence=first_result["last_sequence"]),
                previous_archive_hash=first_result["final_event_hash"],
            )
            verified = verify_worker_event_archive(
                second, public_key=self.public_key, expected_owner_id="owner-a",
                expected_previous_archive_hash=first_result["final_event_hash"],
                expected_after_sequence=first_result["last_sequence"],
            )
            self.assertEqual(verified["event_count"], 1)

    def test_archive_rejects_invalid_metadata_even_if_resigned(self):
        with tempfile.TemporaryDirectory() as root:
            store = WorkerHealthEventStore(str(Path(root) / "missions.sqlite3"))
            store.append(owner_id="owner-a", worker_id="worker-1", kind="worker_stopped",
                         actor_id="owner-a")
            archive = self._archive(store.list_for_owner(owner_id="owner-a"))
            payload = archive["manifest"]["events"][0]["event"]
            payload["metadata"] = {"prompt": "must never be accepted"}
            from automation.worker_health_archive import _canonical, _DOMAIN
            import hashlib
            item = archive["manifest"]["events"][0]
            item["hash"] = hashlib.sha256(
                b"YUKI-WORKER-LIFECYCLE-EVENT\\x00" + bytes.fromhex(item["previous_hash"]) + _canonical(payload)
            ).hexdigest()
            archive["manifest"]["final_event_hash"] = item["hash"]
            manifest_bytes = _canonical(archive["manifest"])
            manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
            archive["manifest_sha256"] = manifest_hash
            import base64
            archive["signature_ed25519"] = base64.b64encode(
                self.private_key.sign(_DOMAIN + bytes.fromhex(manifest_hash))
            ).decode("ascii")
            with self.assertRaisesRegex(ValueError, "metadata_or_timestamp"):
                verify_worker_event_archive(archive, public_key=self.public_key, expected_owner_id="owner-a")

    def test_archive_creation_rejects_non_increasing_sequence(self):
        with tempfile.TemporaryDirectory() as root:
            store = WorkerHealthEventStore(str(Path(root) / "missions.sqlite3"))
            store.append(owner_id="owner-a", worker_id="worker-1", kind="worker_stopped",
                         actor_id="owner-a")
            events = store.list_for_owner(owner_id="owner-a")
            with self.assertRaisesRegex(ValueError, "strictly_increasing"):
                self._archive((events[0], events[0]))


if __name__ == "__main__":
    unittest.main()

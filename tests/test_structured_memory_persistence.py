import tempfile
import unittest
from pathlib import Path

from companion.memory import MemoryStore
from companion.secure_memory import EncryptedMemoryStore


class StructuredMemoryPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = MemoryStore(Path(self.temp.name) / "memory.json")

    def tearDown(self):
        self.temp.cleanup()

    def test_owner_authored_claim_is_persisted_with_memory(self):
        entry = self.store.add(
            "The deployment region is east.",
            claim_key="deployment.region",
            claim_value="east",
        )
        saved = self.store.get(entry["id"])
        self.assertEqual(saved["claim_key"], "deployment.region")
        self.assertEqual(saved["claim_value"], "east")

    def test_partial_or_malformed_claim_is_rejected(self):
        with self.assertRaises(ValueError):
            self.store.add("A note", claim_key="deployment.region")
        with self.assertRaises(ValueError):
            self.store.add("A note", claim_key="bad key", claim_value="east")

    def test_correction_clears_stale_claim_metadata(self):
        entry = self.store.add(
            "Region is east", claim_key="deployment.region", claim_value="east"
        )
        self.store.update(entry["id"], "Region is west")
        saved = self.store.get(entry["id"])
        self.assertNotIn("claim_key", saved)
        self.assertNotIn("claim_value", saved)

    def test_encrypted_store_schema_accepts_valid_claim_and_rejects_invalid(self):
        valid = {
            "id": "memory-1", "created_at": "2026-12-01T00:00:00+00:00",
            "text": "Region is east", "claim_key": "deployment.region",
            "claim_value": "east",
        }
        self.assertEqual(EncryptedMemoryStore._validate_entries([valid])[0]["claim_value"], "east")
        invalid = {**valid, "claim_key": "not a canonical key"}
        with self.assertRaises(ValueError):
            EncryptedMemoryStore._validate_entries([invalid])


if __name__ == "__main__":
    unittest.main()

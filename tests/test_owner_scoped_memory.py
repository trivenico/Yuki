import tempfile
import unittest
from pathlib import Path

from companion.memory import MemoryStore
from companion.secure_memory import EncryptedMemoryStore
from core.owner_scoped_memory import OwnerScopedMemoryProvider


class FakeEncryptedStore(EncryptedMemoryStore):
    def __init__(self, path, keyring_account):
        MemoryStore.__init__(self, path)
        self.keyring_account = keyring_account

    def _load(self):
        # Pair the plaintext test persistence with the matching test-only reader.
        # Production providers use EncryptedMemoryStore's authenticated envelope.
        return MemoryStore._load(self)

    def _save(self, entries):
        # Test-only fake persistence; production providers use AES-GCM.
        MemoryStore._save(self, entries)


class OwnerScopedMemoryProviderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.created = []

        def factory(path, account):
            store = FakeEncryptedStore(path, account)
            self.created.append(store)
            return store

        self.provider = OwnerScopedMemoryProvider(
            Path(self.temp.name) / "private-memory",
            store_factory=factory,
        )

    def tearDown(self):
        self.temp.cleanup()

    def test_retriever_factory_is_composed_per_owner_without_shared_instance(self):
        created = []

        class Retriever:
            def search(self, query, *, entries, limit):
                return []

        provider = OwnerScopedMemoryProvider(
            Path(self.temp.name) / "retriever-memory",
            store_factory=lambda path, account: FakeEncryptedStore(path, account),
            retriever_factory=lambda: created.append(Retriever()) or created[-1],
        )
        first = provider("owner-a")
        second = provider("owner-b")
        self.assertIs(first._retriever, created[0])
        self.assertIs(second._retriever, created[1])
        self.assertIsNot(first._retriever, second._retriever)

    def test_owner_gets_stable_private_store_and_session_facade(self):
        first = self.provider("owner-a")
        self.assertIs(first, self.provider("owner-a"))
        self.assertEqual(first.owner_id, "owner-a")
        self.assertEqual(len(self.created), 1)
        self.assertTrue(self.created[0].path.name.endswith(".enc.json"))
        self.assertNotIn("owner-a", str(self.created[0].path))
        self.assertTrue(self.created[0].path.parent.exists())
        self.assertTrue((self.created[0].path.parent / "profile_identity.json").is_file())

    def test_same_owner_maps_to_stable_file_and_keyring_account_across_provider_instances(self):
        first = self.provider("owner-a")
        original_path = self.created[0].path
        original_account = self.created[0].keyring_account
        second_provider = OwnerScopedMemoryProvider(
            Path(self.temp.name) / "private-memory",
            store_factory=lambda path, account: FakeEncryptedStore(path, account),
        )
        second_provider("owner-a")
        second_store = second_provider._memories["owner-a"]._store
        self.assertEqual(second_store.path, original_path)
        self.assertEqual(second_store.keyring_account, original_account)

    def test_symlink_memory_root_is_rejected(self):
        target = Path(self.temp.name) / "target"
        target.mkdir()
        link = Path(self.temp.name) / "link"
        link.symlink_to(target, target_is_directory=True)
        provider = OwnerScopedMemoryProvider(
            link, store_factory=lambda path, account: FakeEncryptedStore(path, account),
        )
        with self.assertRaisesRegex(RuntimeError, "safe directory"):
            provider("owner-a")

    def test_distinct_owners_receive_distinct_files_and_keyring_accounts(self):
        first = self.provider("owner-a")
        second = self.provider("owner-b")
        self.assertIsNot(first, second)
        self.assertEqual(first.owner_id, "owner-a")
        self.assertEqual(second.owner_id, "owner-b")
        self.assertNotEqual(self.created[0].path, self.created[1].path)
        self.assertNotEqual(
            self.created[0].keyring_account, self.created[1].keyring_account
        )

    def test_saved_memory_and_consent_do_not_cross_owner_boundaries(self):
        first = self.provider("owner-a")
        second = self.provider("owner-b")
        first.enable()
        first.remember("Owner A private preference", category="preference")
        first.enable_context()
        second.enable_context()
        self.assertEqual(
            [entry["text"] for entry in first.context_entries(query="private preference")],
            ["Owner A private preference"],
        )
        self.assertEqual(second.context_entries(query="private preference"), [])

    def test_session_reset_discards_consent_but_preserves_encrypted_store(self):
        first = self.provider("owner-a")
        first.enable()
        first.remember("Persisted only after explicit consent")
        first.enable_context()
        path = self.created[0].path
        self.assertTrue(self.provider.clear_session("owner-a"))
        reopened = self.provider("owner-a")
        self.assertFalse(reopened.enabled)
        self.assertFalse(reopened.context_enabled)
        self.assertEqual(reopened.list_memories()[0]["text"], "Persisted only after explicit consent")
        self.assertEqual(self.created[-1].path, path)

    def test_invalid_owner_identity_is_rejected(self):
        for owner in ("", "  ", " owner-a", "owner-a ", "owner\t-a", "bad\nowner", "x" * 129, None):
            with self.subTest(owner=owner):
                with self.assertRaises(ValueError):
                    self.provider(owner)

    def test_provider_rejects_plaintext_store_factory(self):
        provider = OwnerScopedMemoryProvider(
            Path(self.temp.name) / "other",
            store_factory=lambda path, account: MemoryStore(path),
        )
        with self.assertRaisesRegex(TypeError, "EncryptedMemoryStore"):
            provider("owner-a")

    def test_close_clears_session_facades_without_deleting_files(self):
        memory = self.provider("owner-a")
        memory.enable()
        memory.remember("Keep this file")
        path = self.created[0].path
        self.provider.close()
        self.assertTrue(path.exists())
        reopened = self.provider("owner-a")
        self.assertFalse(reopened.enabled)
        self.assertEqual(reopened.list_memories()[0]["text"], "Keep this file")


if __name__ == "__main__":
    unittest.main()

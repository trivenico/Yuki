import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.oauth_connection_registry import SQLiteOAuthConnectionRegistry


class OAuthConnectionRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name) / "oauth-connections.sqlite3")
        self.registry = SQLiteOAuthConnectionRegistry(self.path, clock=lambda: 1234)

    def tearDown(self):
        self.temp.cleanup()

    def test_register_list_and_get_non_secret_metadata(self):
        record = self.registry.register(
            owner_id="owner-a", provider_id="provider-a", account_id="account-a",
            scopes=("read", "profile"), credential_generation="aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        )
        self.assertEqual(record.connected_at, 1234)
        self.assertEqual(record.generation, 1)
        self.assertEqual(record.credential_generation, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
        self.assertEqual(record.scopes, ("profile", "read"))
        self.assertEqual(self.registry.get(
            owner_id="owner-a", provider_id="provider-a", account_id="account-a"
        ), record)
        self.assertEqual(self.registry.list_for_owner(owner_id="owner-a"), [record])

    def test_owner_scope_prevents_cross_owner_reads_and_deletes(self):
        self.registry.register(owner_id="owner-a", provider_id="p", account_id="a", scopes=())
        self.assertIsNone(self.registry.get(owner_id="owner-b", provider_id="p", account_id="a"))
        self.assertFalse(self.registry.remove(owner_id="owner-b", provider_id="p", account_id="a"))
        self.assertEqual(len(self.registry.list_for_owner(owner_id="owner-a")), 1)

    def test_re_registration_updates_metadata_without_duplicate(self):
        self.registry.register(owner_id="o", provider_id="p", account_id="a", scopes=("read",))
        updated = self.registry.register(
            owner_id="o", provider_id="p", account_id="a", scopes=("write",),
            credential_generation="bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        )
        self.assertEqual(updated.scopes, ("write",))
        self.assertEqual(updated.generation, 2)
        self.assertEqual(updated.credential_generation, "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb")
        self.assertEqual(len(self.registry.list_for_owner(owner_id="o")), 1)
        self.assertFalse(self.registry.remove(
            owner_id="o", provider_id="p", account_id="a", expected_generation=1
        ))
        self.assertIsNotNone(self.registry.get(owner_id="o", provider_id="p", account_id="a"))
        self.assertTrue(self.registry.remove(
            owner_id="o", provider_id="p", account_id="a", expected_generation=2
        ))

    def test_reregistration_without_generation_preserves_existing_grant_binding(self):
        generation = "c" * 64
        self.registry.register(
            owner_id="o", provider_id="p", account_id="a",
            scopes=("read",), credential_generation=generation,
        )
        updated = self.registry.register(
            owner_id="o", provider_id="p", account_id="a", scopes=("write",),
        )
        self.assertEqual(updated.credential_generation, generation)
        persisted = self.registry.get(owner_id="o", provider_id="p", account_id="a")
        self.assertEqual(persisted.credential_generation, generation)

    def test_disconnect_claim_is_fenced_by_registry_and_credential_generation(self):
        credential_generation = "a" * 64
        self.registry.register(
            owner_id="owner", provider_id="provider", account_id="account",
            scopes=("read",), credential_generation=credential_generation,
        )
        kwargs = dict(
            owner_id="owner", provider_id="provider", account_id="account",
            expected_generation=1,
            expected_credential_generation=credential_generation,
        )
        claim = self.registry.claim_disconnect(**kwargs)
        self.assertRegex(claim, r"^[0-9a-f]{64}$")
        self.assertIsNone(self.registry.claim_disconnect(**kwargs))
        self.assertFalse(self.registry.release_disconnect_claim(
            owner_id="owner", provider_id="provider", account_id="account",
            claim="c" * 64,
        ))
        self.assertTrue(self.registry.release_disconnect_claim(
            owner_id="owner", provider_id="provider", account_id="account",
            claim=claim,
        ))
        claim = self.registry.claim_disconnect(**kwargs)
        self.assertTrue(self.registry.complete_disconnect_claim(
            owner_id="owner", provider_id="provider", account_id="account",
            claim=claim,
        ))
        self.assertIsNone(self.registry.get(
            owner_id="owner", provider_id="provider", account_id="account",
        ))

    def test_metadata_reregistration_preserves_claim_for_same_grant(self):
        credential_generation = "c" * 64
        self.registry.register(
            owner_id="owner", provider_id="provider", account_id="account",
            scopes=("read",), credential_generation=credential_generation,
        )
        claim = self.registry.claim_disconnect(
            owner_id="owner", provider_id="provider", account_id="account",
            expected_generation=1,
            expected_credential_generation=credential_generation,
        )
        self.assertIsNotNone(claim)
        updated = self.registry.register(
            owner_id="owner", provider_id="provider", account_id="account",
            scopes=("write",),
        )
        self.assertEqual(updated.credential_generation, credential_generation)
        self.assertTrue(self.registry.complete_disconnect_claim(
            owner_id="owner", provider_id="provider", account_id="account",
            claim=claim,
        ))

    def test_reregistration_invalidates_inflight_disconnect_claim(self):
        first_generation = "a" * 64
        second_generation = "b" * 64
        self.registry.register(
            owner_id="owner", provider_id="provider", account_id="account",
            scopes=("read",), credential_generation=first_generation,
        )
        claim = self.registry.claim_disconnect(
            owner_id="owner", provider_id="provider", account_id="account",
            expected_generation=1,
            expected_credential_generation=first_generation,
        )
        self.assertIsNotNone(claim)
        updated = self.registry.register(
            owner_id="owner", provider_id="provider", account_id="account",
            scopes=("write",), credential_generation=second_generation,
        )
        self.assertEqual(updated.generation, 2)
        self.assertEqual(updated.credential_generation, second_generation)
        self.assertFalse(self.registry.complete_disconnect_claim(
            owner_id="owner", provider_id="provider", account_id="account",
            claim=claim,
        ))
        replacement_claim = self.registry.claim_disconnect(
            owner_id="owner", provider_id="provider", account_id="account",
            expected_generation=2,
            expected_credential_generation=second_generation,
        )
        self.assertIsNotNone(replacement_claim)

    def test_concurrent_legacy_schema_migration_is_serialized(self):
        import sqlite3
        import threading

        legacy_path = str(Path(self.temp.name) / "legacy-registry.sqlite3")
        db = sqlite3.connect(legacy_path)
        try:
            db.execute("""CREATE TABLE oauth_connections (
                owner_id TEXT NOT NULL, provider_id TEXT NOT NULL, account_id TEXT NOT NULL,
                scopes_json TEXT NOT NULL, connected_at INTEGER NOT NULL,
                PRIMARY KEY(owner_id, provider_id, account_id)
            )""")
            db.commit()
        finally:
            db.close()

        barrier = threading.Barrier(4)
        errors = []
        instances = []
        def initialize():
            try:
                barrier.wait(timeout=5)
                instances.append(SQLiteOAuthConnectionRegistry(legacy_path, clock=lambda: 1234))
            except Exception as exc:
                errors.append(exc)

        workers = [threading.Thread(target=initialize) for _ in range(4)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=15)
        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(errors, [])
        self.assertEqual(len(instances), 4)
        db = sqlite3.connect(legacy_path)
        try:
            columns = {row[1] for row in db.execute("PRAGMA table_info(oauth_connections)")}
        finally:
            db.close()
        self.assertIn("generation", columns)
        self.assertIn("credential_generation", columns)
        self.assertIn("disconnect_claim", columns)

    def test_creates_missing_database_parent_directory(self):
        nested = str(Path(self.temp.name) / "nested" / "registry.sqlite3")
        registry = SQLiteOAuthConnectionRegistry(nested, clock=lambda: 1234)
        self.assertTrue(Path(nested).parent.is_dir())
        self.assertEqual(registry.list_for_owner(owner_id="owner"), [])

    def test_rejects_invalid_identifiers_and_scopes(self):
        with self.assertRaises(ValueError):
            self.registry.register(owner_id="../other", provider_id="p", account_id="a", scopes=())
        with self.assertRaises(ValueError):
            self.registry.register(owner_id="o", provider_id="p", account_id="a", scopes=("bad scope",))


if __name__ == "__main__":
    unittest.main()

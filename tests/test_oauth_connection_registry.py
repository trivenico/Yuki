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
            scopes=("read", "profile"),
        )
        self.assertEqual(record.connected_at, 1234)
        self.assertEqual(record.generation, 1)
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
        updated = self.registry.register(owner_id="o", provider_id="p", account_id="a", scopes=("write",))
        self.assertEqual(updated.scopes, ("write",))
        self.assertEqual(updated.generation, 2)
        self.assertEqual(self.registry.get(owner_id="o", provider_id="p", account_id="a").generation, 2)
        self.assertEqual(len(self.registry.list_for_owner(owner_id="o")), 1)



    def test_generation_fenced_remove_preserves_reconnected_metadata(self):
        first = self.registry.register(
            owner_id="owner-a", provider_id="p", account_id="a", scopes=("read",)
        )
        second = self.registry.register(
            owner_id="owner-a", provider_id="p", account_id="a", scopes=("write",)
        )
        self.assertEqual((first.generation, second.generation), (1, 2))
        self.assertFalse(self.registry.remove(
            owner_id="owner-a", provider_id="p", account_id="a",
            expected_generation=first.generation,
        ))
        self.assertEqual(self.registry.get(
            owner_id="owner-a", provider_id="p", account_id="a"
        ), second)
        self.assertTrue(self.registry.remove(
            owner_id="owner-a", provider_id="p", account_id="a",
            expected_generation=second.generation,
        ))

    def test_migrates_existing_registry_schema_with_generation_one(self):
        import sqlite3
        legacy_path = str(Path(self.temp.name) / "legacy-registry.sqlite3")
        db = sqlite3.connect(legacy_path)
        try:
            db.execute("""
                CREATE TABLE oauth_connections (
                    owner_id TEXT NOT NULL, provider_id TEXT NOT NULL,
                    account_id TEXT NOT NULL, scopes_json TEXT NOT NULL,
                    connected_at INTEGER NOT NULL,
                    PRIMARY KEY(owner_id, provider_id, account_id)
                )
            """)
            db.execute(
                "INSERT INTO oauth_connections VALUES(?,?,?,?,?)",
                ("owner-a", "p", "a", '["read"]', 100),
            )
            db.commit()
        finally:
            db.close()
        migrated = SQLiteOAuthConnectionRegistry(legacy_path, clock=lambda: 1234)
        self.assertEqual(migrated.get(
            owner_id="owner-a", provider_id="p", account_id="a"
        ).generation, 1)
        self.assertEqual(migrated.register(
            owner_id="owner-a", provider_id="p", account_id="a", scopes=("write",)
        ).generation, 2)

    def test_delete_owner_removes_only_local_metadata_for_that_owner(self):
        self.registry.register(owner_id="owner-a", provider_id="p", account_id="a", scopes=())
        self.registry.register(owner_id="owner-a", provider_id="p", account_id="b", scopes=())
        self.registry.register(owner_id="owner-b", provider_id="p", account_id="a", scopes=())

        self.assertEqual(self.registry.delete_owner(owner_id="owner-a"), 2)
        self.assertEqual(self.registry.list_for_owner(owner_id="owner-a"), [])
        self.assertEqual(len(self.registry.list_for_owner(owner_id="owner-b")), 1)
        self.assertEqual(self.registry.delete_owner(owner_id="owner-a"), 0)

    def test_delete_owner_rolls_back_when_sqlite_rejects_deletion(self):
        self.registry.register(owner_id="owner-a", provider_id="p", account_id="a", scopes=())
        self.registry.register(owner_id="owner-a", provider_id="p", account_id="b", scopes=())
        self.registry.register(owner_id="owner-b", provider_id="p", account_id="a", scopes=())
        with self.registry._connection() as db:
            db.execute("""
                CREATE TRIGGER reject_owner_a_erasure
                BEFORE DELETE ON oauth_connections
                WHEN OLD.owner_id = 'owner-a'
                BEGIN
                    SELECT RAISE(ABORT, 'simulated erasure failure');
                END
            """)
        import sqlite3
        with self.assertRaises(sqlite3.IntegrityError):
            self.registry.delete_owner(owner_id="owner-a")
        self.assertEqual(len(self.registry.list_for_owner(owner_id="owner-a")), 2)
        self.assertEqual(len(self.registry.list_for_owner(owner_id="owner-b")), 1)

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


    def test_owner_erasure_cleanup_can_delete_connections_after_tombstone(self):
        from core.owner_erasure_fence import OwnerErasureFence
        self.registry.register(owner_id="owner-a", provider_id="p", account_id="a", scopes=())
        fence = OwnerErasureFence(str(Path(self.temp.name) / "cleanup-erasure.sqlite3"))
        fenced = SQLiteOAuthConnectionRegistry(
            self.path, clock=lambda: 1234, erasure_fence=fence,
        )
        fence.create_tombstone(owner_id="owner-a", request_id="erase-1")
        self.assertEqual(fenced.delete_owner(owner_id="owner-a"), 1)
        with fenced._connection() as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM oauth_connections WHERE owner_id='owner-a'"
            ).fetchone()[0], 0)

    def test_shared_owner_erasure_tombstone_blocks_connection_metadata_reads(self):
        from core.owner_erasure_fence import OwnerErasureFence, OwnerErasureTombstoned
        fence = OwnerErasureFence(str(Path(self.temp.name) / "owner-erasure.sqlite3"))
        registry = SQLiteOAuthConnectionRegistry(
            self.path, clock=lambda: 1234, erasure_fence=fence,
        )
        registry.register(owner_id="owner-a", provider_id="p", account_id="a", scopes=("read",))
        fence.create_tombstone(owner_id="owner-a", request_id="erase-1")
        with self.assertRaises(OwnerErasureTombstoned):
            registry.get(owner_id="owner-a", provider_id="p", account_id="a")
        with self.assertRaises(OwnerErasureTombstoned):
            registry.list_for_owner(owner_id="owner-a")
        self.assertEqual(registry.list_for_owner(owner_id="owner-b"), [])

    def test_shared_owner_erasure_tombstone_blocks_connection_registration(self):
        from core.owner_erasure_fence import OwnerErasureFence, OwnerErasureTombstoned
        fence = OwnerErasureFence(str(Path(self.temp.name) / "owner-erasure.sqlite3"))
        registry = SQLiteOAuthConnectionRegistry(
            str(Path(self.temp.name) / "fenced-registry.sqlite3"),
            clock=lambda: 1234, erasure_fence=fence,
        )
        fence.create_tombstone(owner_id="owner-a", request_id="erase-1")
        with self.assertRaises(OwnerErasureTombstoned):
            registry.register(owner_id="owner-a", provider_id="p", account_id="a", scopes=())
        with self.assertRaises(OwnerErasureTombstoned):
            registry.list_for_owner(owner_id="owner-a")
        registry.register(owner_id="owner-b", provider_id="p", account_id="a", scopes=())
        self.assertEqual(len(registry.list_for_owner(owner_id="owner-b")), 1)


    def test_shared_owner_erasure_tombstone_blocks_connection_removal(self):
        from core.owner_erasure_fence import OwnerErasureFence, OwnerErasureTombstoned
        self.registry.register(owner_id="owner-a", provider_id="p", account_id="a", scopes=())
        fence = OwnerErasureFence(str(Path(self.temp.name) / "owner-erasure.sqlite3"))
        fenced_registry = SQLiteOAuthConnectionRegistry(
            self.path, clock=lambda: 1234, erasure_fence=fence,
        )
        fence.create_tombstone(owner_id="owner-a", request_id="erase-1")
        with self.assertRaises(OwnerErasureTombstoned):
            fenced_registry.remove(owner_id="owner-a", provider_id="p", account_id="a")
        # Owner-facing reads are fenced after erasure starts. Verify the rejected
        # ordinary removal left the row intact without reopening the owner API.
        with fenced_registry._connection() as db:
            row = db.execute(
                "SELECT 1 FROM oauth_connections WHERE owner_id=? AND provider_id=? AND account_id=?",
                ("owner-a", "p", "a"),
            ).fetchone()
        self.assertIsNotNone(row)


if __name__ == "__main__":
    unittest.main()

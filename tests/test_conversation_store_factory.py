import os
import tempfile
import uuid
import unittest
from pathlib import Path
from unittest.mock import patch

from core.config import load_config
from core.conversation_store_factory import create_conversation_store
from core.conversation_store import ConversationStore
from core.postgres_conversation_store import PostgresConversationStore


class ConversationStoreFactoryTests(unittest.TestCase):
    def test_sqlite_remains_default_and_factory_creates_local_store(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.yaml"
            config_path.write_text("workspace: " + directory + "\n", encoding="utf-8")
            with patch.dict(os.environ, {"YUKI_STORAGE_BACKEND": "sqlite", "YUKI_DATABASE_URL": ""}, clear=False):
                config = load_config(config_path)
            self.assertEqual(config["storage_backend"], "sqlite")
            store = create_conversation_store(config)
            self.assertIsInstance(store, ConversationStore)
            conversation = store.create_conversation(owner_id="factory-user")
            self.assertEqual(conversation["owner_id"], "factory-user")

    def test_remote_postgres_requires_tls(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.yaml"
            config_path.write_text("workspace: " + directory + "\n", encoding="utf-8")
            env = {
                "YUKI_STORAGE_BACKEND": "postgres",
                "YUKI_DATABASE_URL": "postgresql://yuki:secret@db.example.test/yuki",
            }
            with patch.dict(os.environ, env, clear=False):
                with self.assertRaisesRegex(RuntimeError, "remote databases require TLS"):
                    load_config(config_path)

    def test_remote_postgres_accepts_verify_full(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.yaml"
            config_path.write_text("workspace: " + directory + "\n", encoding="utf-8")
            env = {
                "YUKI_STORAGE_BACKEND": "postgres",
                "YUKI_DATABASE_URL": "postgresql://yuki:secret@db.example.test/yuki?sslmode=verify-full",
            }
            with patch.dict(os.environ, env, clear=False):
                config = load_config(config_path)
            self.assertEqual(config["storage_backend"], "postgres")
            self.assertEqual(config["database_pool_min"], 1)
            self.assertEqual(config["database_pool_max"], 10)

    def test_pool_bounds_are_validated(self):
        with tempfile.TemporaryDirectory() as directory:
            config_path = Path(directory) / "config.yaml"
            config_path.write_text("database_pool_min: 12\ndatabase_pool_max: 4\n", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "Expected an integer"):
                load_config(config_path)

    def test_postgres_constructor_closes_pool_when_startup_is_interrupted(self):
        from unittest.mock import MagicMock, patch

        pool = MagicMock()
        with patch("core.postgres_conversation_store.ConnectionPool", return_value=pool), \
             patch.object(PostgresConversationStore, "_initialize_schema",
                          side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                PostgresConversationStore(
                    "postgresql://yuki:secret@localhost/yuki"
                )
        pool.wait.assert_called_once()
        pool.close.assert_called_once()

    def test_postgres_constructor_preserves_startup_error_if_pool_close_fails(self):
        from unittest.mock import MagicMock, patch

        pool = MagicMock()
        pool.close.side_effect = RuntimeError("cleanup failed")
        startup_error = RuntimeError("schema initialization failed")
        with patch("core.postgres_conversation_store.ConnectionPool", return_value=pool), \
             patch.object(PostgresConversationStore, "_initialize_schema",
                          side_effect=startup_error):
            with self.assertRaises(RuntimeError) as raised:
                PostgresConversationStore(
                    "postgresql://yuki:secret@localhost/yuki"
                )
        self.assertIs(raised.exception, startup_error)
        pool.close.assert_called_once()

    def test_postgres_store_constructor_transport_policy_cannot_be_bypassed(self):
        validate = PostgresConversationStore._validate_database_url
        with self.assertRaisesRegex(ValueError, "require an explicit TLS"):
            validate("postgresql://yuki:secret@db.example.test/yuki")
        with self.assertRaisesRegex(ValueError, "require an explicit TLS"):
            validate("postgresql://yuki:secret@db.example.test/yuki?sslmode=disable")
        with self.assertRaisesRegex(ValueError, "duplicate sslmode"):
            validate("postgresql://yuki:secret@db.example.test/yuki?SSLMODE=verify-full&sslmode=disable")
        validate("postgresql://yuki:secret@db.example.test/yuki?sslmode=verify-full")
        validate("postgresql://yuki:secret@localhost/yuki")
        validate("postgresql://yuki:secret@[::1]/yuki")

    def test_postgres_schema_initialization_uses_transaction_scoped_advisory_lock(self):
        from unittest.mock import MagicMock, call, patch

        connection = MagicMock()
        transaction = MagicMock()
        connection.transaction.return_value.__enter__.return_value = transaction
        pool = MagicMock()
        pool.connection.return_value.__enter__.return_value = connection
        store = object.__new__(PostgresConversationStore)
        store.pool = pool

        with patch.object(PostgresConversationStore, "_initialize_schema", wraps=PostgresConversationStore._initialize_schema) as _:
            # Exercise the production method with a mocked pool connection.
            PostgresConversationStore._initialize_schema(store)

        connection.execute.assert_any_call(
            "SELECT pg_advisory_xact_lock(%s)", (0x59554B495343484D,)
        )
        self.assertTrue(connection.transaction.called)
        self.assertGreater(connection.execute.call_count, 1)

    def test_postgres_schema_validation_rejects_missing_and_wrong_type_columns(self):
        from unittest.mock import MagicMock

        connection = MagicMock()
        connection.execute.return_value.fetchall.return_value = [
            {"table_name": "conversations", "column_name": "conversation_id", "data_type": "uuid"},
        ]
        with self.assertRaisesRegex(RuntimeError, "schema is incompatible"):
            PostgresConversationStore._validate_schema(connection)

    def test_postgres_schema_validation_accepts_expected_columns(self):
        from unittest.mock import MagicMock

        connection = MagicMock()
        expected = {
            "conversations": {
                "conversation_id": "text", "owner_id": "text", "title": "text",
                "created_at": "text", "updated_at": "text", "version": "integer",
                "archived": "boolean",
            },
            "conversation_messages": {
                "message_id": "text", "conversation_id": "text", "sequence": "integer",
                "role": "text", "content": "text", "idempotency_key": "text",
                "created_at": "text",
            },
            "conversation_generation_leases": {
                "conversation_id": "text", "owner_id": "text", "lease_token": "text",
                "expires_at": "double precision",
            },
            "conversation_generation_runs": {
                "generation_id": "text", "conversation_id": "text", "owner_id": "text",
                "request_id": "text", "user_message_id": "text", "status": "text",
                "checkpoint": "text", "started_at": "text", "updated_at": "text",
                "finished_at": "text",
            },
        }
        connection.execute.return_value.fetchall.return_value = [
            {"table_name": table, "column_name": column, "data_type": data_type}
            for table, columns in expected.items()
            for column, data_type in columns.items()
        ]
        PostgresConversationStore._validate_schema(connection)

    def test_postgres_sql_translates_transaction_and_placeholders(self):
        self.assertEqual(
            PostgresConversationStore._postgres_sql("BEGIN IMMEDIATE"),
            "BEGIN",
        )
        self.assertEqual(
            PostgresConversationStore._postgres_sql("SELECT * FROM items WHERE id=? AND owner=?"),
            "SELECT * FROM items WHERE id=%s AND owner=%s",
        )



    @unittest.skipUnless(os.environ.get("YUKI_TEST_POSTGRES_URL"), "PostgreSQL integration URL not configured")
    def test_postgres_concurrent_lease_claim_has_exactly_one_winner(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier

        store = PostgresConversationStore(
            os.environ["YUKI_TEST_POSTGRES_URL"], min_pool_size=2, max_pool_size=2
        )
        owner_id = "postgres-lease-race-" + uuid.uuid4().hex
        conversation = store.create_conversation(owner_id=owner_id)
        barrier = Barrier(2)

        def claim(token):
            barrier.wait(timeout=5)
            try:
                store.acquire_generation_lease(
                    owner_id=owner_id, conversation_id=conversation["conversation_id"],
                    lease_token=token, ttl_seconds=60,
                )
                return "won"
            except Exception as exc:
                from core.conversation_store import ConversationConflict
                if isinstance(exc, ConversationConflict):
                    return "conflict"
                raise

        try:
            with ThreadPoolExecutor(max_workers=2) as executor:
                outcomes = list(executor.map(claim, ("worker-a", "worker-b")))
            self.assertCountEqual(outcomes, ["won", "conflict"])
        finally:
            with store._connect() as db:
                db.execute("DELETE FROM conversations WHERE conversation_id=%s", (conversation["conversation_id"],))
            store.close()

    @unittest.skipUnless(os.environ.get("YUKI_TEST_POSTGRES_URL"), "PostgreSQL integration URL not configured")
    def test_postgres_store_conversation_generation_and_lease_contract(self):
        store = PostgresConversationStore(
            os.environ["YUKI_TEST_POSTGRES_URL"], min_pool_size=1, max_pool_size=2
        )
        conversation_id = None
        owner_id = "postgres-integration-" + uuid.uuid4().hex
        try:
            conversation = store.create_conversation(owner_id=owner_id)
            conversation_id = conversation["conversation_id"]
            user = store.append_message(
                owner_id=owner_id, conversation_id=conversation_id, role="user",
                content="PostgreSQL integration", idempotency_key="request-1",
                expected_version=0, generation_request_id="request-1",
            )
            self.assertEqual(user["version"], 1)
            self.assertEqual(len(store.list_interrupted_generations(
                owner_id=owner_id, conversation_id=conversation_id
            )), 1)
            lease_token = "lease-" + uuid.uuid4().hex
            lease = store.acquire_generation_lease(
                owner_id=owner_id, conversation_id=conversation_id,
                lease_token=lease_token,
            )
            self.assertEqual(lease["conversation_id"], conversation_id)
            self.assertTrue(store.release_generation_lease(
                owner_id=owner_id, conversation_id=conversation_id,
                lease_token=lease_token,
            ))
            self.assertTrue(store.finish_generation(
                owner_id=owner_id, conversation_id=conversation_id,
                request_id="request-1", status="cancelled",
            ))
        finally:
            if conversation_id:
                with store._connect() as db:
                    db.execute("DELETE FROM conversations WHERE conversation_id=%s", (conversation_id,))
            store.close()

if __name__ == "__main__":
    unittest.main()

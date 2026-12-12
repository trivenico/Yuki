import unittest

from core.postgres_conversation_store import PostgresConversationStore


class PostgresSQLTranslationTests(unittest.TestCase):
    def test_boolean_archive_predicates_use_postgres_literals(self):
        self.assertEqual(
            PostgresConversationStore._postgres_sql(
                "UPDATE conversations SET archived=1 WHERE conversation_id=?"
            ),
            "UPDATE conversations SET archived=TRUE WHERE conversation_id=%s",
        )

    def test_unresolved_memory_receipt_query_remains_postgres_compatible(self):
        translated = PostgresConversationStore._postgres_sql(
            """SELECT mo.request_id, mo.operation, mo.status, mo.created_at, mo.updated_at
               FROM conversation_memory_operations AS mo
               JOIN conversations AS c ON c.conversation_id=mo.conversation_id
               WHERE mo.owner_id=? AND mo.conversation_id=? AND c.owner_id=?
                 AND mo.status IN ('started', 'unknown')
               ORDER BY mo.updated_at ASC, mo.request_id ASC LIMIT ?"""
        )
        self.assertIn("mo.status IN ('started', 'unknown')", translated)
        self.assertIn("c.owner_id=%s", translated)
        self.assertEqual(translated.count("%s"), 4)
        self.assertNotIn("?", translated)

    def test_memory_history_join_query_remains_postgres_compatible(self):
        translated = PostgresConversationStore._postgres_sql(
            """SELECT m.*, mo.operation AS memory_operation,
                      mo.status AS memory_operation_status,
                      mo.result_json AS memory_result_json
               FROM conversation_messages AS m
               LEFT JOIN conversation_generation_runs AS gr
                 ON m.role='assistant' AND gr.user_message_id=(
                     SELECT u.message_id FROM conversation_messages AS u
                     WHERE u.conversation_id=m.conversation_id AND u.role='user'
                       AND u.sequence<m.sequence
                     ORDER BY u.sequence DESC LIMIT 1
                 )
               LEFT JOIN conversation_memory_operations AS mo
                 ON mo.owner_id=? AND mo.conversation_id=m.conversation_id
                    AND mo.request_id=gr.request_id
               WHERE m.conversation_id=? AND m.sequence>?
               ORDER BY m.sequence ASC LIMIT ?"""
        )
        self.assertIn("LEFT JOIN conversation_memory_operations AS mo", translated)
        self.assertIn("SELECT u.message_id FROM conversation_messages AS u", translated)
        self.assertEqual(translated.count("%s"), 4)
        self.assertNotIn("?", translated)

    def test_postgres_message_schema_and_upgrade_include_answer_digest(self):
        from unittest.mock import MagicMock

        instance = PostgresConversationStore.__new__(PostgresConversationStore)
        connection = MagicMock()
        context = MagicMock()
        context.__enter__.return_value = connection
        context.__exit__.return_value = False
        instance._connect = MagicMock(return_value=context)
        instance._initialize_schema()
        statements = [entry.args[0] for entry in connection.execute.call_args_list]
        create_messages = next(
            sql for sql in statements
            if "CREATE TABLE IF NOT EXISTS conversation_messages" in sql
        )
        self.assertIn("verification_json TEXT", create_messages)
        self.assertIn("verification_answer_sha256 TEXT", create_messages)
        self.assertTrue(any(
            "ADD COLUMN IF NOT EXISTS verification_answer_sha256 TEXT" in sql
            for sql in statements
        ))

    def test_archive_query_is_translated(self):
        self.assertEqual(
            PostgresConversationStore._postgres_sql(
                "SELECT * FROM conversations WHERE archived=0"
            ),
            "SELECT * FROM conversations WHERE archived=FALSE",
        )


if __name__ == "__main__":
    unittest.main()

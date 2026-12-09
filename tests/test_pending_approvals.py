"""Regression tests for durable, identity-bound pending approvals."""
import tempfile
import threading
import unittest
from pathlib import Path

from core.pending_approvals import SQLitePendingApprovalStore


class SQLitePendingApprovalStoreTests(unittest.TestCase):
    def make_store(self, directory, **kwargs):
        return SQLitePendingApprovalStore(str(Path(directory) / "pending.sqlite3"), **kwargs)

    def test_consume_is_bound_to_actor_and_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self.make_store(tmp)
            item = store.put(
                "notes.write", {"text": "hello"},
                {"skill_id": "notes.write", "arguments": {"text": "hello"}},
                actor="owner", session_id="session-a",
            )
            self.assertIsNone(store.consume(item.pending_id, actor="other", session_id="session-a"))
            self.assertIsNone(store.consume(item.pending_id, actor="owner", session_id="session-b"))
            consumed = store.consume(item.pending_id, actor="owner", session_id="session-a")
            self.assertIsNotNone(consumed)
            self.assertIsNone(store.consume(item.pending_id, actor="owner", session_id="session-a"))

    def test_claim_is_atomic_across_threads(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self.make_store(tmp)
            item = store.put(
                "notes.write", {"text": "hello"},
                {"skill_id": "notes.write", "arguments": {"text": "hello"}},
                actor="owner", session_id="session-a",
            )
            barrier = threading.Barrier(3)
            outcomes = []
            lock = threading.Lock()

            def claim():
                barrier.wait()
                result = store.consume(item.pending_id, actor="owner", session_id="session-a")
                with lock:
                    outcomes.append(result is not None)

            workers = [threading.Thread(target=claim) for _ in range(2)]
            for worker in workers:
                worker.start()
            barrier.wait()
            for worker in workers:
                worker.join(timeout=5)
            self.assertTrue(all(not worker.is_alive() for worker in workers))
            self.assertEqual(outcomes.count(True), 1)
            self.assertEqual(outcomes.count(False), 1)

    def test_tampering_any_approval_snapshot_field_is_rejected(self):
        import sqlite3
        mutations = (
            ("skill_id", "notes.delete"),
            ("arguments_json", '{"text":"tampered"}'),
            ("action_json", '{"arguments":{"text":"tampered"},"skill_id":"notes.write"}'),
            ("actor_hash", "0" * 64),
            ("session_hash", "1" * 64),
        )
        for column, value in mutations:
            with self.subTest(column=column), tempfile.TemporaryDirectory() as tmp:
                store = self.make_store(tmp)
                item = store.put(
                    "notes.write", {"text": "original"},
                    {"skill_id": "notes.write", "arguments": {"text": "original"}},
                    actor="owner", session_id="session-a",
                )
                self.assertEqual(len(item.action_digest), 64)
                db = sqlite3.connect(store.database_path)
                try:
                    db.execute(
                        f"UPDATE pending_approvals SET {column} = ? WHERE pending_id = ?",
                        (value, item.pending_id),
                    )
                    db.commit()
                finally:
                    db.close()
                self.assertIsNone(store.get(item.pending_id))
                self.assertIsNone(store.consume(item.pending_id, actor="owner", session_id="session-a"))

    def test_legacy_schema_rows_without_integrity_binding_are_rejected(self):
        import sqlite3
        from datetime import datetime, timedelta, timezone
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pending.sqlite3"
            db = sqlite3.connect(path)
            try:
                db.execute("""CREATE TABLE pending_approvals (
                    pending_id TEXT PRIMARY KEY, skill_id TEXT NOT NULL,
                    arguments_json TEXT NOT NULL, action_json TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                )""")
                db.execute(
                    "INSERT INTO pending_approvals VALUES (?, ?, ?, ?, ?)",
                    ("legacy-id", "notes.write", '{"text":"old"}',
                     '{"skill_id":"notes.write","arguments":{"text":"old"}}',
                     (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()),
                )
                db.commit()
            finally:
                db.close()
            store = SQLitePendingApprovalStore(str(path))
            self.assertIsNone(store.get("legacy-id"))
            self.assertIsNone(store.consume("legacy-id", actor="owner", session_id="session-a"))

    def test_rejects_oversized_or_non_json_snapshots(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self.make_store(tmp)
            with self.assertRaises(ValueError):
                store.put("skill", {"x": float("nan")}, {}, actor="owner", session_id="s")
            with self.assertRaises(ValueError):
                store.put("skill", {"x": "a" * (17 * 1024)}, {}, actor="owner", session_id="s")

    def test_capacity_is_enforced(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = self.make_store(tmp, max_pending=1)
            store.put("skill", {}, {}, actor="owner", session_id="s")
            with self.assertRaises(RuntimeError):
                store.put("skill", {}, {}, actor="owner", session_id="s")


if __name__ == "__main__":
    unittest.main()

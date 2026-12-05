import sqlite3
import tempfile
import unittest
from pathlib import Path

from automation.worker_health_store import WorkerHealthEventStore


class WorkerHealthEventStoreTests(unittest.TestCase):
    def test_owner_scoped_append_and_bounded_cursor_listing(self):
        with tempfile.TemporaryDirectory() as root:
            store = WorkerHealthEventStore(str(Path(root) / "missions.sqlite3"))
            first = store.append(
                owner_id="owner-a", worker_id="worker-1", kind="worker_configured",
                actor_id="owner-a", metadata={"status": "disabled"},
            )
            store.append(
                owner_id="owner-b", worker_id="worker-1", kind="worker_stopped",
                actor_id="owner-b",
            )
            second = store.append(
                owner_id="owner-a", worker_id="worker-1", kind="worker_stopping",
                actor_id="owner-a",
            )
            page = store.list_for_owner(owner_id="owner-a", after_sequence=first.sequence, limit=1)
            self.assertEqual([event.sequence for event in page], [second.sequence])
            self.assertEqual(
                [event.kind for event in store.list_for_owner(owner_id="owner-a")],
                ["worker_configured", "worker_stopping"],
            )
            self.assertEqual(store.list_for_owner(owner_id="owner-b")[0].kind, "worker_stopped")

    def test_event_rows_are_append_only(self):
        with tempfile.TemporaryDirectory() as root:
            path = str(Path(root) / "missions.sqlite3")
            store = WorkerHealthEventStore(path)
            event = store.append(
                owner_id="owner-a", worker_id="worker-1", kind="worker_stopped",
                actor_id="owner-a",
            )
            with sqlite3.connect(path) as db:
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(
                        "UPDATE worker_lifecycle_events SET kind='worker_stopping' WHERE sequence=?",
                        (event.sequence,),
                    )
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(
                        "DELETE FROM worker_lifecycle_events WHERE sequence=?",
                        (event.sequence,),
                    )

    def test_metadata_is_strictly_allow_listed_and_bounded(self):
        with tempfile.TemporaryDirectory() as root:
            store = WorkerHealthEventStore(str(Path(root) / "missions.sqlite3"))
            with self.assertRaises(ValueError):
                store.append(
                    owner_id="owner-a", worker_id="worker-1", kind="worker_stopped",
                    actor_id="owner-a", metadata={"prompt": "private"},
                )
            with self.assertRaises(ValueError):
                store.append(
                    owner_id="owner-a", worker_id="worker-1",
                    kind="supervisor_cycle_completed", actor_id="owner-a",
                    metadata={"processed_count": True},
                )

    def test_page_size_is_limited(self):
        with tempfile.TemporaryDirectory() as root:
            store = WorkerHealthEventStore(str(Path(root) / "missions.sqlite3"))
            with self.assertRaises(ValueError):
                store.list_for_owner(owner_id="owner-a", limit=101)


if __name__ == "__main__":
    unittest.main()

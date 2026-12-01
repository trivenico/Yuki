import hashlib
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from automation.workflow_store import WorkflowRunStore
from automation.worker_registry import (
    WorkerRegistry, WorkerSessionError,
)


class WorkerRegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.database = str(Path(self.tmp.name) / "workers.sqlite3")
        self.registry = WorkerRegistry(self.database)

    def test_concurrent_worker_and_workflow_store_initialization(self):
        database = str(Path(self.tmp.name) / "shared-init.sqlite3")
        barrier = threading.Barrier(2)
        instances = []
        errors = []

        def initialize(factory):
            try:
                barrier.wait(timeout=5)
                instances.append(factory(database))
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=initialize, args=(WorkerRegistry,)),
            threading.Thread(target=initialize, args=(WorkflowRunStore,)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertEqual(len(instances), 2)
        with sqlite3.connect(database) as db:
            tables = {
                row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        self.assertIn("automation_workers", tables)
        self.assertIn("workflow_runs", tables)


    def test_connections_enable_foreign_key_enforcement(self):
        with self.registry._connect() as db:
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_register_and_heartbeat_persist_only_session_digest(self):
        session = self.registry.register(
            "worker-a", metadata={"role": "research", "version": "1.2"},
        )
        self.assertEqual(session.worker_id, "worker-a")
        self.assertTrue(session.session_token)
        self.registry.heartbeat("worker-a", session_token=session.session_token)
        records = self.registry.list_workers()
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].status, "active")
        self.assertEqual(records[0].metadata["role"], "research")
        with sqlite3.connect(self.database) as db:
            stored = db.execute(
                "SELECT session_hash, metadata_json FROM automation_workers"
            ).fetchone()
        self.assertNotEqual(stored[0], session.session_token)
        self.assertNotIn(session.session_token, stored[1])

    def test_child_heartbeat_requires_current_parent_session_atomically(self):
        parent = self.registry.register("parent-worker")
        child = self.registry.register(
            "child-worker",
            metadata={
                "role": "specialist_pool_child",
                "parent_worker_id": parent.worker_id,
                "parent_session_hash": hashlib.sha256(
                    parent.session_token.encode("utf-8")
                ).hexdigest(),
            },
        )
        self.registry.heartbeat_child(
            child.worker_id, session_token=child.session_token,
            parent_worker_id=parent.worker_id,
            parent_session_token=parent.session_token,
        )
        before = next(
            item for item in self.registry.list_workers(limit=10)
            if item.worker_id == child.worker_id
        ).last_seen_at
        self.registry.register("parent-worker", metadata={"generation": 2})
        with self.assertRaises(WorkerSessionError):
            self.registry.heartbeat_child(
                child.worker_id, session_token=child.session_token,
                parent_worker_id=parent.worker_id,
                parent_session_token=parent.session_token,
            )
        after = next(
            item for item in self.registry.list_workers(limit=10)
            if item.worker_id == child.worker_id
        ).last_seen_at
        self.assertEqual(after, before)

    def test_child_registration_rejects_missing_or_invalid_parent_binding(self):
        parent = self.registry.register("parent-worker")
        parent_hash = hashlib.sha256(parent.session_token.encode("utf-8")).hexdigest()
        with self.assertRaises(WorkerSessionError):
            self.registry.register(
                "orphan-child",
                metadata={
                    "role": "specialist_pool_child",
                    "parent_worker_id": "missing-parent",
                    "parent_session_hash": parent_hash,
                },
            )
        with self.assertRaises(WorkerSessionError):
            self.registry.register(
                "self-child",
                metadata={
                    "role": "specialist_pool_child",
                    "parent_worker_id": "self-child",
                    "parent_session_hash": parent_hash,
                },
            )
        with self.assertRaises(WorkerSessionError):
            self.registry.register(
                "wrong-binding-child",
                metadata={
                    "role": "specialist_pool_child",
                    "parent_worker_id": parent.worker_id,
                    "parent_session_hash": "0" * 64,
                },
            )
        self.assertEqual(
            {item.worker_id for item in self.registry.list_workers()},
            {"parent-worker"},
        )

    def test_child_registration_rejects_stale_parent_and_preserves_existing_session(self):
        existing = self.registry.register("child-worker", metadata={"generation": 1})
        parent = self.registry.register("parent-worker")
        parent_hash = hashlib.sha256(parent.session_token.encode("utf-8")).hexdigest()
        with sqlite3.connect(self.database) as db:
            db.execute(
                "UPDATE automation_workers SET last_seen_at='2000-01-01T00:00:00+00:00' "
                "WHERE worker_id=?",
                (parent.worker_id,),
            )
        with self.assertRaises(WorkerSessionError):
            self.registry.register(
                "child-worker",
                metadata={
                    "role": "specialist_pool_child",
                    "parent_worker_id": parent.worker_id,
                    "parent_session_hash": parent_hash,
                },
            )
        self.registry.heartbeat(
            existing.worker_id, session_token=existing.session_token,
        )
        records = {item.worker_id: item for item in self.registry.list_workers()}
        self.assertEqual(records["child-worker"].metadata, {"generation": 1})

    def test_re_registration_fences_old_process_session(self):
        old = self.registry.register("worker-a")
        new = self.registry.register("worker-a", metadata={"generation": 2})
        with self.assertRaises(WorkerSessionError):
            self.registry.heartbeat("worker-a", session_token=old.session_token)
        self.registry.heartbeat("worker-a", session_token=new.session_token)
        self.assertEqual(self.registry.list_workers()[0].metadata, {"generation": 2})

    def test_stopping_worker_can_heartbeat_until_stopped(self):
        session = self.registry.register("worker-a")
        stopping = self.registry.set_status(
            "worker-a", session_token=session.session_token, status="stopping",
        )
        self.assertEqual(stopping.status, "stopping")
        self.registry.heartbeat("worker-a", session_token=session.session_token)
        stopped = self.registry.set_status(
            "worker-a", session_token=session.session_token, status="stopped",
        )
        self.assertEqual(stopped.status, "stopped")
        with self.assertRaises(WorkerSessionError):
            self.registry.heartbeat("worker-a", session_token=session.session_token)

    def test_stale_status_is_derived_without_mutating_record(self):
        session = self.registry.register("worker-a")
        with sqlite3.connect(self.database) as db:
            db.execute(
                "UPDATE automation_workers SET last_seen_at='2000-01-01T00:00:00+00:00'"
            )
        self.assertEqual(self.registry.list_workers(stale_after_seconds=5)[0].status, "stale")
        self.assertEqual(self.registry.list_workers(stale_after_seconds=5)[0].status, "stale")
        with self.assertRaises(WorkerSessionError):
            self.registry.heartbeat("worker-a", session_token=session.session_token)
        with self.assertRaises(WorkerSessionError):
            self.registry.assert_current_session(
                "worker-a", session_token=session.session_token,
            )
        replacement = self.registry.register("worker-a")
        self.registry.heartbeat("worker-a", session_token=replacement.session_token)
        self.assertEqual(self.registry.list_workers(stale_after_seconds=5)[0].status, "active")

    def test_stale_child_session_cannot_be_revived_by_heartbeat(self):
        parent = self.registry.register("parent-worker")
        child = self.registry.register(
            "child-worker",
            metadata={
                "role": "specialist_pool_child",
                "parent_worker_id": parent.worker_id,
                "parent_session_hash": hashlib.sha256(
                    parent.session_token.encode("utf-8")
                ).hexdigest(),
            },
        )
        with sqlite3.connect(self.database) as db:
            db.execute(
                "UPDATE automation_workers SET last_seen_at='2000-01-01T00:00:00+00:00' "
                "WHERE worker_id=?",
                (child.worker_id,),
            )
        with self.assertRaises(WorkerSessionError):
            self.registry.heartbeat_child(
                child.worker_id, session_token=child.session_token,
                parent_worker_id=parent.worker_id,
                parent_session_token=parent.session_token,
            )
        with self.assertRaises(WorkerSessionError):
            self.registry.assert_current_session(
                child.worker_id, session_token=child.session_token,
            )

    def test_child_session_is_fenced_when_parent_heartbeat_is_stale(self):
        parent = self.registry.register("parent-worker")
        child = self.registry.register(
            "child-worker",
            metadata={
                "role": "specialist_pool_child",
                "parent_worker_id": parent.worker_id,
                "parent_session_hash": hashlib.sha256(
                    parent.session_token.encode("utf-8")
                ).hexdigest(),
            },
        )
        with sqlite3.connect(self.database) as db:
            db.execute(
                "UPDATE automation_workers SET last_seen_at='2000-01-01T00:00:00+00:00' "
                "WHERE worker_id=?",
                (parent.worker_id,),
            )
        child_before = next(
            item for item in self.registry.list_workers(limit=10)
            if item.worker_id == child.worker_id
        ).last_seen_at
        with self.assertRaises(WorkerSessionError):
            self.registry.heartbeat_child(
                child.worker_id, session_token=child.session_token,
                parent_worker_id=parent.worker_id,
                parent_session_token=parent.session_token,
            )
        with self.assertRaises(WorkerSessionError):
            self.registry.assert_current_session(
                child.worker_id, session_token=child.session_token,
            )
        child_after = next(
            item for item in self.registry.list_workers(limit=10)
            if item.worker_id == child.worker_id
        ).last_seen_at
        self.assertEqual(child_after, child_before)

    def test_child_parent_binding_rejects_malformed_persisted_parent_id(self):
        parent = self.registry.register("parent-worker")
        child = self.registry.register(
            "child-worker",
            metadata={
                "role": "specialist_pool_child",
                "parent_worker_id": parent.worker_id,
                "parent_session_hash": hashlib.sha256(
                    parent.session_token.encode("utf-8")
                ).hexdigest(),
            },
        )
        with sqlite3.connect(self.database) as db:
            db.execute(
                "UPDATE automation_workers SET metadata_json=? WHERE worker_id=?",
                ('{"role":"specialist_pool_child","parent_worker_id":"\\ud800",'
                 '"parent_session_hash":"' + hashlib.sha256(
                     parent.session_token.encode("utf-8")
                 ).hexdigest() + '"}', child.worker_id),
            )
        with self.assertRaises(WorkerSessionError):
            self.registry.assert_current_session(
                child.worker_id, session_token=child.session_token,
            )
        with self.assertRaises(WorkerSessionError):
            self.registry.heartbeat(
                child.worker_id, session_token=child.session_token,
            )

    def test_read_and_heartbeat_fail_closed_on_malformed_persisted_timestamps(self):
        session = self.registry.register("worker-a")
        with sqlite3.connect(self.database) as db:
            db.execute(
                "UPDATE automation_workers SET last_seen_at='not-a-timestamp' "
                "WHERE worker_id=?",
                ("worker-a",),
            )
        with self.assertRaises(WorkerSessionError):
            self.registry.list_workers()
        with self.assertRaises(WorkerSessionError):
            self.registry.heartbeat(
                "worker-a", session_token=session.session_token,
            )

    def test_read_paths_fail_closed_on_tampered_metadata_shapes(self):
        session = self.registry.register("worker-a")
        with sqlite3.connect(self.database) as db:
            db.execute(
                "UPDATE automation_workers SET metadata_json='[]' WHERE worker_id=?",
                ("worker-a",),
            )
        with self.assertRaises(WorkerSessionError):
            self.registry.list_workers()
        with self.assertRaises(WorkerSessionError):
            self.registry.assert_current_session(
                "worker-a", session_token=session.session_token,
            )
        with sqlite3.connect(self.database) as db:
            db.execute(
                "UPDATE automation_workers SET metadata_json='{}' WHERE worker_id=?",
                ("worker-a",),
            )
        self.registry.assert_current_session(
            "worker-a", session_token=session.session_token,
        )

    def test_identity_and_metadata_reject_hostile_types_and_malformed_unicode(self):
        hostile_worker = type("WorkerIdSubclass", (str,), {})("worker-a")
        hostile_token = type("SessionTokenSubclass", (str,), {})("secret")
        hostile_metadata = type("MetadataSubclass", (dict,), {})({"role": "worker"})
        for worker_id in (hostile_worker, chr(0xD800)):
            with self.assertRaises(ValueError):
                self.registry.register(worker_id)
        with self.assertRaises(ValueError):
            self.registry.register("worker-a", metadata=hostile_metadata)
        with self.assertRaises(ValueError):
            self.registry.register("worker-a", metadata={"label": chr(0xD800)})
        session = self.registry.register("worker-a")
        with self.assertRaises(ValueError):
            self.registry.heartbeat("worker-a", session_token=hostile_token)
        with self.assertRaises(ValueError):
            self.registry.heartbeat("worker-a", session_token=chr(0xD800))
        self.registry.assert_current_session(
            "worker-a", session_token=session.session_token,
        )

    def test_metadata_and_limits_are_validated(self):
        with self.assertRaises(ValueError):
            self.registry.register(" ")
        with self.assertRaises(ValueError):
            self.registry.register("worker-a", metadata={"bad": object()})
        with self.assertRaises(ValueError):
            self.registry.register("worker-a", metadata={"payload": "x" * 5000})
        with self.assertRaises(ValueError):
            self.registry.list_workers(limit=1001)
        with self.assertRaises(ValueError):
            self.registry.list_workers(stale_after_seconds=0)

    def test_session_operations_fail_closed_for_unknown_or_stale_tokens(self):
        with self.assertRaises(WorkerSessionError):
            self.registry.heartbeat("worker-missing", session_token="unknown")
        session = self.registry.register("worker-a")
        with self.assertRaises(WorkerSessionError):
            self.registry.set_status(
                "worker-a", session_token="wrong-session", status="stopped",
            )
        self.registry.set_status(
            "worker-a", session_token=session.session_token, status="stopped",
        )
        with self.assertRaises(WorkerSessionError):
            self.registry.set_status(
                "worker-a", session_token=session.session_token, status="stopping",
            )

    def test_assert_current_session_rejects_replaced_session(self):
        old = self.registry.register("worker-a")
        self.registry.register("worker-a")
        with self.assertRaises(WorkerSessionError):
            self.registry.assert_current_session(
                "worker-a", session_token=old.session_token,
            )

    def test_assert_current_session_rejects_stopping_and_stopped(self):
        session = self.registry.register("worker-a")
        self.registry.set_status(
            "worker-a", session_token=session.session_token, status="stopping",
        )
        with self.assertRaises(WorkerSessionError):
            self.registry.assert_current_session(
                "worker-a", session_token=session.session_token,
            )


    def test_parent_shutdown_immediately_fences_child_session(self):
        parent = self.registry.register("parent-worker")
        child = self.registry.register(
            "child-worker",
            metadata={
                "role": "specialist_pool_child",
                "parent_worker_id": parent.worker_id,
                "parent_session_hash": hashlib.sha256(
                    parent.session_token.encode("utf-8")
                ).hexdigest(),
            },
        )
        child_before = next(
            item for item in self.registry.list_workers(limit=10)
            if item.worker_id == child.worker_id
        ).last_seen_at

        self.registry.set_status(
            parent.worker_id, session_token=parent.session_token, status="stopping",
        )
        with self.assertRaises(WorkerSessionError):
            self.registry.assert_current_session(
                child.worker_id, session_token=child.session_token,
            )
        with self.assertRaises(WorkerSessionError):
            self.registry.heartbeat_child(
                child.worker_id, session_token=child.session_token,
                parent_worker_id=parent.worker_id,
                parent_session_token=parent.session_token,
            )

        self.registry.set_status(
            parent.worker_id, session_token=parent.session_token, status="stopped",
        )
        with self.assertRaises(WorkerSessionError):
            self.registry.assert_current_session(
                child.worker_id, session_token=child.session_token,
            )
        child_after = next(
            item for item in self.registry.list_workers(limit=10)
            if item.worker_id == child.worker_id
        ).last_seen_at
        self.assertEqual(child_after, child_before)


if __name__ == "__main__":
    unittest.main()

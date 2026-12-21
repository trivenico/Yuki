import os
import stat
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, patch
from pathlib import Path

from core.durable_task_engine import DurableTaskEngine, TaskConflict, TaskEngineError, TaskNotFound


class DurableTaskEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "tasks.sqlite"
        self._engines = []
        self.engine = DurableTaskEngine(self.db)
        self._engines.append(self.engine)
        self.goal = self.engine.create_goal()

    def tearDown(self):
        for engine in reversed(self._engines):
            engine.close()
        self.tmp.cleanup()

    def test_singleton_worker_lock_is_exclusive_renewable_and_releasable(self):
        now = [1000.0]
        engine = DurableTaskEngine(":memory:", clock=lambda: now[0])
        self._engines.append(engine)
        self.addCleanup(engine.close)
        self.assertTrue(engine.acquire_worker_lock(
            "sandbox-execution", "worker-one", lease_seconds=60,
        ))
        self.assertFalse(engine.acquire_worker_lock(
            "sandbox-execution", "worker-two", lease_seconds=60,
        ))
        now[0] += 30
        self.assertTrue(engine.renew_worker_lock(
            "sandbox-execution", "worker-one", lease_seconds=60,
        ))
        self.assertTrue(engine.release_worker_lock(
            "sandbox-execution", "worker-one",
        ))
        self.assertTrue(engine.acquire_worker_lock(
            "sandbox-execution", "worker-two", lease_seconds=60,
        ))

    def test_failed_in_memory_initialization_closes_anchor_connection(self):
        anchor = MagicMock()
        with patch("core.durable_task_engine.sqlite3.connect", return_value=anchor), patch.object(
            DurableTaskEngine, "_connect",
            side_effect=sqlite3.OperationalError("schema initialization failed"),
        ):
            with self.assertRaises(sqlite3.OperationalError):
                DurableTaskEngine(":memory:")
        anchor.close.assert_called_once_with()

    def test_connection_setup_failure_closes_new_sqlite_handle(self):
        connection = MagicMock()
        connection.execute.side_effect = sqlite3.OperationalError("pragma failed")
        engine = DurableTaskEngine.__new__(DurableTaskEngine)
        engine._closed = False
        engine.db_path = "unused.sqlite"
        engine._memory_uri = False
        with patch("core.durable_task_engine.sqlite3.connect", return_value=connection):
            with self.assertRaises(sqlite3.OperationalError):
                engine._connect()
        connection.close.assert_called_once_with()

    def test_engine_close_is_idempotent_and_blocks_future_operations(self):
        engine = DurableTaskEngine(":memory:")
        self._engines.append(engine)
        goal = engine.create_goal()
        engine.close()
        engine.close()
        with self.assertRaises(RuntimeError):
            engine.get_goal(goal)

    def test_engine_context_manager_closes_resources(self):
        with DurableTaskEngine(":memory:") as engine:
            goal = engine.create_goal()
            self.assertEqual(engine.get_goal(goal)["state"], "active")
        with self.assertRaises(RuntimeError):
            engine.get_goal(goal)

    def test_in_memory_database_persists_across_engine_connections(self):
        engine = DurableTaskEngine(":memory:")
        goal = engine.create_goal()
        task = engine.submit(
            goal, "work", {"ok": True}, idempotency_key="memory-task"
        )
        claimed = engine.claim("memory-worker")
        self.assertEqual(claimed["id"], task["id"])
        completed = engine.complete(task["id"], "memory-worker", {"done": True})
        self.assertEqual(completed["state"], "succeeded")
        self.assertEqual(engine.get_task(task["id"])["result"], {"done": True})

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics only")
    def test_database_and_parent_directory_are_private(self):
        path = self.tmp.name
        self.assertEqual(stat.S_IMODE(Path(path).stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.db.stat().st_mode), 0o600)

    @unittest.skipUnless(hasattr(os, "O_NOFOLLOW"), "O_NOFOLLOW is unavailable")
    def test_database_symlink_is_rejected_without_modifying_target(self):
        target = self.db.parent / "target.sqlite"
        target.write_bytes(b"do not modify")
        link = self.db.parent / "linked.sqlite"
        link.symlink_to(target)
        with self.assertRaises(ValueError):
            DurableTaskEngine(link)
        self.assertEqual(target.read_bytes(), b"do not modify")

    @unittest.skipUnless(os.name == "posix", "POSIX hard-link semantics only")
    def test_database_hard_link_is_rejected(self):
        target = self.db.parent / "hardlink-target.sqlite"
        target.write_bytes(b"not a task database")
        alias = self.db.parent / "hardlink-alias.sqlite"
        os.link(target, alias)
        with self.assertRaisesRegex(ValueError, "database_hard_links_not_allowed"):
            DurableTaskEngine(alias)

    def test_corrupt_database_fails_closed_without_reinitializing_it(self):
        corrupt_path = self.db.parent / "corrupt.sqlite"
        original = b"not a sqlite database\\x00with trailing bytes"
        corrupt_path.write_bytes(original)

        with self.assertRaises(sqlite3.DatabaseError):
            DurableTaskEngine(corrupt_path)

        self.assertEqual(corrupt_path.read_bytes(), original)

    def test_corrupt_task_json_is_rejected_without_ambiguous_decoding(self):
        for index, malformed in enumerate((
            '{"role":"user","role":"system"}',
            '{"value":NaN}',
            '{"value":1e999}',
        )):
            with self.subTest(index=index):
                task = self.engine.submit(
                    self.goal, "work", {"safe": True},
                    idempotency_key=f"corrupt-task-json-{index}",
                )
                connection = sqlite3.connect(self.db)
                try:
                    connection.execute(
                        "UPDATE tasks SET payload_json=? WHERE id=?",
                        (malformed, task["id"]),
                    )
                    connection.commit()
                finally:
                    connection.close()
                with self.assertRaisesRegex(TaskEngineError, "task store contains invalid JSON"):
                    self.engine.get_task(task["id"])

    def test_corrupt_task_result_json_is_rejected_without_ambiguous_decoding(self):
        task = self.engine.submit(
            self.goal, "work", {}, idempotency_key="corrupt-task-result"
        )
        claimed = self.engine.claim("result-corruption-worker")
        self.assertEqual(claimed["id"], task["id"])
        self.engine.complete(task["id"], "result-corruption-worker", {"safe": True})
        connection = sqlite3.connect(self.db)
        try:
            connection.execute(
                "UPDATE tasks SET result_json=? WHERE id=?",
                ('{"result":"ok","result":"tampered"}', task["id"]),
            )
            connection.commit()
        finally:
            connection.close()
        with self.assertRaisesRegex(TaskEngineError, "task store contains invalid JSON"):
            self.engine.get_task(task["id"])

    def test_corrupt_event_json_is_rejected_without_ambiguous_decoding(self):
        for index, malformed in enumerate((
            '{"actor":"alice","actor":"mallory"}',
            '{"value":Infinity}',
            '{"value":1e999}',
        )):
            with self.subTest(index=index):
                connection = sqlite3.connect(self.db)
                try:
                    connection.execute(
                        "UPDATE run_events SET detail_json=? WHERE goal_id=? "
                        "AND event_type='goal.created'",
                        (malformed, self.goal),
                    )
                    connection.commit()
                finally:
                    connection.close()
                with self.assertRaisesRegex(TaskEngineError, "task store contains invalid JSON"):
                    self.engine.list_events(self.goal)

    def test_task_survives_engine_restart_and_emits_events(self):
        task = self.engine.submit(self.goal, "summarize", {"text": "hello"}, idempotency_key="one")
        again = DurableTaskEngine(self.db)
        self._engines.append(again)
        self.assertEqual(again.get_task(task["id"])["payload"], {"text": "hello"})
        self.assertEqual([e["event_type"] for e in again.list_events(self.goal)], ["goal.created", "task.queued"])

    def test_idempotency_returns_same_task_but_rejects_different_payload(self):
        a = self.engine.submit(self.goal, "summarize", {"v": 1}, idempotency_key="same")
        b = self.engine.submit(self.goal, "summarize", {"v": 1}, idempotency_key="same")
        self.assertEqual(a["id"], b["id"])
        with self.assertRaises(TaskConflict):
            self.engine.submit(self.goal, "summarize", {"v": 2}, idempotency_key="same")

    def test_idempotent_replay_after_goal_completion_returns_original_task(self):
        task = self.engine.submit(
            self.goal, "work", {"value": 1}, idempotency_key="terminal-replay"
        )
        self.engine.claim("terminal-replay-worker")
        self.engine.complete(task["id"], "terminal-replay-worker", {"done": True})
        self.assertEqual(self.engine.get_goal(self.goal)["state"], "completed")
        replay = self.engine.submit(
            self.goal, "work", {"value": 1}, idempotency_key="terminal-replay"
        )
        self.assertEqual(replay["id"], task["id"])
        with self.assertRaises(TaskConflict):
            self.engine.submit(
                self.goal, "work", {"value": 2}, idempotency_key="terminal-replay"
            )

    def test_idempotency_canonicalizes_payload_key_order(self):
        first = self.engine.submit(
            self.goal, "work", {"a": 1, "b": 2}, idempotency_key="canonical"
        )
        replay = self.engine.submit(
            self.goal, "work", {"b": 2, "a": 1}, idempotency_key="canonical"
        )
        self.assertEqual(first["id"], replay["id"])

    def test_idempotency_rejects_changed_execution_options(self):
        parent = self.engine.submit(self.goal, "parent", {}, idempotency_key="parent")
        self.engine.submit(self.goal, "child", {"v": 1}, idempotency_key="child", dependencies=[parent["id"]], max_attempts=2, delay_seconds=3)
        for kwargs in (
            {"dependencies": [], "max_attempts": 2, "delay_seconds": 3},
            {"dependencies": [parent["id"]], "max_attempts": 3, "delay_seconds": 3},
            {"dependencies": [parent["id"]], "max_attempts": 2, "delay_seconds": 4},
        ):
            with self.assertRaises(TaskConflict):
                self.engine.submit(self.goal, "child", {"v": 1}, idempotency_key="child", **kwargs)

    def test_dependencies_reject_strings_and_malformed_ids(self):
        with self.assertRaises(ValueError):
            self.engine.submit(self.goal, "work", {}, idempotency_key="string-deps", dependencies="task-id")
        with self.assertRaises(ValueError):
            self.engine.submit(self.goal, "work", {}, idempotency_key="bad-dep", dependencies=[None])

    def test_audit_insert_failure_rolls_back_task_submission(self):
        # Audit events and task state share one SQLite transaction. If the
        # audit sink cannot accept the event, no unaudited task may be queued.
        with sqlite3.connect(self.db) as connection:
            connection.execute(
                "CREATE TRIGGER reject_task_audit BEFORE INSERT ON run_events "
                "WHEN NEW.event_type = 'task.queued' "
                "BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END"
            )

        with self.assertRaises(sqlite3.IntegrityError):
            self.engine.submit(
                self.goal, "sensitive-work", {"value": "must-not-queue"},
                idempotency_key="audit-failure",
            )

        with sqlite3.connect(self.db) as connection:
            task_count = connection.execute(
                "SELECT COUNT(*) FROM tasks WHERE idempotency_key = ?",
                ("audit-failure",),
            ).fetchone()[0]
            event_types = [row[0] for row in connection.execute(
                "SELECT event_type FROM run_events WHERE goal_id = ? ORDER BY id",
                (self.goal,),
            )]
        self.assertEqual(task_count, 0)
        self.assertEqual(event_types, ["goal.created"])

    def test_task_mutations_roll_back_when_audit_insert_fails(self):
        cases = (
            ("task.claimed", "claim"),
            ("task.heartbeat", "heartbeat"),
            ("task.succeeded", "complete"),
            ("task.retry_queued", "fail"),
        )
        for index, (event_type, operation) in enumerate(cases):
            with self.subTest(operation=operation):
                task = self.engine.submit(
                    self.goal, f"audit-work-{index}", {}, idempotency_key=f"audit-rollback-{index}"
                )
                if operation != "claim":
                    self.engine.claim(f"audit-worker-{index}", task_types=[f"audit-work-{index}"])
                with sqlite3.connect(self.db) as connection:
                    connection.execute("DROP TRIGGER IF EXISTS reject_mutation_audit")
                    connection.execute(
                        "CREATE TRIGGER reject_mutation_audit BEFORE INSERT ON run_events "
                        f"WHEN NEW.event_type = '{event_type}' "
                        "BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END"
                    )

                with self.assertRaises(sqlite3.IntegrityError):
                    if operation == "claim":
                        self.engine.claim(f"audit-worker-{index}", task_types=[f"audit-work-{index}"])
                    elif operation == "heartbeat":
                        self.engine.heartbeat(task["id"], f"audit-worker-{index}")
                    elif operation == "complete":
                        self.engine.complete(
                            task["id"], f"audit-worker-{index}", {"must_not_commit": True}
                        )
                    else:
                        self.engine.fail(task["id"], f"audit-worker-{index}", "temporary")

                with sqlite3.connect(self.db) as connection:
                    row = connection.execute(
                        "SELECT state, result_json, lease_owner, lease_until "
                        "FROM tasks WHERE id=?", (task["id"],)
                    ).fetchone()
                    connection.execute("DROP TRIGGER reject_mutation_audit")

                if operation == "claim":
                    self.assertEqual(row[0], "queued")
                    self.assertIsNone(row[2])
                    self.assertIsNone(row[3])
                else:
                    self.assertEqual(row[0], "running")
                    self.assertEqual(row[2], f"audit-worker-{index}")
                    self.assertIsNotNone(row[3])
                if operation == "complete":
                    self.assertIsNone(row[1])

    def test_cancellation_and_lease_recovery_roll_back_when_audit_fails(self):
        # Cancellation and recovery must never publish state changes without
        # their corresponding durable audit records.
        queued = self.engine.submit(
            self.goal, "cancel-audit-work", {}, idempotency_key="cancel-audit-rollback"
        )
        with sqlite3.connect(self.db) as connection:
            connection.execute(
                "CREATE TRIGGER reject_cancel_audit BEFORE INSERT ON run_events "
                "WHEN NEW.event_type = 'task.cancelled' "
                "BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.engine.cancel_task(queued["id"])
        with sqlite3.connect(self.db) as connection:
            row = connection.execute(
                "SELECT state, lease_owner, lease_until FROM tasks WHERE id=?",
                (queued["id"],),
            ).fetchone()
            connection.execute("DROP TRIGGER reject_cancel_audit")
        self.assertEqual(row[0], "queued")
        self.assertIsNone(row[1])
        self.assertIsNone(row[2])

        now = [100.0]
        recovery_engine = DurableTaskEngine(self.db, clock=lambda: now[0])
        self._engines.append(recovery_engine)
        recovered_goal = recovery_engine.create_goal("audit-recovery")
        expired = recovery_engine.submit(
            recovered_goal, "recovery-audit-work", {},
            idempotency_key="recovery-audit-rollback", max_attempts=2,
        )
        recovery_engine.claim("recovery-audit-worker", lease_seconds=5, task_types=["recovery-audit-work"])
        now[0] += 6
        with sqlite3.connect(self.db) as connection:
            connection.execute(
                "CREATE TRIGGER reject_recovery_audit BEFORE INSERT ON run_events "
                "WHEN NEW.event_type = 'task.lease_expired' "
                "BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            recovery_engine.recover_expired_leases()
        with sqlite3.connect(self.db) as connection:
            row = connection.execute(
                "SELECT state, lease_owner, lease_until FROM tasks WHERE id=?",
                (expired["id"],),
            ).fetchone()
            connection.execute("DROP TRIGGER reject_recovery_audit")
        self.assertEqual(row[0], "running")
        self.assertEqual(row[1], "recovery-audit-worker")
        self.assertEqual(row[2], 105.0)

    def test_goal_state_changes_roll_back_when_audit_insert_fails(self):
        # Goal state and all task cancellation events must be committed as one
        # unit; a failed audit write must not leave a partially cancelled goal.
        with sqlite3.connect(self.db) as connection:
            connection.execute(
                "CREATE TRIGGER reject_goal_pause_audit BEFORE INSERT ON run_events "
                "WHEN NEW.event_type = 'goal.paused' "
                "BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.engine.set_goal_state(self.goal, "paused")
        with sqlite3.connect(self.db) as connection:
            goal_state = connection.execute(
                "SELECT state FROM goals WHERE id=?", (self.goal,)
            ).fetchone()[0]
            connection.execute("DROP TRIGGER reject_goal_pause_audit")
        self.assertEqual(goal_state, "active")

        task = self.engine.submit(
            self.goal, "goal-cancel-audit-work", {},
            idempotency_key="goal-cancel-audit-rollback",
        )
        with sqlite3.connect(self.db) as connection:
            connection.execute(
                "CREATE TRIGGER reject_goal_cancel_audit BEFORE INSERT ON run_events "
                "WHEN NEW.event_type = 'task.cancelled' "
                "BEGIN SELECT RAISE(ABORT, 'audit unavailable'); END"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.engine.set_goal_state(self.goal, "cancelled")
        with sqlite3.connect(self.db) as connection:
            goal_state = connection.execute(
                "SELECT state FROM goals WHERE id=?", (self.goal,)
            ).fetchone()[0]
            task_state = connection.execute(
                "SELECT state FROM tasks WHERE id=?", (task["id"],)
            ).fetchone()[0]
            connection.execute("DROP TRIGGER reject_goal_cancel_audit")
        self.assertEqual(goal_state, "active")
        self.assertEqual(task_state, "queued")

    def test_worker_error_details_are_not_persisted(self):
        task = self.engine.submit(self.goal, "work", {}, idempotency_key="redact", max_attempts=1)
        self.engine.claim("worker")
        secret = "api_key=very-secret-value"
        self.engine.fail(task["id"], "worker", secret)
        self.assertNotIn("very-secret-value", self.engine.get_task(task["id"])["last_error"])
        events = self.engine.list_events(self.goal)
        self.assertNotIn("very-secret-value", str(events))

    def test_invalid_lease_and_delay_numbers_are_rejected(self):
        for index, invalid_delay in enumerate((float("nan"), float("inf"), True, 10 ** 1000)):
            with self.subTest(delay_type=type(invalid_delay).__name__, index=index):
                with self.assertRaises(ValueError):
                    self.engine.submit(
                        self.goal, "work", {},
                        idempotency_key=f"invalid-delay-{index}",
                        delay_seconds=invalid_delay,
                    )
        with self.assertRaises(ValueError):
            self.engine.claim("worker", lease_seconds=True)
        with self.assertRaises(ValueError):
            self.engine.heartbeat("missing", "worker", lease_seconds=True)

        task = self.engine.submit(
            self.goal, "work", {}, idempotency_key="invalid-retry-delay"
        )
        self.engine.claim("worker")
        for invalid_retry_delay in (float("inf"), float("nan"), 10 ** 1000, True):
            with self.subTest(retry_delay_type=type(invalid_retry_delay).__name__):
                with self.assertRaises(ValueError):
                    self.engine.fail(
                        task["id"], "worker", "error",
                        retry_delay_seconds=invalid_retry_delay,
                    )

    def test_dependencies_gate_claim_until_parent_succeeds(self):
        first = self.engine.submit(self.goal, "collect", {}, idempotency_key="a")
        second = self.engine.submit(self.goal, "analyze", {}, idempotency_key="b", dependencies=[first["id"]])
        self.assertEqual(self.engine.claim("worker")["id"], first["id"])
        self.assertIsNone(self.engine.claim("worker"))
        self.engine.complete(first["id"], "worker", {"ok": True})
        self.assertEqual(self.engine.claim("worker")["id"], second["id"])

    def test_failure_retries_only_to_configured_attempt_limit(self):
        task = self.engine.submit(self.goal, "transient", {}, idempotency_key="retry", max_attempts=2)
        claimed = self.engine.claim("worker")
        self.assertEqual(claimed["id"], task["id"])
        self.assertEqual(self.engine.fail(task["id"], "worker", "temporary")["state"], "queued")
        claimed = self.engine.claim("worker")
        self.assertEqual(claimed["attempts"], 2)
        self.assertEqual(self.engine.fail(task["id"], "worker", "permanent")["state"], "failed")

    def test_failed_dependency_marks_descendant_failed_instead_of_stranding_it(self):
        parent = self.engine.submit(self.goal, "parent", {}, idempotency_key="parent", max_attempts=1)
        child = self.engine.submit(self.goal, "child", {}, idempotency_key="child", dependencies=[parent["id"]])
        self.engine.claim("worker")
        self.engine.fail(parent["id"], "worker", "permanent failure")
        self.assertEqual(self.engine.get_task(child["id"])["state"], "failed")
        self.assertIsNone(self.engine.claim("worker"))

    def test_expired_lease_recovery_and_stale_worker_rejected(self):
        now = [100.0]
        engine = DurableTaskEngine(self.db, clock=lambda: now[0])
        self._engines.append(engine)
        goal = engine.create_goal()
        task = engine.submit(goal, "work", {}, idempotency_key="lease", max_attempts=2)
        engine.claim("worker-a", lease_seconds=5)
        now[0] += 6
        self.assertEqual(engine.recover_expired_leases(), 1)
        with self.assertRaises(TaskConflict):
            engine.complete(task["id"], "worker-a", {})
        self.assertEqual(engine.claim("worker-b")["id"], task["id"])

    def test_concurrent_workers_claim_distinct_tasks(self):
        first = self.engine.submit(self.goal, "work", {"n": 1}, idempotency_key="concurrent-1")
        second = self.engine.submit(self.goal, "work", {"n": 2}, idempotency_key="concurrent-2")
        barrier = threading.Barrier(2)
        claimed = []
        errors = []

        def claim(worker):
            try:
                barrier.wait(timeout=5)
                claimed.append(self.engine.claim(worker)["id"])
            except Exception as exc:
                errors.append(exc)

        workers = [
            threading.Thread(target=claim, args=("worker-a",)),
            threading.Thread(target=claim, args=("worker-b",)),
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)
        self.assertFalse(any(worker.is_alive() for worker in workers), "claim workers timed out")
        self.assertEqual(errors, [])
        self.assertEqual(len(claimed), 2)
        self.assertEqual(set(claimed), {first["id"], second["id"]})

    def test_concurrent_initialization_serializes_legacy_schema_migration(self):
        path = self.db.parent / "concurrent-migration.sqlite"
        legacy = DurableTaskEngine(path)
        legacy.close()
        with sqlite3.connect(path) as connection:
            connection.execute(
                "ALTER TABLE tasks DROP COLUMN submission_fingerprint"
            )

        barrier = threading.Barrier(3)
        engines = []
        errors = []

        def initialize():
            try:
                barrier.wait(timeout=10)
                engines.append(DurableTaskEngine(path))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=initialize) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait(timeout=10)
        for thread in threads:
            thread.join(timeout=20)

        try:
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            self.assertEqual(errors, [])
            self.assertEqual(len(engines), 2)
            with sqlite3.connect(path) as connection:
                columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(tasks)")
                }
            self.assertIn("submission_fingerprint", columns)
        finally:
            for engine in engines:
                engine.close()

    def test_existing_database_gets_fingerprint_migration(self):
        # Simulate the pre-fingerprint schema; opening the engine must migrate
        # additively rather than requiring a destructive database rebuild.
        legacy_db = Path(self.tmp.name) / "legacy.sqlite"
        conn = sqlite3.connect(legacy_db)
        try:
            conn.executescript("""
                CREATE TABLE goals(
                    id TEXT PRIMARY KEY, state TEXT NOT NULL,
                    created_at REAL NOT NULL, updated_at REAL NOT NULL
                );
                CREATE TABLE tasks(
                    id TEXT PRIMARY KEY, goal_id TEXT NOT NULL,
                    task_type TEXT NOT NULL, payload_json TEXT NOT NULL, result_json TEXT,
                    state TEXT NOT NULL, idempotency_key TEXT NOT NULL,
                    attempts INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL,
                    available_at REAL NOT NULL, lease_owner TEXT, lease_until REAL,
                    last_error TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL,
                    UNIQUE(goal_id,idempotency_key)
                );
            """)
        finally:
            conn.close()
        migrated = DurableTaskEngine(legacy_db)
        self._engines.append(migrated)
        conn = sqlite3.connect(legacy_db)
        try:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(tasks)")}
        finally:
            conn.close()
        self.assertIn("submission_fingerprint", columns)
        goal = migrated.create_goal("migrated-goal")
        task = migrated.submit(goal, "work", {}, idempotency_key="new-task")
        self.assertIsNotNone(task["submission_fingerprint"])

        # A pre-migration row has no verifiable fingerprint and must not be
        # silently accepted as an idempotent replay with unknown options.
        conn = sqlite3.connect(legacy_db)
        try:
            conn.execute(
                """INSERT INTO tasks(
                    id, goal_id, task_type, payload_json, state, idempotency_key,
                    attempts, max_attempts, available_at, created_at, updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                ("legacy-task", goal, "work", "{}", "queued", "legacy-key", 0, 3, 0, 0, 0),
            )
            conn.commit()
        finally:
            conn.close()
        with self.assertRaises(TaskConflict):
            migrated.submit(goal, "work", {}, idempotency_key="legacy-key")

    def test_goal_state_rejects_non_string_values_with_value_error(self):
        for invalid_state in (None, [], {}, 1):
            with self.subTest(state_type=type(invalid_state).__name__):
                with self.assertRaises(ValueError):
                    self.engine.set_goal_state(self.goal, invalid_state)

    def test_resume_reconciles_goal_completed_while_paused(self):
        task = self.engine.submit(
            self.goal, "work", {}, idempotency_key="resume-terminal-reconcile"
        )
        self.engine.claim("resume-worker")
        self.engine.set_goal_state(self.goal, "paused")
        self.engine.complete(task["id"], "resume-worker", {"done": True})
        self.assertEqual(self.engine.get_goal(self.goal)["state"], "paused")
        resumed = self.engine.set_goal_state(self.goal, "active")
        self.assertEqual(resumed["state"], "completed")
        event_types = [event["event_type"] for event in self.engine.list_events(self.goal)]
        self.assertEqual(event_types.count("goal.completed"), 1)

    def test_completed_goal_cannot_be_cancelled_or_reopened(self):
        task = self.engine.submit(
            self.goal, "work", {}, idempotency_key="completed-goal-terminal"
        )
        self.engine.claim("terminal-worker")
        self.engine.complete(task["id"], "terminal-worker", {"done": True})
        self.assertEqual(self.engine.get_goal(self.goal)["state"], "completed")
        with self.assertRaises(TaskConflict):
            self.engine.set_goal_state(self.goal, "cancelled")
        with self.assertRaises(TaskConflict):
            self.engine.set_goal_state(self.goal, "active")
        self.assertEqual(self.engine.get_goal(self.goal)["state"], "completed")

    def test_goal_cancellation_emits_per_task_audit_events(self):
        task = self.engine.submit(
            self.goal, "work", {}, idempotency_key="goal-cancel-audit"
        )
        # A queued task can be cancelled atomically before any worker starts.
        self.engine.set_goal_state(self.goal, "cancelled")
        self.assertEqual(self.engine.get_task(task["id"])["state"], "cancelled")
        events = self.engine.list_events(self.goal)
        task_cancel_events = [
            event for event in events
            if event["task_id"] == task["id"] and event["event_type"] == "task.cancelled"
        ]
        goal_cancel_events = [
            event for event in events
            if event["task_id"] is None and event["event_type"] == "goal.cancelled"
        ]
        self.assertEqual(len(task_cancel_events), 1)
        self.assertEqual(goal_cancel_events[-1]["detail"]["cancelled_task_count"], 1)

    def test_goal_cancellation_race_with_completion_has_one_terminal_task_event(self):
        task = self.engine.submit(
            self.goal, "work", {}, idempotency_key="goal-cancel-race"
        )
        self.engine.claim("race-worker")
        barrier = threading.Barrier(2)
        errors = []

        def complete():
            try:
                barrier.wait(timeout=5)
                self.engine.complete(task["id"], "race-worker", {"done": True})
            except TaskConflict:
                # Expected if goal cancellation invalidates the lease first.
                pass
            except Exception as exc:
                errors.append(exc)

        def cancel_goal():
            try:
                barrier.wait(timeout=5)
                self.engine.set_goal_state(self.goal, "cancelled")
            except TaskConflict:
                # Expected if completion commits first and makes the goal terminal.
                pass
            except Exception as exc:
                errors.append(exc)

        workers = [
            threading.Thread(target=complete),
            threading.Thread(target=cancel_goal),
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)
        self.assertFalse(any(worker.is_alive() for worker in workers), "race workers timed out")
        self.assertEqual(errors, [])
        final_task = self.engine.get_task(task["id"])
        # The engine refuses goal cancellation while a task is running, so
        # completion must win this race without a task-cancelled event.
        self.assertEqual(final_task["state"], "succeeded")
        events = [
            event for event in self.engine.list_events(self.goal)
            if event["task_id"] == task["id"]
            and event["event_type"] in {"task.succeeded", "task.cancelled"}
        ]
        self.assertEqual(len(events), 1)

    def test_running_task_can_only_be_recovered_after_lease_expiry(self):
        now = [100.0]
        engine = DurableTaskEngine(self.db, clock=lambda: now[0])
        goal = engine.create_goal()
        task = engine.submit(
            goal, "work", {}, idempotency_key="expiry-cancel",
            max_attempts=1,
        )
        engine.claim("expiry-worker", lease_seconds=5)
        with self.assertRaises(TaskConflict):
            engine.cancel_task(task["id"])
        with self.assertRaises(TaskConflict):
            engine.set_goal_state(goal, "cancelled")
        now[0] += 6
        self.assertEqual(engine.recover_expired_leases(), 1)
        self.assertEqual(engine.get_task(task["id"])["state"], "failed")
        # Exhausting the only attempt terminally completes the goal.
        # Terminal goals cannot be reopened or cancelled afterward.
        self.assertEqual(engine.get_goal(goal)["state"], "completed")
        with self.assertRaises(TaskConflict):
            engine.set_goal_state(goal, "cancelled")

    def test_running_task_cannot_be_cancelled_while_side_effect_may_be_active(self):
        task = self.engine.submit(
            self.goal, "work", {}, idempotency_key="running-cancel-guard"
        )
        self.engine.claim("active-worker")
        with self.assertRaises(TaskConflict):
            self.engine.cancel_task(task["id"])
        with self.assertRaises(TaskConflict):
            self.engine.set_goal_state(self.goal, "cancelled")
        self.assertEqual(self.engine.get_task(task["id"])["state"], "running")
        self.assertEqual(self.engine.get_goal(self.goal)["state"], "active")
        # The worker retains ownership and can report its real outcome.
        self.assertEqual(
            self.engine.complete(task["id"], "active-worker", {"done": True})["state"],
            "succeeded",
        )

    def test_pause_cancel_and_reject_new_work_when_goal_not_active(self):
        self.engine.set_goal_state(self.goal, "paused")
        with self.assertRaises(TaskConflict):
            self.engine.submit(self.goal, "work", {}, idempotency_key="paused")
        self.engine.set_goal_state(self.goal, "cancelled")
        with self.assertRaises(TaskConflict):
            self.engine.submit(self.goal, "work", {}, idempotency_key="cancelled")

    def test_payload_size_is_bounded(self):
        with self.assertRaises(ValueError):
            self.engine.submit(self.goal, "work", {"text": "x" * 1_000_100}, idempotency_key="large")

    def test_unknown_goal_and_task_are_clear_errors(self):
        with self.assertRaises(TaskNotFound):
            self.engine.get_task("missing")
        with self.assertRaises(TaskNotFound):
            self.engine.submit("missing", "work", {}, idempotency_key="x")


    def test_process_exit_rolls_back_uncommitted_task_mutation(self):
        task = self.engine.submit(
            self.goal, "crash-recovery-work", {},
            idempotency_key="process-crash-rollback",
        )
        before_events = self.engine.list_events(self.goal)

        # Simulate a worker process dying after its state UPDATE reaches
        # SQLite's transaction but before the audit event and COMMIT. The
        # operating system closes the process handles; SQLite must recover
        # the last committed state rather than expose the partial mutation.
        child = """
import os
import sqlite3
import sys

connection = sqlite3.connect(sys.argv[1], timeout=5.0)
connection.execute("BEGIN IMMEDIATE")
connection.execute(
    "UPDATE tasks SET state='succeeded', result_json='{}' WHERE id=?",
    (sys.argv[2],),
)
os._exit(73)
"""
        completed = subprocess.run(
            [sys.executable, "-c", child, str(self.db), task["id"]],
            capture_output=True,
            timeout=10,
            check=False,
        )
        self.assertEqual(completed.returncode, 73, completed.stderr.decode("utf-8", "replace"))

        # Re-open through the engine after SQLite performs crash recovery.
        recovered = self.engine.get_task(task["id"])
        self.assertEqual(recovered["state"], "queued")
        self.assertIsNone(recovered["result"])
        self.assertEqual(self.engine.list_events(self.goal), before_events)


if __name__ == "__main__":
    unittest.main()

from contextlib import closing
import multiprocessing
import sqlite3
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from automation.workflow_store import (
    WorkflowConflict, WorkflowRunStore, WorkflowTransitionError, _bounded_json,
)



def _claim_one_workflow_in_process(database_path, worker_id, barrier, results):
    try:
        store = WorkflowRunStore(database_path)
        barrier.wait(timeout=30)
        claimed = store.claim_next(worker_id=worker_id)
        results.put(("ok", claimed.run_id if claimed is not None else None))
    except BaseException as exc:
        results.put(("error", type(exc).__name__))


class WorkflowRunStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "workflows.sqlite3"))
        self.definition = [
            {"name": "review", "action": "emit", "argument": "check this", "requires_approval": True}
        ]

    def create(self, key="workflow-1"):
        return self.store.create(
            idempotency_key=key, workflow_name="release-check", definition=self.definition
        )

    def test_existing_database_migrates_legacy_rows_as_unowned(self):
        path = Path(self.tmp.name) / "legacy-workflows.sqlite3"
        with closing(sqlite3.connect(path)) as db:
            db.execute("""
                CREATE TABLE workflow_runs (
                    run_id TEXT PRIMARY KEY,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    request_digest TEXT NOT NULL,
                    workflow_name TEXT NOT NULL,
                    definition_json TEXT NOT NULL,
                    state TEXT NOT NULL,
                    result_json TEXT,
                    error_code TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 0,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    lease_owner TEXT,
                    lease_expires_at TEXT,
                    approved_by TEXT,
                    approved_at TEXT,
                    approval_digest TEXT,
                    approved_session_hash TEXT
                )
            """)
            db.execute("""
                INSERT INTO workflow_runs (
                    run_id, idempotency_key, request_digest, workflow_name,
                    definition_json, state, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                "legacy-run", "legacy-key", "legacy-digest", "legacy-workflow",
                "[]", "queued", "2026-01-01T00:00:00+00:00",
                "2026-01-01T00:00:00+00:00",
            ))
            db.commit()

        migrated = WorkflowRunStore(str(path))
        legacy = migrated.get("legacy-run")
        self.assertIsNotNone(legacy)
        self.assertIsNone(legacy.owner_id)
        self.assertIsNone(migrated.get("legacy-run", owner_id="alice"))
        self.assertEqual(migrated.list_runs(owner_id="alice"), [])
        self.assertEqual([run.run_id for run in migrated.list_runs()], ["legacy-run"])

        owned = migrated.create(
            idempotency_key="new-owner-key", workflow_name="new-workflow",
            definition=self.definition, owner_id="alice",
        )
        self.assertEqual(owned.owner_id, "alice")
        with migrated._connect() as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "UPDATE workflow_runs SET owner_id='bob' WHERE run_id=?",
                    (owned.run_id,),
                )
        self.assertEqual(migrated.get(owned.run_id).owner_id, "alice")

    def test_create_and_idempotent_retry(self):
        first = self.create()
        second = self.create()
        self.assertEqual(first.run_id, second.run_id)
        self.assertEqual(first.state, "queued")
        self.assertEqual(first.version, 0)
        self.assertEqual(first.definition, self.definition)

    def test_concurrent_idempotent_creates_return_same_run(self):
        results = []
        errors = []
        barrier = threading.Barrier(6)

        def create():
            try:
                barrier.wait(timeout=3)
                results.append(self.create(key="concurrent-key").run_id)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=create) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 6)
        self.assertEqual(len(set(results)), 1)

    def test_claim_next_is_atomic_across_independent_processes(self):
        run = self.create(key="cross-process-single-claim")
        approved = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=run.version,
        )
        context = multiprocessing.get_context("spawn")
        worker_count = 6
        barrier = context.Barrier(worker_count)
        results = context.Queue()
        processes = [
            context.Process(
                target=_claim_one_workflow_in_process,
                args=(self.store.database_path, f"process-worker-{index}", barrier, results),
            )
            for index in range(worker_count)
        ]
        try:
            for process in processes:
                process.start()
            for process in processes:
                process.join(timeout=45)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)
                    self.fail("workflow claim process did not finish")
                self.assertEqual(process.exitcode, 0)
            outcomes = [results.get(timeout=5) for _ in processes]
        finally:
            for process in processes:
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=5)
            results.close()
            results.join_thread()

        errors = [item for item in outcomes if item[0] != "ok"]
        claims = [item[1] for item in outcomes if item[0] == "ok" and item[1] is not None]
        empty = [item for item in outcomes if item == ("ok", None)]
        self.assertEqual(errors, [])
        self.assertEqual(len(claims), 1)
        self.assertEqual(claims[0], approved.run_id)
        self.assertEqual(len(empty), worker_count - 1)
        final = self.store.get(approved.run_id)
        self.assertEqual(final.state, "running")
        self.assertEqual(final.attempts, 1)

    def test_claim_next_is_atomic_across_workers(self):
        queued = self.create(key="single-claim")
        queued = self.store.approve(queued.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=queued.version)
        barrier = threading.Barrier(8)
        claims = []
        errors = []

        def claim(worker):
            try:
                barrier.wait(timeout=3)
                claims.append(self.store.claim_next(worker_id=worker))
            except Exception as exc:
                errors.append(exc)

        workers = [threading.Thread(target=claim, args=(f"worker-{i}",)) for i in range(8)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=5)
        self.assertEqual(errors, [])
        winners = [claim for claim in claims if claim is not None]
        self.assertEqual(len(winners), 1)
        self.assertEqual(winners[0].run_id, queued.run_id)
        self.assertEqual(winners[0].state, "running")
        self.assertEqual(winners[0].attempts, 1)

    def test_lease_renewal_is_owner_and_version_bound(self):
        queued = self.create(key="renew")
        queued = self.store.approve(queued.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=queued.version)
        claimed = self.store.claim_next(worker_id="worker-a", lease_seconds=30)
        self.assertEqual(claimed.run_id, queued.run_id)
        renewed = self.store.renew_lease(
            claimed.run_id, worker_id="worker-a", expected_version=claimed.version,
            lease_seconds=60,
        )
        self.assertEqual(renewed.version, claimed.version + 1)
        self.assertGreater(
            datetime.fromisoformat(renewed.lease_expires_at),
            datetime.fromisoformat(claimed.lease_expires_at),
        )
        with self.assertRaises(WorkflowTransitionError):
            self.store.renew_lease(
                renewed.run_id, worker_id="worker-b", expected_version=renewed.version
            )
        with self.assertRaises(WorkflowConflict):
            self.store.renew_lease(
                renewed.run_id, worker_id="worker-a", expected_version=claimed.version
            )

    def test_claim_lease_starts_after_waiting_for_write_lock(self):
        queued = self.create(key="claim-after-lock-wait")
        approved = self.store.approve(
            queued.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=queued.version,
        )

        lock = sqlite3.connect(self.store.database_path, timeout=5.0)
        lock.execute("BEGIN IMMEDIATE")
        real_datetime = datetime
        clock_called = threading.Event()

        class ObservedClock:
            @staticmethod
            def now(tz=None):
                clock_called.set()
                return real_datetime.now(tz)

        outcome = []

        def claim():
            try:
                with patch("automation.workflow_store.datetime", ObservedClock):
                    outcome.append(self.store.claim_next(
                        worker_id="worker-claim-lock-wait", lease_seconds=30,
                    ))
            except BaseException as exc:
                outcome.append(exc)

        worker = threading.Thread(target=claim)
        try:
            worker.start()
            # The clock must not be sampled while BEGIN IMMEDIATE is blocked.
            self.assertFalse(clock_called.wait(timeout=0.5))
            time.sleep(2.0)
            released_at = real_datetime.now(timezone.utc)
        finally:
            lock.rollback()
            lock.close()
            worker.join(timeout=5)

        self.assertFalse(worker.is_alive(), "claim did not leave the SQLite lock wait")
        self.assertEqual(len(outcome), 1)
        self.assertIsNotNone(outcome[0])
        self.assertEqual(outcome[0].run_id, approved.run_id)
        self.assertTrue(clock_called.is_set())
        expiry = datetime.fromisoformat(outcome[0].lease_expires_at)
        self.assertGreaterEqual(expiry, released_at + timedelta(seconds=29.5))

    def test_expired_lease_cannot_be_renewed(self):
        queued = self.create(key="expired-renew")
        queued = self.store.approve(queued.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=queued.version)
        claimed = self.store.claim_next(worker_id="worker-a", lease_seconds=1)
        self.assertEqual(claimed.run_id, queued.run_id)
        # Use an independent connection rather than depending on the store's
        # private context-manager implementation.
        db = sqlite3.connect(self.store.database_path)
        try:
            with db:
                db.execute(
                    "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                    ((datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat(), claimed.run_id),
                )
        finally:
            db.close()
        with self.assertRaises(WorkflowConflict):
            self.store.renew_lease(
                claimed.run_id, worker_id="worker-a", expected_version=claimed.version
            )

    def test_lease_expiring_while_waiting_for_write_lock_cannot_be_renewed(self):
        queued = self.create(key="renew-after-lock-wait")
        approved = self.store.approve(
            queued.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=queued.version,
        )
        claimed = self.store.claim_next(worker_id="worker-lock-wait", lease_seconds=1)
        self.assertEqual(claimed.run_id, approved.run_id)

        lock = sqlite3.connect(self.store.database_path, timeout=5.0)
        lock.execute("BEGIN IMMEDIATE")
        clock_called = threading.Event()
        real_datetime = datetime

        class ObservedClock:
            @staticmethod
            def now(tz=None):
                clock_called.set()
                return real_datetime.now(tz)

        outcome = []

        def renew():
            try:
                with patch("automation.workflow_store.datetime", ObservedClock):
                    outcome.append(self.store.renew_lease(
                        claimed.run_id, worker_id="worker-lock-wait",
                        expected_version=claimed.version, lease_seconds=30,
                    ))
            except BaseException as exc:
                outcome.append(exc)

        worker = threading.Thread(target=renew)
        try:
            worker.start()
            # The pre-fix implementation samples its clock before it blocks on
            # BEGIN IMMEDIATE. The fixed implementation cannot sample it yet.
            clock_called.wait(timeout=0.5)
            time.sleep(1.1)
        finally:
            lock.rollback()
            lock.close()
            worker.join(timeout=5)

        self.assertFalse(worker.is_alive(), "lease renewal did not leave the SQLite lock wait")
        self.assertEqual(len(outcome), 1)
        self.assertIsInstance(outcome[0], WorkflowConflict)
        unchanged = self.store.get(claimed.run_id)
        self.assertEqual(unchanged.version, claimed.version)
        self.assertEqual(unchanged.lease_owner, "worker-lock-wait")

    def test_terminal_transition_rechecks_lease_after_waiting_for_write_lock(self):
        queued = self.create(key="terminal-after-lock-wait")
        approved = self.store.approve(
            queued.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=queued.version,
        )
        claimed = self.store.claim_next(worker_id="worker-terminal-lock-wait", lease_seconds=1)
        self.assertEqual(claimed.run_id, approved.run_id)

        lock = sqlite3.connect(self.store.database_path, timeout=5.0)
        lock.execute("BEGIN IMMEDIATE")
        clock_called = threading.Event()
        real_now = __import__("automation.workflow_store", fromlist=["_now"])._now

        def observed_now():
            clock_called.set()
            return real_now()

        outcome = []

        def complete():
            try:
                with patch("automation.workflow_store._now", observed_now):
                    outcome.append(self.store.transition_with_event(
                        claimed.run_id, expected_version=claimed.version,
                        to_state="succeeded", event_kind="task.completed",
                        actor_id="worker-terminal-lock-wait",
                        event_payload={"state_version": claimed.version + 1},
                        result={"ok": True},
                        expected_lease_owner="worker-terminal-lock-wait",
                    ))
            except BaseException as exc:
                outcome.append(exc)

        worker = threading.Thread(target=complete)
        try:
            worker.start()
            # A correct implementation cannot sample the clock before the
            # SQLite write lock is released.
            clock_called.wait(timeout=0.5)
            time.sleep(1.1)
        finally:
            lock.rollback()
            lock.close()
            worker.join(timeout=5)

        self.assertFalse(worker.is_alive(), "terminal transition did not leave SQLite lock wait")
        self.assertEqual(len(outcome), 1)
        self.assertIsInstance(outcome[0], WorkflowConflict)
        unchanged = self.store.get(claimed.run_id)
        self.assertEqual(unchanged.state, "running")
        self.assertEqual(unchanged.version, claimed.version)
        self.assertEqual(unchanged.lease_owner, "worker-terminal-lock-wait")
        self.assertEqual(self.store.list_task_events(claimed.run_id), [])

    def test_terminal_event_transition_requires_live_matching_lease_atomically(self):
        queued = self.create(key="terminal-lease-fence")
        approved = self.store.approve(
            queued.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=queued.version,
        )
        claimed = self.store.claim_next(worker_id="worker-a")
        self.assertEqual(claimed.run_id, approved.run_id)

        with self.assertRaises(WorkflowTransitionError):
            self.store.transition_with_event(
                claimed.run_id, expected_version=claimed.version,
                to_state="succeeded", event_kind="task.completed",
                actor_id="worker-a", event_payload={"state_version": claimed.version + 1},
                result={"ok": True}, expected_lease_owner="worker-b",
            )

        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                ((datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat(), claimed.run_id),
            )

        with self.assertRaises(WorkflowConflict):
            self.store.transition_with_event(
                claimed.run_id, expected_version=claimed.version,
                to_state="succeeded", event_kind="task.completed",
                actor_id="worker-a", event_payload={"state_version": claimed.version + 1},
                result={"ok": True}, expected_lease_owner="worker-a",
            )

        unchanged = self.store.get(claimed.run_id)
        self.assertEqual(unchanged.state, "running")
        self.assertEqual(unchanged.version, claimed.version)
        self.assertEqual(unchanged.lease_owner, "worker-a")
        self.assertEqual(
            self.store.list_task_events(claimed.run_id),
            [],
        )

    def test_event_terminal_transition_requires_worker_lease_owner(self):
        run = self.create(key="event-terminal-owner-required")
        approved = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=run.version,
        )
        claimed = self.store.claim_next(worker_id="worker-a")
        self.assertEqual(claimed.run_id, approved.run_id)

        with self.assertRaises(WorkflowTransitionError):
            self.store.transition_with_event(
                claimed.run_id, expected_version=claimed.version,
                to_state="succeeded", event_kind="task.completed",
                actor_id="worker-a", event_payload={"state_version": claimed.version + 1},
                result={"ok": True},
            )

        unchanged = self.store.get(claimed.run_id)
        self.assertEqual(unchanged.state, "running")
        self.assertEqual(unchanged.version, claimed.version)
        self.assertEqual(unchanged.lease_owner, "worker-a")
        self.assertEqual(self.store.list_task_events(claimed.run_id), [])

    def test_protected_workflow_cannot_be_claimed_without_approval(self):
        run = self.create(key="approval-required")
        self.assertIsNone(self.store.claim_next(worker_id="worker-a"))
        with self.assertRaises(WorkflowTransitionError):
            self.store.transition(run.run_id, expected_version=run.version, to_state="running", lease_owner="worker-a")
        self.assertEqual(self.store.get(run.run_id).state, "queued")

    def test_approval_is_versioned_and_allows_claim(self):
        run = self.create(key="approval-versioned")
        approved = self.store.approve(run.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=run.version)
        self.assertEqual(approved.version, run.version + 1)
        self.assertEqual(approved.approved_by, "reviewer-1")
        claimed = self.store.claim_next(worker_id="worker-a")
        self.assertEqual(claimed.run_id, run.run_id)
        self.assertEqual(claimed.state, "running")

    def test_stale_approval_version_is_rejected(self):
        run = self.create(key="approval-stale")
        with self.assertRaises(WorkflowConflict):
            self.store.approve(run.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=run.version + 1)

    def test_approval_requires_a_nonempty_actor(self):
        run = self.create(key="approval-actor")
        with self.assertRaises(ValueError):
            self.store.approve(run.run_id, actor_id=" ", session_id="session-1", expected_version=run.version)
    def test_idempotency_payload_mismatch_is_rejected(self):
        self.create()
        with self.assertRaises(WorkflowConflict):
            self.store.create(
                idempotency_key="workflow-1",
                workflow_name="other",
                definition=self.definition,
            )

    def test_state_transitions_are_versioned(self):
        queued = self.create()
        queued = self.store.approve(queued.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=queued.version)
        running = self.store.transition(
            queued.run_id, expected_version=queued.version, to_state="running", lease_owner="worker-a"
        )
        self.assertEqual(running.state, "running")
        self.assertEqual(running.version, 2)
        self.assertEqual(running.attempts, 1)
        with self.assertRaises(WorkflowTransitionError):
            self.store.transition(
                running.run_id, expected_version=running.version, to_state="succeeded",
                result={"steps_completed": 1},
            )
        with self.assertRaises(WorkflowTransitionError):
            self.store.transition(
                running.run_id, expected_version=running.version, to_state="succeeded",
                result={"steps_completed": 1}, expected_lease_owner="worker-b",
            )
        succeeded = self.store.transition(
            running.run_id, expected_version=running.version, to_state="succeeded",
            result={"steps_completed": 1}, expected_lease_owner="worker-a",
        )
        self.assertEqual(succeeded.state, "succeeded")
        self.assertEqual(succeeded.result, {"steps_completed": 1})
        self.assertIsNone(succeeded.lease_owner)

    def test_direct_terminal_transition_rejects_expired_lease(self):
        queued = self.create(key="direct-expired-terminal")
        approved = self.store.approve(
            queued.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=queued.version,
        )
        running = self.store.transition(
            approved.run_id, expected_version=approved.version,
            to_state="running", lease_owner="worker-a", lease_seconds=30,
        )
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                ((datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat(), running.run_id),
            )
        with self.assertRaises(WorkflowConflict):
            self.store.transition(
                running.run_id, expected_version=running.version,
                to_state="succeeded", expected_lease_owner="worker-a",
            )
        unchanged = self.store.get(running.run_id)
        self.assertEqual(unchanged.state, "running")
        self.assertEqual(unchanged.version, running.version)
        self.assertEqual(unchanged.lease_owner, "worker-a")

    def test_stale_version_and_illegal_transition_fail(self):
        run = self.create()
        with self.assertRaises(WorkflowConflict):
            self.store.transition(run.run_id, expected_version=4, to_state="running", lease_owner="w")
        with self.assertRaises(WorkflowTransitionError):
            self.store.transition(run.run_id, expected_version=0, to_state="succeeded")

    def test_running_requires_owner_and_bounded_lease(self):
        run = self.create()
        with self.assertRaises(ValueError):
            self.store.transition(run.run_id, expected_version=0, to_state="running")
        with self.assertRaises(ValueError):
            self.store.transition(
                run.run_id, expected_version=0, to_state="running", lease_owner="worker", lease_seconds=0
            )

    def test_expired_lease_is_interrupted_not_replayed(self):
        run = self.create()
        run = self.store.approve(run.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=run.version)
        running = self.store.transition(
            run.run_id, expected_version=run.version, to_state="running",
            lease_owner="worker-a", lease_seconds=1,
        )
        expired = self.store.mark_expired_running_as_interrupted(
            now=datetime.now(timezone.utc) + timedelta(seconds=5)
        )
        self.assertEqual(len(expired), 1)
        self.assertEqual(expired[0].run_id, running.run_id)
        self.assertEqual(expired[0].state, "interrupted")
        self.assertEqual(expired[0].error_code, "lease_expired")
        self.assertIsNone(expired[0].lease_owner)
        self.assertEqual(self.store.get(run.run_id).state, "interrupted")

    def test_lease_expiry_requires_timezone_aware_clock(self):
        with self.assertRaises(ValueError):
            self.store.mark_expired_running_as_interrupted(now=datetime.now())

    def test_definition_validation_happens_before_persistence(self):
        with self.assertRaises(ValueError):
            self.store.create(
                idempotency_key="invalid", workflow_name="bad",
                definition=[{"name": "x", "action": "emit"}, {"name": "x", "action": "emit"}],
            )
        self.assertEqual(self.store.list_runs(), [])

    def test_payload_and_result_limits(self):
        with self.assertRaises(ValueError):
            self.store.create(
                idempotency_key="oversized", workflow_name="x",
                definition=[{"name": "x", "action": "emit", "argument": "a" * 2100}],
            )
        run = self.create()
        run = self.store.approve(run.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=run.version)
        running = self.store.transition(
            run.run_id, expected_version=run.version, to_state="running", lease_owner="w"
        )
        with self.assertRaises(ValueError):
            self.store.transition(
                run.run_id, expected_version=running.version, to_state="succeeded",
                result={"huge": "x" * 20_000}, expected_lease_owner="w",
            )


    def test_excessive_json_nesting_is_rejected_by_bounded_json_serializer(self):
        deeply_nested = value = {}
        for _ in range(2_000):
            child = {}
            value["nested"] = child
            value = child
        with self.assertRaisesRegex(ValueError, "JSON-serializable"):
            _bounded_json(deeply_nested, 100_000, "payload")
        self.assertEqual(self.store.list_runs(), [])

    def test_non_finite_numbers_are_rejected_by_bounded_json_serializer(self):
        for invalid in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=invalid):
                with self.assertRaisesRegex(ValueError, "JSON-serializable"):
                    _bounded_json({"value": invalid}, 1024, "payload")
        self.assertEqual(self.store.list_runs(), [])

    def test_unpaired_unicode_surrogates_are_rejected_by_bounded_json_serializer(self):
        with self.assertRaisesRegex(ValueError, "JSON-serializable"):
            _bounded_json({"value": "\ud800"}, 1024, "payload")
        self.assertEqual(self.store.list_runs(), [])

    def test_non_finite_numbers_are_rejected_in_terminal_results(self):
        run = self.create(key="non-finite-result")
        run = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=run.version,
        )
        running = self.store.transition(
            run.run_id, expected_version=run.version, to_state="running",
            lease_owner="worker",
        )
        for invalid in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=invalid):
                with self.assertRaisesRegex(ValueError, "JSON-serializable"):
                    self.store.transition(
                        run.run_id, expected_version=running.version,
                        to_state="succeeded", result={"score": invalid},
                        expected_lease_owner="worker",
                    )
        self.assertEqual(self.store.get(run.run_id).state, "running")

    def test_list_state_and_limits(self):
        self.create()
        self.assertEqual(len(self.store.list_runs(state="queued")), 1)
        with self.assertRaises(ValueError):
            self.store.list_runs(limit=101)


    def test_learning_cursor_is_owner_hashed_and_compare_and_swap(self):
        self.assertEqual(self.store.get_learning_reconciliation_cursor("owner-a"), 0)
        run = self.create(key="learning-cursor")
        event = self.store.append_task_event(
            run.run_id, kind="task.created", actor_id="worker",
            payload={"name": run.workflow_name}, expected_version=run.version,
        )
        page = self.store.list_task_events_after_event_id(after_event_id=0, limit=10)
        self.assertEqual([item.event_id for item in page], [event.event_id])
        self.assertEqual(
            self.store.advance_learning_reconciliation_cursor(
                "owner-a", expected_event_id=0, next_event_id=event.event_id,
            ),
            event.event_id,
        )
        self.assertEqual(self.store.get_learning_reconciliation_cursor("owner-a"), event.event_id)
        self.assertEqual(self.store.get_learning_reconciliation_cursor("owner-b"), 0)
        with self.assertRaises(WorkflowConflict):
            self.store.advance_learning_reconciliation_cursor(
                "owner-a", expected_event_id=0, next_event_id=event.event_id,
            )
        with self.assertRaisesRegex(ValueError, "cannot_skip_unobserved_events"):
            self.store.advance_learning_reconciliation_cursor(
                "owner-b", expected_event_id=0, next_event_id=event.event_id + 100,
            )
        with self.store._connect() as db:
            stored = db.execute(
                "SELECT owner_digest FROM learning_reconciliation_cursors"
            ).fetchall()
        self.assertEqual(len(stored), 1)
        self.assertNotEqual(stored[0]["owner_digest"], "owner-a")

    def test_learning_event_page_is_bounded_and_ordered(self):
        run = self.create(key="learning-events")
        first = self.store.append_task_event(
            run.run_id, kind="task.created", actor_id="worker",
            payload={"ordinal": 1}, expected_version=run.version,
        )
        second = self.store.append_task_event(
            run.run_id, kind="task.progress", actor_id="worker",
            payload={"ordinal": 2}, expected_version=run.version + 1,
        )
        page = self.store.list_task_events_after_event_id(after_event_id=0, limit=1)
        self.assertEqual([item.event_id for item in page], [first.event_id])
        next_page = self.store.list_task_events_after_event_id(
            after_event_id=first.event_id, limit=1,
        )
        self.assertEqual([item.event_id for item in next_page], [second.event_id])
        with self.assertRaises(ValueError):
            self.store.list_task_events_after_event_id(after_event_id=0, limit=101)

    def test_connections_are_closed(self):
        run = self.create()
        self.store.get(run.run_id)
        import os
        os.remove(Path(self.tmp.name) / "workflows.sqlite3")
        self.assertFalse((Path(self.tmp.name) / "workflows.sqlite3").exists())


if __name__ == "__main__":
    unittest.main()

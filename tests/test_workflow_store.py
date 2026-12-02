import hashlib
import json
from contextlib import closing
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
import threading
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from pathlib import Path

from automation.worker_registry import WorkerRegistry
from automation.workflow_store import (
    WorkflowConflict, WorkflowRunStore, WorkflowTransitionError,
)


class WorkflowRunStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "workflows.sqlite3"))
        self.definition = [
            {"name": "review", "action": "emit", "argument": "check this", "requires_approval": True}
        ]

    def create(self, key="workflow-1"):
        # Normal workflow fixtures represent account-owned tasks. Dedicated
        # legacy tests create owner_id=None explicitly to verify quarantine.
        return self.store.create(
            idempotency_key=key, workflow_name="release-check",
            definition=self.definition, owner_id="test-owner",
        )

    def test_execution_approval_check_fails_closed_after_session_revocation(self):
        strict_store = WorkflowRunStore(
            str(Path(self.tmp.name) / "approval-sessions.sqlite3"),
            require_active_approval_sessions=True,
        )
        with strict_store._connect() as db:
            db.execute("""
                CREATE TABLE auth_sessions (
                    token_hash TEXT PRIMARY KEY,
                    expires_at TEXT NOT NULL,
                    revoked_at TEXT
                )
            """)
        run = strict_store.create(
            idempotency_key="approval-revocation-during-run",
            workflow_name="release-check",
            definition=self.definition,
            owner_id="test-owner",
        )
        session_id = "approval-session-for-running-task"
        session_hash = hashlib.sha256(session_id.encode("utf-8")).hexdigest()
        expires_at = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
        with strict_store._connect() as db:
            db.execute(
                "INSERT INTO auth_sessions(token_hash, expires_at, revoked_at) "
                "VALUES (?, ?, NULL)",
                (session_hash, expires_at),
            )
        approved = strict_store.approve(
            run.run_id, actor_id="reviewer-1", session_id=session_id,
            expected_version=run.version,
        )
        self.assertTrue(strict_store.execution_approval_is_active(run.run_id))
        with strict_store._connect() as db:
            db.execute(
                "UPDATE auth_sessions SET revoked_at=? WHERE token_hash=?",
                (datetime.now(timezone.utc).isoformat(), session_hash),
            )
        self.assertFalse(strict_store.execution_approval_is_active(run.run_id))

    def test_execution_approval_check_rejects_missing_and_stale_approval(self):
        run = self.create(key="approval-check-missing")
        self.assertFalse(self.store.execution_approval_is_active(run.run_id))
        approved = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="approval-check-session",
            expected_version=run.version,
        )
        self.assertTrue(self.store.execution_approval_is_active(approved.run_id))
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET approval_digest=? WHERE run_id=?",
                ("0" * 64, approved.run_id),
            )
        self.assertFalse(self.store.execution_approval_is_active(approved.run_id))

    def test_foreign_keys_reject_orphan_events_and_database_has_no_fk_violations(self):
        with self.store._connect() as db:
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "INSERT INTO task_events "
                    "(task_id, sequence, kind, actor_id, payload_json, created_at) "
                    "VALUES (?, 1, 'task.progress', 'worker', '{}', '2026-01-01T00:00:00Z')",
                    ("missing-task",),
                )
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_task_event_rejects_hostile_actor_payload_and_session_values(self):
        class TextSubclass(str):
            pass

        class DictSubclass(dict):
            pass

        registry = WorkerRegistry(self.store.database_path)
        session = registry.register("event-validation-worker")
        task = self.create(key="event-validation-boundary")
        task = self.store.approve(
            task.run_id, actor_id="reviewer-1", session_id="event-validation-approval",
            expected_version=task.version,
        )
        claimed = self.store.claim_next(
            worker_id=session.worker_id,
            worker_session=(session.worker_id, session.session_token),
        )
        base = {
            "task_id": claimed.run_id, "kind": "task.progress",
            "actor_id": "worker-service", "payload": {"percent": 10},
            "expected_version": claimed.version,
            "expected_lease_owner": claimed.lease_owner,
            "expected_worker_session": (session.worker_id, session.session_token),
        }
        for changes in (
            {"actor_id": TextSubclass("worker-service")},
            {"actor_id": "bad-" + chr(0xD800)},
            {"payload": DictSubclass({"percent": 10})},
            {"expected_lease_owner": TextSubclass(claimed.lease_owner)},
            {"expected_worker_session": (session.worker_id, "bad-" + chr(0xD800))},
        ):
            with self.subTest(changes=tuple(changes)):
                with self.assertRaises((ValueError, WorkflowConflict)):
                    self.store.append_task_event(**(base | changes))
        self.assertEqual(self.store.list_task_events(claimed.run_id), [])

    def test_retry_must_preserve_dependency_graph(self):
        dependency = self.create(key="retry-lineage-prerequisite")
        dependency = self.store.approve(
            dependency.run_id, actor_id="reviewer-1", session_id="dependency-session",
            expected_version=dependency.version,
        )
        dependency_claim = self.store.claim_next(worker_id="worker-dependency")
        self.assertEqual(dependency_claim.run_id, dependency.run_id)
        self.store.transition(
            dependency.run_id, expected_version=dependency_claim.version,
            to_state="succeeded", result={"ok": True},
        )

        source = self.store.create(
            idempotency_key="retry-lineage-source",
            workflow_name="release-check", definition=self.definition,
            owner_id="test-owner", dependencies=(dependency.run_id,),
        )
        source = self.store.approve(
            source.run_id, actor_id="reviewer-1", session_id="source-session",
            expected_version=source.version,
        )
        source_claim = self.store.claim_next(worker_id="worker-source")
        self.assertEqual(source_claim.run_id, source.run_id)
        failed = self.store.transition(
            source.run_id, expected_version=source_claim.version,
            to_state="failed", error_code="test_failure",
        )

        with self.assertRaises(WorkflowConflict):
            self.store.create(
                idempotency_key="retry-lineage-dropped-dependency",
                workflow_name="release-check", definition=self.definition,
                owner_id="test-owner", retry_of_task_id=source.run_id,
            )
        retried = self.store.create(
            idempotency_key="retry-lineage-preserved-dependency",
            workflow_name="release-check", definition=self.definition,
            owner_id="test-owner", dependencies=(dependency.run_id,),
            retry_of_task_id=source.run_id,
        )
        self.assertEqual(self.store.get_dependencies(retried.run_id), (dependency.run_id,))
        self.assertEqual(retried.state, "queued")
        self.assertEqual(failed.state, "failed")

    def test_create_and_idempotent_retry(self):
        first = self.create()
        second = self.create()
        self.assertEqual(first.run_id, second.run_id)
        self.assertEqual(first.state, "queued")
        self.assertEqual(first.version, 0)
        self.assertEqual(first.definition, self.definition)

    def test_concurrent_store_initialization_serializes_legacy_migrations(self):
        database = str(Path(self.tmp.name) / "legacy-workflows.sqlite3")
        with closing(sqlite3.connect(database)) as db, db:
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
                    lease_expires_at TEXT
                )
            """)
            db.execute("""
                CREATE TABLE agent_execution_specs (
                    spec_id TEXT PRIMARY KEY,
                    version INTEGER NOT NULL,
                    spec_json TEXT NOT NULL,
                    spec_digest TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
            """)

        barrier = threading.Barrier(8)
        errors = []

        def initialize():
            try:
                barrier.wait(timeout=3)
                WorkflowRunStore(database)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=initialize) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        with closing(sqlite3.connect(database)) as db, db:
            workflow_columns = {
                row[1] for row in db.execute("PRAGMA table_info(workflow_runs)")
            }
            spec_columns = {
                row[1] for row in db.execute("PRAGMA table_info(agent_execution_specs)")
            }
        self.assertTrue({
            "approved_by", "approved_at", "approval_digest", "approved_session_hash",
            "agent_execution_spec_id", "agent_execution_spec_digest", "owner_id",
            "lease_session_hash",
        }.issubset(workflow_columns))
        self.assertIn("owner_id", spec_columns)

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

    def test_replacement_worker_session_cannot_renew_or_complete_old_lease(self):
        registry = WorkerRegistry(self.store.database_path)
        original_session = registry.register("session-bound-worker")
        task = self.create(key="session-bound-task")
        task = self.store.approve(
            task.run_id, actor_id="reviewer-1", session_id="session-bound-approval",
            expected_version=task.version,
        )
        claimed = self.store.claim_next(
            worker_id=original_session.worker_id,
            worker_session=(original_session.worker_id, original_session.session_token),
        )
        self.assertEqual(claimed.run_id, task.run_id)

        replacement_session = registry.register("session-bound-worker")
        with self.assertRaises(WorkflowConflict):
            self.store.renew_lease(
                claimed.run_id, worker_id=claimed.lease_owner,
                expected_version=claimed.version,
                expected_worker_session=(
                    replacement_session.worker_id, replacement_session.session_token,
                ),
            )
        with self.assertRaises(WorkflowConflict):
            self.store.renew_lease(
                claimed.run_id, worker_id=claimed.lease_owner,
                expected_version=claimed.version,
            )
        with self.assertRaises(WorkflowConflict):
            self.store.transition_with_event(
                claimed.run_id, expected_version=claimed.version,
                to_state="succeeded", result={"ok": True},
                event_kind="task.completed", actor_id="worker-service",
                event_payload={"state_version": claimed.version + 2},
                expected_lease_owner=claimed.lease_owner,
                expected_worker_session=(
                    replacement_session.worker_id, replacement_session.session_token,
                ),
            )
        with self.assertRaises(WorkflowConflict):
            self.store.transition_with_event(
                claimed.run_id, expected_version=claimed.version,
                to_state="succeeded", result={"ok": True},
                event_kind="task.completed", actor_id="worker-service",
                event_payload={"state_version": claimed.version + 2},
                expected_lease_owner=claimed.lease_owner,
                expected_worker_session=(
                    original_session.worker_id, original_session.session_token,
                ),
            )
        with self.assertRaises(WorkflowConflict):
            self.store.append_task_event(
                claimed.run_id, kind="task.progress", actor_id="worker-service",
                payload={"message": "stale worker", "percent": 1},
                expected_version=claimed.version,
                expected_lease_owner=claimed.lease_owner,
                expected_worker_session=(
                    replacement_session.worker_id, replacement_session.session_token,
                ),
            )
        with self.assertRaises(WorkflowTransitionError):
            self.store.transition(
                claimed.run_id, expected_version=claimed.version,
                to_state="succeeded", result={"bypass": True},
            )
        self.assertEqual(self.store.get(task.run_id).state, "running")

    def test_current_worker_lease_check_rejects_replaced_process_session(self):
        registry = WorkerRegistry(self.store.database_path)
        original = registry.register("orphan-recovery-worker")
        task = self.create(key="orphan-recovery-session-fence")
        task = self.store.approve(
            task.run_id, actor_id="reviewer-1", session_id="orphan-recovery-approval",
            expected_version=task.version,
        )
        claimed = self.store.claim_next(
            worker_id=original.worker_id,
            worker_session=(original.worker_id, original.session_token),
        )
        self.assertTrue(self.store.has_current_worker_lease(
            claimed.run_id, original.worker_id,
            hashlib.sha256(b"test-owner").hexdigest(),
        ))
        self.assertFalse(self.store.has_current_worker_lease(
            claimed.run_id, original.worker_id, hashlib.sha256(b"another-owner").hexdigest(),
        ))
        registry.register(original.worker_id)
        self.assertFalse(self.store.has_current_worker_lease(
            claimed.run_id, original.worker_id,
            hashlib.sha256(b"test-owner").hexdigest(),
        ))

    def test_child_claim_is_fenced_by_exact_parent_session(self):
        registry = WorkerRegistry(self.store.database_path)
        parent = registry.register("parent-worker")
        child = registry.register(
            "child-worker",
            metadata={
                "role": "specialist_pool_child",
                "parent_worker_id": parent.worker_id,
                "parent_session_hash": hashlib.sha256(
                    parent.session_token.encode("utf-8")
                ).hexdigest(),
            },
        )
        first = self.create(key="child-claim-current-parent")
        first = self.store.approve(
            first.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=first.version,
        )
        with self.assertRaises(WorkflowTransitionError):
            self.store.claim_next(worker_id=child.worker_id)
        claimed = self.store.claim_next(
            worker_id=child.worker_id,
            worker_session=(child.worker_id, child.session_token),
        )
        self.assertEqual(claimed.run_id, first.run_id)
        self.assertEqual(claimed.state, "running")

        second = self.create(key="child-claim-replaced-parent")
        second = self.store.approve(
            second.run_id, actor_id="reviewer-1", session_id="session-2",
            expected_version=second.version,
        )
        registry.register("parent-worker")
        with self.assertRaises(WorkflowConflict):
            self.store.transition_with_event(
                first.run_id, expected_version=claimed.version,
                to_state="succeeded", result={"ok": True},
                event_kind="task.completed", actor_id="worker-service",
                event_payload={"state_version": claimed.version + 2},
                expected_lease_owner=child.worker_id,
                expected_worker_session=(child.worker_id, child.session_token),
            )
        with self.assertRaises(WorkflowTransitionError):
            self.store.claim_next(
                worker_id=child.worker_id,
                worker_session=(child.worker_id, child.session_token),
            )
        self.assertEqual(self.store.get(second.run_id).state, "queued")

    def test_stale_registered_worker_cannot_claim_new_task(self):
        registry = WorkerRegistry(self.store.database_path)
        session = registry.register("stale-parent-worker")
        task = self.create(key="stale-parent-claim")
        task = self.store.approve(
            task.run_id, actor_id="reviewer-1", session_id="stale-parent-approval",
            expected_version=task.version,
        )
        with closing(sqlite3.connect(self.store.database_path)) as db:
            db.execute(
                "UPDATE automation_workers SET last_seen_at='2000-01-01T00:00:00+00:00' "
                "WHERE worker_id=?",
                (session.worker_id,),
            )
            db.commit()
        with self.assertRaises(WorkflowTransitionError):
            self.store.claim_next(
                worker_id=session.worker_id,
                worker_session=(session.worker_id, session.session_token),
            )
        self.assertEqual(self.store.get(task.run_id).state, "queued")

    def test_stale_registered_worker_cannot_renew_or_complete_lease(self):
        registry = WorkerRegistry(self.store.database_path)
        session = registry.register("stale-lease-worker")
        task = self.create(key="stale-parent-lease")
        task = self.store.approve(
            task.run_id, actor_id="reviewer-1", session_id="stale-parent-lease-approval",
            expected_version=task.version,
        )
        claimed = self.store.claim_next(
            worker_id=session.worker_id,
            worker_session=(session.worker_id, session.session_token),
        )
        with closing(sqlite3.connect(self.store.database_path)) as db:
            db.execute(
                "UPDATE automation_workers SET last_seen_at='2000-01-01T00:00:00+00:00' "
                "WHERE worker_id=?",
                (session.worker_id,),
            )
            db.commit()
        expected_session = (session.worker_id, session.session_token)
        with self.assertRaises(WorkflowConflict):
            self.store.renew_lease(
                claimed.run_id, worker_id=session.worker_id,
                expected_version=claimed.version,
                expected_worker_session=expected_session,
            )
        with self.assertRaises(WorkflowConflict):
            self.store.transition_with_event(
                claimed.run_id, expected_version=claimed.version,
                to_state="succeeded", result={"ok": True},
                event_kind="task.completed", actor_id="worker-service",
                event_payload={"state_version": claimed.version + 2},
                expected_lease_owner=session.worker_id,
                expected_worker_session=expected_session,
            )
        self.assertEqual(self.store.get(task.run_id).state, "running")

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


    def test_worker_session_is_fenced_inside_atomic_claim(self):
        database = self.store.database_path
        registry = WorkerRegistry(database)
        run = self.create(key="worker-session-fenced")
        run = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=run.version,
        )
        old = registry.register("worker-a")
        current = registry.register("worker-a")
        with self.assertRaises(WorkflowTransitionError):
            self.store.claim_next(
                worker_id="worker-a",
                worker_session=("worker-a", old.session_token),
            )
        self.assertEqual(self.store.get(run.run_id).state, "queued")
        claimed = self.store.claim_next(
            worker_id="worker-a",
            worker_session=("worker-a", current.session_token),
        )
        self.assertEqual(claimed.run_id, run.run_id)
        self.assertEqual(claimed.state, "running")

    def test_worker_session_identity_must_match_claim_identity(self):
        registry = WorkerRegistry(self.store.database_path)
        session = registry.register("worker-a")
        with self.assertRaises(WorkflowTransitionError):
            self.store.claim_next(
                worker_id="worker-b",
                worker_session=("worker-a", session.session_token),
            )

    def test_transition_with_event_rejects_hostile_actor_and_run_identity(self):
        run = self.create(key="strict-transition-event-identities")
        class TextSubclass(str):
            pass

        for run_id, actor_id in (
            (TextSubclass(run.run_id), "worker"),
            (run.run_id, TextSubclass("worker")),
            (run.run_id, "bad-" + chr(0xD800)),
        ):
            with self.subTest(run_id=type(run_id).__name__, actor_id=repr(actor_id)):
                with self.assertRaises(ValueError):
                    self.store.transition_with_event(
                        run_id, expected_version=run.version, to_state="blocked",
                        event_kind="task.blocked", actor_id=actor_id,
                        event_payload={"reason": "test"},
                    )
        self.assertEqual(self.store.get(run.run_id).state, "queued")

    def test_transition_rejects_hostile_run_and_lease_identity(self):
        run = self.create(key="strict-transition-identities")
        class TextSubclass(str):
            pass

        for run_id, lease_owner in (
            (TextSubclass(run.run_id), "worker"),
            (run.run_id, TextSubclass("worker")),
            (run.run_id, "bad-" + chr(0xD800)),
        ):
            with self.subTest(run_id=type(run_id).__name__, lease_owner=repr(lease_owner)):
                with self.assertRaises(ValueError):
                    self.store.transition(
                        run_id, expected_version=run.version, to_state="running",
                        lease_owner=lease_owner,
                    )
        self.assertEqual(self.store.get(run.run_id).state, "queued")

    def test_approve_with_event_rejects_hostile_identity_types_and_unicode(self):
        run = self.create(key="strict-approval-identities")
        class TextSubclass(str):
            pass

        invalid_values = (
            TextSubclass("reviewer"),
            "bad-" + chr(0xD800),
        )
        for actor in invalid_values:
            with self.subTest(actor=repr(actor)):
                with self.assertRaises(ValueError):
                    self.store.approve_with_event(
                        run.run_id, actor_id=actor, session_id="approval-session",
                        expected_version=run.version,
                    )
        for session in invalid_values:
            with self.subTest(session=repr(session)):
                with self.assertRaises(ValueError):
                    self.store.approve_with_event(
                        run.run_id, actor_id="reviewer", session_id=session,
                        expected_version=run.version,
                    )
        self.assertEqual(self.store.get(run.run_id).state, "queued")

    def test_has_current_worker_lease_rejects_hostile_identity_types_and_unicode(self):
        run = self.create(key="strict-current-lease-identities")
        run = self.store.approve(
            run.run_id, actor_id="reviewer", session_id="lease-approval",
            expected_version=run.version,
        )
        running = self.store.transition(
            run.run_id, expected_version=run.version, to_state="running",
            lease_owner="lease-worker", lease_seconds=60,
        )
        owner_hash = hashlib.sha256(run.owner_id.encode("utf-8")).hexdigest()
        class TextSubclass(str):
            pass

        for run_id, worker_id, digest in (
            (TextSubclass(run.run_id), "lease-worker", owner_hash),
            (run.run_id, TextSubclass("lease-worker"), owner_hash),
            (run.run_id, "bad-" + chr(0xD800), owner_hash),
            (run.run_id, "lease-worker", TextSubclass(owner_hash)),
        ):
            with self.subTest(run_id=type(run_id).__name__, worker_id=type(worker_id).__name__):
                with self.assertRaises(ValueError):
                    self.store.has_current_worker_lease(run_id, worker_id, digest)
        self.assertTrue(self.store.has_current_worker_lease(
            running.run_id, "lease-worker", owner_hash,
        ))

    def test_claim_rejects_session_and_worker_string_subclasses_and_bad_unicode(self):
        class TextSubclass(str):
            pass

        class TupleSubclass(tuple):
            pass

        registry = WorkerRegistry(self.store.database_path)
        session = registry.register("strict-claim-worker")
        for worker_id, worker_session in (
            (TextSubclass(session.worker_id), (session.worker_id, session.session_token)),
            (session.worker_id, TupleSubclass((session.worker_id, session.session_token))),
            (session.worker_id, (session.worker_id, TextSubclass(session.session_token))),
            (session.worker_id, (session.worker_id, "bad-" + chr(0xD800))),
        ):
            with self.subTest(worker_id=type(worker_id).__name__, session=type(worker_session).__name__):
                with self.assertRaises(ValueError):
                    self.store.claim_next(worker_id=worker_id, worker_session=worker_session)

    def test_claim_rejects_malformed_or_nul_worker_sessions(self):
        with self.assertRaises(ValueError):
            self.store.claim_next(worker_id="worker-a", worker_session=["worker-a", "token"])
        with self.assertRaises(ValueError):
            self.store.claim_next(worker_id="worker-a", worker_session=("worker-a", "bad\x00token"))

    def test_registered_worker_lease_renewal_requires_current_session(self):
        registry = WorkerRegistry(self.store.database_path)
        session = registry.register("renew-worker")
        queued = self.create(key="registered-worker-renewal")
        queued = self.store.approve(
            queued.run_id, actor_id="reviewer-1", session_id="renew-session",
            expected_version=queued.version,
        )
        claimed = self.store.claim_next(
            worker_id=session.worker_id,
            worker_session=(session.worker_id, session.session_token),
        )
        self.assertEqual(claimed.run_id, queued.run_id)
        with self.assertRaises(WorkflowConflict):
            self.store.renew_lease(
                claimed.run_id, worker_id=session.worker_id,
                expected_version=claimed.version,
            )
        renewed = self.store.renew_lease(
            claimed.run_id, worker_id=session.worker_id,
            expected_version=claimed.version,
            expected_worker_session=(session.worker_id, session.session_token),
        )
        self.assertEqual(renewed.version, claimed.version + 1)
        self.assertEqual(renewed.lease_owner, session.worker_id)

    def test_lease_renewal_rejects_hostile_session_types_and_unicode(self):
        class TextSubclass(str):
            pass

        class TupleSubclass(tuple):
            pass

        registry = WorkerRegistry(self.store.database_path)
        session = registry.register("strict-renew-worker")
        queued = self.create(key="strict-renewal-boundary")
        queued = self.store.approve(
            queued.run_id, actor_id="reviewer-1", session_id="strict-renewal-approval",
            expected_version=queued.version,
        )
        claimed = self.store.claim_next(
            worker_id=session.worker_id,
            worker_session=(session.worker_id, session.session_token),
        )
        invalid_sessions = (
            TupleSubclass((session.worker_id, session.session_token)),
            (TextSubclass(session.worker_id), session.session_token),
            (session.worker_id, TextSubclass(session.session_token)),
            (session.worker_id, "bad-" + chr(0xD800)),
        )
        for invalid in invalid_sessions:
            with self.subTest(session_type=type(invalid).__name__):
                with self.assertRaises(ValueError):
                    self.store.renew_lease(
                        claimed.run_id, worker_id=session.worker_id,
                        expected_version=claimed.version, expected_worker_session=invalid,
                    )
        with self.assertRaises(ValueError):
            self.store.renew_lease(
                TextSubclass(claimed.run_id), worker_id=session.worker_id,
                expected_version=claimed.version,
                expected_worker_session=(session.worker_id, session.session_token),
            )
        renewed = self.store.renew_lease(
            claimed.run_id, worker_id=session.worker_id,
            expected_version=claimed.version,
            expected_worker_session=(session.worker_id, session.session_token),
        )
        self.assertEqual(renewed.version, claimed.version + 1)

    def test_lease_renewal_rejects_nul_identifiers(self):
        with self.assertRaises(ValueError):
            self.store.renew_lease("bad\x00run", worker_id="worker-a", expected_version=0)
        with self.assertRaises(ValueError):
            self.store.renew_lease("run-1", worker_id="bad\x00worker", expected_version=0)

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

    def test_expired_lease_cannot_be_renewed(self):
        queued = self.create(key="expired-renew")
        queued = self.store.approve(queued.run_id, actor_id="reviewer-1", session_id="session-1", expected_version=queued.version)
        claimed = self.store.claim_next(worker_id="worker-a", lease_seconds=1)
        self.assertEqual(claimed.run_id, queued.run_id)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                ((datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat(), claimed.run_id),
            )
        with self.assertRaises(WorkflowConflict):
            self.store.renew_lease(
                claimed.run_id, worker_id="worker-a", expected_version=claimed.version
            )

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
        succeeded = self.store.transition(
            running.run_id, expected_version=running.version, to_state="succeeded",
            result={"steps_completed": 1},
        )
        self.assertEqual(succeeded.state, "succeeded")
        self.assertEqual(succeeded.result, {"steps_completed": 1})
        self.assertIsNone(succeeded.lease_owner)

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

    def test_expired_lease_recovery_wins_race_against_renewal(self):
        run = self.create(key="recovery-renewal-race")
        run = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="race-approval",
            expected_version=run.version,
        )
        claimed = self.store.claim_next(worker_id="race-worker", lease_seconds=60)
        self.assertEqual(claimed.run_id, run.run_id)
        expired_at = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat()
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                (expired_at, run.run_id),
            )

        barrier = threading.Barrier(2)

        self.assertTrue(claimed.lease_owner)
        def renew():
            barrier.wait(timeout=5)
            return self.store.renew_lease(
                run.run_id, worker_id=claimed.lease_owner,
                expected_version=claimed.version, lease_seconds=60,
            )

        def recover():
            barrier.wait(timeout=5)
            return self.store.recover_expired_with_events(
                actor_id="recovery-service", limit=10,
            )

        with ThreadPoolExecutor(max_workers=2) as pool:
            renewal = pool.submit(renew)
            recovery = pool.submit(recover)
            with self.assertRaises((WorkflowConflict, WorkflowTransitionError)):
                renewal.result(timeout=10)
            recovered = recovery.result(timeout=10)

        self.assertEqual([item.run_id for item in recovered], [run.run_id])
        current = self.store.get(run.run_id)
        self.assertEqual(current.state, "interrupted")
        self.assertIsNone(current.lease_owner)
        self.assertIsNone(current.lease_expires_at)
        events = self.store.list_task_events(run.run_id)
        self.assertEqual(
            sum(event.kind == "task.interrupted" for event in events), 1,
        )

    def test_parent_shutdown_fences_child_claim_renewal_and_completion(self):
        registry = WorkerRegistry(self.store.database_path)
        parent = registry.register("shutdown-parent-worker")
        child = registry.register(
            "shutdown-child-worker",
            metadata={
                "role": "specialist_pool_child",
                "parent_worker_id": parent.worker_id,
                "parent_session_hash": hashlib.sha256(
                    parent.session_token.encode("utf-8")
                ).hexdigest(),
            },
        )
        run = self.create(key="parent-shutdown-child-lease")
        run = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="parent-shutdown-approval",
            expected_version=run.version,
        )
        claimed = self.store.claim_next(
            worker_id=child.worker_id,
            worker_session=(child.worker_id, child.session_token),
        )
        self.assertEqual(claimed.run_id, run.run_id)

        registry.set_status(
            parent.worker_id, session_token=parent.session_token, status="stopping",
        )
        with self.assertRaises(WorkflowTransitionError):
            self.store.claim_next(
                worker_id=child.worker_id,
                worker_session=(child.worker_id, child.session_token),
            )
        with self.assertRaises(WorkflowConflict):
            self.store.renew_lease(
                run.run_id, worker_id=child.worker_id,
                expected_version=claimed.version, lease_seconds=60,
                expected_worker_session=(child.worker_id, child.session_token),
            )
        with self.assertRaises(WorkflowConflict):
            self.store.transition_with_event(
                run.run_id, expected_version=claimed.version, to_state="succeeded",
                event_kind="task.completed", actor_id="shutdown-child-worker",
                event_payload={"state": "succeeded"}, result={"ok": True},
                expected_lease_owner=child.worker_id,
                expected_worker_session=(child.worker_id, child.session_token),
            )
        self.assertEqual(self.store.get(run.run_id).state, "running")

        registry.set_status(
            parent.worker_id, session_token=parent.session_token, status="stopped",
        )
        self.assertEqual(self.store.get(run.run_id).state, "running")

    def test_stale_parent_session_fences_child_lease_renewal_and_completion(self):
        registry = WorkerRegistry(self.store.database_path)
        parent = registry.register("parent-worker")
        child = registry.register(
            "child-worker",
            metadata={
                "role": "specialist_pool_child",
                "parent_worker_id": parent.worker_id,
                "parent_session_hash": hashlib.sha256(
                    parent.session_token.encode("utf-8")
                ).hexdigest(),
            },
        )
        run = self.create(key="stale-parent-child-lease")
        run = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="stale-parent-approval",
            expected_version=run.version,
        )
        claimed = self.store.claim_next(
            worker_id=child.worker_id,
            worker_session=(child.worker_id, child.session_token),
        )
        self.assertEqual(claimed.run_id, run.run_id)
        with self.store._connect() as db:
            db.execute(
                "UPDATE automation_workers SET last_seen_at='2000-01-01T00:00:00+00:00' "
                "WHERE worker_id=?",
                (parent.worker_id,),
            )

        with self.assertRaises(WorkflowConflict):
            self.store.renew_lease(
                run.run_id, worker_id=child.worker_id,
                expected_version=claimed.version, lease_seconds=60,
                expected_worker_session=(child.worker_id, child.session_token),
            )
        with self.assertRaises(WorkflowConflict):
            self.store.transition_with_event(
                run.run_id, expected_version=claimed.version, to_state="succeeded",
                event_kind="task.completed", actor_id="child-worker",
                event_payload={"state": "succeeded"}, result={"ok": True},
                expected_lease_owner=child.worker_id,
                expected_worker_session=(child.worker_id, child.session_token),
            )
        self.assertFalse(
            self.store.has_current_worker_lease(
                run.run_id, child.worker_id,
                hashlib.sha256(run.owner_id.encode("utf-8")).hexdigest(),
            )
        )
        self.assertEqual(self.store.get(run.run_id).state, "running")

    def test_event_recovery_fences_exact_expired_lease_snapshot(self):
        run = self.create()
        run = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=run.version,
        )
        self.store.transition(
            run.run_id, expected_version=run.version, to_state="running",
            lease_owner="worker-a", lease_seconds=60,
        )
        expired_at = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                (expired_at, run.run_id),
            )

        recovered = self.store.recover_expired_with_events(actor_id="recovery-service")
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0].run_id, run.run_id)
        self.assertEqual(recovered[0].state, "interrupted")
        self.assertIsNone(recovered[0].lease_owner)
        self.assertIsNone(recovered[0].lease_expires_at)
        events = self.store.list_task_events(run.run_id)
        interrupted = [event for event in events if event.kind == "task.interrupted"]
        self.assertEqual(len(interrupted), 1)
        self.assertFalse(interrupted[0].payload["automatic_replay"])
        self.assertEqual(interrupted[0].payload["state_version"], recovered[0].version)

    def test_event_recovery_treats_exact_expiry_timestamp_as_expired(self):
        run = self.create(key="recovery-exact-expiry")
        approved = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=run.version,
        )
        running = self.store.transition(
            run.run_id, expected_version=approved.version, to_state="running",
            lease_owner="worker-exact", lease_seconds=60,
        )
        cutoff = datetime.now(timezone.utc)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                (cutoff.isoformat(), run.run_id),
            )

        recovered = self.store.recover_expired_with_events(
            actor_id="recovery-service", now=cutoff,
        )

        self.assertEqual([item.run_id for item in recovered], [run.run_id])
        self.assertEqual(self.store.get(run.run_id).state, "interrupted")

    def test_recovery_does_not_interrupt_a_lease_renewed_before_its_snapshot(self):
        run = self.create(key="recovery-after-renewal")
        approved = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=run.version,
        )
        claimed = self.store.claim_next(worker_id="renew-before-recovery", lease_seconds=60)
        self.assertEqual(claimed.run_id, approved.run_id)
        # The recovery snapshot cutoff is later than the original expiry,
        # while the lease is still valid at the real renewal time. Renewal
        # must extend it beyond that captured cutoff before recovery queries.
        recovery_cutoff = datetime.now(timezone.utc) + timedelta(minutes=2)
        expiry_before_renewal = (recovery_cutoff - timedelta(seconds=1)).isoformat()
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                (expiry_before_renewal, run.run_id),
            )

        renewed = self.store.renew_lease(
            run.run_id, worker_id="renew-before-recovery",
            expected_version=claimed.version, lease_seconds=600,
        )
        recovered = self.store.recover_expired_with_events(
            actor_id="recovery-service", now=recovery_cutoff,
        )

        self.assertEqual(renewed.state, "running")
        self.assertEqual(recovered, [])
        current = self.store.get(run.run_id)
        self.assertEqual(current.state, "running")
        self.assertEqual(current.lease_owner, "renew-before-recovery")
        self.assertGreater(
            datetime.fromisoformat(current.lease_expires_at), datetime.now(timezone.utc),
        )

    def test_recovery_rolls_back_state_when_audit_event_insert_fails(self):
        run = self.create(key="recovery-audit-rollback")
        approved = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=run.version,
        )
        running = self.store.transition(
            run.run_id, expected_version=approved.version, to_state="running",
            lease_owner="worker-a", lease_seconds=60,
        )
        expired_at = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                (expired_at, run.run_id),
            )

        with patch.object(
            self.store, "_append_task_event_in_transaction",
            side_effect=RuntimeError("simulated audit storage failure"),
        ):
            with self.assertRaisesRegex(RuntimeError, "simulated audit storage failure"):
                self.store.recover_expired_with_events(actor_id="recovery-service")

        persisted = self.store.get(run.run_id)
        self.assertEqual(persisted.state, "running")
        self.assertEqual(persisted.lease_owner, "worker-a")
        self.assertEqual(persisted.version, running.version)
        self.assertFalse(any(
            event.kind == "task.interrupted"
            for event in self.store.list_task_events(run.run_id)
        ))

    def test_recovery_rolls_back_when_process_is_interrupted_during_audit_append(self):
        run = self.create(key="recovery-interrupted-audit-rollback")
        approved = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=run.version,
        )
        running = self.store.transition(
            run.run_id, expected_version=approved.version, to_state="running",
            lease_owner="worker-interrupted", lease_seconds=60,
        )
        expired_at = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                (expired_at, run.run_id),
            )

        with patch.object(
            self.store, "_append_task_event_in_transaction",
            side_effect=KeyboardInterrupt(),
        ):
            with self.assertRaises(KeyboardInterrupt):
                self.store.recover_expired_with_events(actor_id="recovery-service")

        persisted = self.store.get(run.run_id)
        self.assertEqual(persisted.state, "running")
        self.assertEqual(persisted.lease_owner, "worker-interrupted")
        self.assertEqual(persisted.version, running.version)
        self.assertFalse(any(
            event.kind == "task.interrupted"
            for event in self.store.list_task_events(run.run_id)
        ))

    def test_recovery_and_lease_renewal_race_is_serialized_across_store_instances(self):
        run = self.create(key="recovery-renewal-race")
        approved = self.store.approve(
            run.run_id, actor_id="reviewer-1", session_id="session-1",
            expected_version=run.version,
        )
        claimed = self.store.claim_next(worker_id="race-worker", lease_seconds=60)
        self.assertEqual(claimed.run_id, approved.run_id)
        expired_at = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                (expired_at, run.run_id),
            )

        recovery_store = WorkflowRunStore(self.store.database_path)
        renewal_store = WorkflowRunStore(self.store.database_path)
        barrier = threading.Barrier(2)

        def recover():
            barrier.wait(timeout=5)
            return recovery_store.recover_expired_with_events(actor_id="recovery-service")

        def renew():
            barrier.wait(timeout=5)
            try:
                renewal_store.renew_lease(
                    run.run_id, worker_id="race-worker",
                    expected_version=claimed.version, lease_seconds=60,
                )
                return "renewed"
            except (WorkflowConflict, WorkflowTransitionError):
                return "renewal_rejected"

        with ThreadPoolExecutor(max_workers=2) as pool:
            recovery_future = pool.submit(recover)
            renewal_future = pool.submit(renew)
            recovered = recovery_future.result(timeout=10)
            renewal_outcome = renewal_future.result(timeout=10)

        final = self.store.get(run.run_id)
        self.assertEqual(final.state, "interrupted")
        self.assertIsNone(final.lease_owner)
        self.assertEqual(len(recovered), 1)
        self.assertEqual(renewal_outcome, "renewal_rejected")
        interrupted = [
            event for event in self.store.list_task_events(run.run_id)
            if event.kind == "task.interrupted"
        ]
        self.assertEqual(len(interrupted), 1)

    def test_lease_expiry_requires_timezone_aware_clock(self):
        with self.assertRaises(ValueError):
            self.store.mark_expired_running_as_interrupted(now=datetime.now())

    def test_dependencies_never_cross_account_or_legacy_owner_boundary(self):
        alice = self.store.create(
            idempotency_key="alice-prerequisite", workflow_name="release-check",
            definition=self.definition, owner_id="alice",
        )
        bob = self.store.create(
            idempotency_key="bob-dependent", workflow_name="release-check",
            definition=self.definition, owner_id="bob",
        )
        with self.assertRaises(WorkflowConflict):
            self.store.create(
                idempotency_key="bob-cross-account-edge", workflow_name="release-check",
                definition=self.definition, owner_id="bob",
                dependencies=(alice.run_id,),
            )
        with self.assertRaises(WorkflowConflict):
            self.store.create(
                idempotency_key="legacy-cross-account-edge", workflow_name="release-check",
                definition=self.definition, dependencies=(alice.run_id,),
            )
        # Same-owner edges remain valid.
        same_owner = self.store.create(
            idempotency_key="alice-dependent", workflow_name="release-check",
            definition=self.definition, owner_id="alice",
            dependencies=(alice.run_id,),
        )
        self.assertEqual(self.store.get_dependencies(same_owner.run_id), (alice.run_id,))
        self.assertEqual(self.store.get(bob.run_id).owner_id, "bob")

    def test_definition_validation_happens_before_persistence(self):
        with self.assertRaises(ValueError):
            self.store.create(
                idempotency_key="invalid", workflow_name="bad",
                definition=[{"name": "x", "action": "emit"}, {"name": "x", "action": "emit"}],
            )
        self.assertEqual(self.store.list_runs(), [])

    def test_definition_rejects_malformed_unicode_before_persistence(self):
        with self.assertRaisesRegex(ValueError, "valid UTF-8"):
            self.store.create(
                idempotency_key="malformed-unicode",
                workflow_name="release-check",
                definition=[{"name": "review", "action": "emit", "argument": "bad-" + chr(0xD800)}],
            )
        self.assertEqual(self.store.list_runs(), [])

    def test_execution_spec_owner_validation_rejects_nul_surrogates_and_subclasses(self):
        from automation.agent_execution_spec import AgentExecutionSpec

        spec = AgentExecutionSpec(
            spec_id="owner-validation-spec", role="worker", instructions="Execute reviewed work.",
        )
        invalid_owners = (
            "tenant" + chr(0) + "suffix", "bad-" + chr(0xD800),
            type("TextSubclass", (str,), {})("tenant-a"),
        )
        for owner in invalid_owners:
            with self.subTest(owner=repr(owner)):
                with self.assertRaises(ValueError):
                    self.store.register_agent_execution_spec(spec, owner_id=owner)
                with self.assertRaises(ValueError):
                    self.store.register_agent_execution_specs((spec,), owner_id=owner)
        self.assertIsNone(self.store.get_agent_execution_spec("owner-validation-spec", owner_id=None))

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
                result={"huge": "x" * 20_000},
            )

    def test_list_state_and_limits(self):
        self.create()
        self.assertEqual(len(self.store.list_runs(state="queued")), 1)
        with self.assertRaises(ValueError):
            self.store.list_runs(limit=101)

    def test_connections_are_closed(self):
        run = self.create()
        self.store.get(run.run_id)
        import os
        os.remove(Path(self.tmp.name) / "workflows.sqlite3")
        self.assertFalse((Path(self.tmp.name) / "workflows.sqlite3").exists())


    def test_read_and_pagination_boundaries_reject_hostile_text_before_query(self):
        run = self.create(key="strict-read-boundaries")
        bad_text = ("bad-" + chr(0xD800), type("TextSubclass", (str,), {})("hostile"))
        for value in bad_text:
            with self.subTest(value=repr(value)):
                with self.assertRaises(ValueError):
                    self.store.get(value)
                with self.assertRaises(ValueError):
                    self.store.get_owned(value, owner_id="owner")
                with self.assertRaises(ValueError):
                    self.store.get_dependencies(value)
                with self.assertRaises(ValueError):
                    self.store.append_task_event(
                        value, kind="task.progress", actor_id="worker",
                        payload={}, expected_version=run.version,
                    )
        with self.assertRaises(ValueError):
            self.store.list_queued_approved_by_session(type("TextSubclass", (str,), {})("a" * 64))
        with self.assertRaises(ValueError):
            self.store.list_queued_approved_by_session("a" * 64, after=("bad-" + chr(0xD800), run.run_id))
        with self.assertRaises(ValueError):
            self.store.list_queued_approved_by_session("a" * 64, after=("2026-01-01T00:00:00+00:00", type("TextSubclass", (str,), {})("cursor")))
        self.assertEqual(self.store.get(run.run_id).run_id, run.run_id)

    def test_recovery_rejects_hostile_actor_and_datetime_before_mutation(self):
        run = self.create(key="strict-recovery-boundary")
        approved = self.store.approve(
            run.run_id, actor_id="scheduler-reviewer",
            session_id="recovery-test-approval", expected_version=run.version,
        )
        self.store.transition(
            run.run_id, expected_version=approved.version, to_state="running",
            lease_owner="worker", lease_seconds=1,
        )
        running = self.store.get(run.run_id)
        hostile_actor = type("ActorSubclass", (str,), {})("scheduler")
        with self.assertRaises(ValueError):
            self.store.recover_expired_with_events(actor_id=hostile_actor)
        with self.assertRaises(ValueError):
            self.store.recover_expired_with_events(actor_id="scheduler", now=type("DateSubclass", (datetime,), {})(2026, 1, 1, tzinfo=timezone.utc))
        persisted = self.store.get(run.run_id)
        self.assertEqual(persisted.state, "running")
        self.assertEqual(persisted.version, running.version)


    def test_transition_with_event_rejects_state_and_error_subclasses_before_mutation(self):
        run = self.create(key="strict-event-state")
        with self.assertRaises(ValueError):
            self.store.transition_with_event(
                run.run_id, expected_version=run.version,
                to_state=type("StateSubclass", (str,), {})("failed"),
                event_kind="task.failed", actor_id="worker", event_payload={},
            )
        with self.assertRaises(ValueError):
            self.store.transition_with_event(
                run.run_id, expected_version=run.version,
                to_state="failed", event_kind="task.failed", actor_id="worker",
                event_payload={}, error_code=type("CodeSubclass", (str,), {})("failed"),
            )
        persisted = self.store.get(run.run_id)
        self.assertEqual(persisted.state, "queued")
        self.assertEqual(persisted.version, run.version)


    def test_transition_rejects_error_code_string_subclass_before_mutation(self):
        run = self.create(key="strict-error-code")
        hostile = type("TextSubclass", (str,), {})("invalid_code")
        with self.assertRaises(ValueError):
            self.store.transition(
                run.run_id, expected_version=run.version,
                to_state="cancelled", error_code=hostile,
            )
        persisted = self.store.get(run.run_id)
        self.assertEqual(persisted.state, "queued")
        self.assertEqual(persisted.version, run.version)


    def _reserve_release(self, store, args):
        reservation_args = {
            key: value for key, value in args.items()
            if key not in {"container_id", "gate_pid"}
        }
        return store.create_execution_provisioning_reservation(**reservation_args)

    def _create_reserved_release_intent(self, store, args):
        reservation = self._reserve_release(store, args)
        intent = store.create_execution_release_intent(
            **args, reservation_id=reservation["reservation_id"],
        )
        return intent, reservation

    def _prepared_release_fixture(self, *, strict_sessions=False):
        from automation.agent_execution_spec import AgentExecutionSpec
        from automation.worker_registry import WorkerRegistry

        database = str(Path(self.tmp.name) / (
            "strict-release.sqlite3" if strict_sessions else "release.sqlite3"
        ))
        store = WorkflowRunStore(
            database, require_active_approval_sessions=strict_sessions,
        )
        if strict_sessions:
            with store._connect() as db:
                db.execute("""
                    CREATE TABLE auth_sessions (
                        token_hash TEXT PRIMARY KEY,
                        expires_at TEXT NOT NULL,
                        revoked_at TEXT
                    )
                """)
        spec = AgentExecutionSpec(
            spec_id="release-intent-spec", role="release-check",
            instructions="Run only the approved bounded task.",
        )
        store.register_agent_execution_spec(spec, owner_id="test-owner")
        run = store.create(
            idempotency_key="release-intent-task",
            workflow_name="release-check",
            definition=[{
                "name": "review", "action": "emit", "argument": "safe",
                "requires_approval": True,
            }],
            agent_execution_spec_id=spec.spec_id,
            owner_id="test-owner",
        )
        approval_session = "release-approval-session"
        approval_hash = hashlib.sha256(approval_session.encode("utf-8")).hexdigest()
        if strict_sessions:
            expires = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
            with store._connect() as db:
                db.execute(
                    "INSERT INTO auth_sessions(token_hash, expires_at, revoked_at) "
                    "VALUES (?, ?, NULL)", (approval_hash, expires),
                )
        run = store.approve(
            run.run_id, actor_id="reviewer", session_id=approval_session,
            expected_version=run.version,
        )
        registry = WorkerRegistry(database)
        session = registry.register("release-worker")
        claimed = store.claim_next(
            worker_id=session.worker_id,
            worker_session=(session.worker_id, session.session_token),
        )
        self.assertIsNotNone(claimed)
        args = {
            "task_id": claimed.run_id,
            "expected_version": claimed.version,
            "worker_id": session.worker_id,
            "worker_session": (session.worker_id, session.session_token),
            "execution_spec_id": spec.spec_id,
            "execution_spec_digest": claimed.agent_execution_spec_digest,
            "image_digest": "a" * 64,
            "argv": ["/usr/local/bin/yuki-approved-analysis", "--safe-mode"],
            "container_id": "b" * 64,
            "gate_pid": 1234,
        }
        return store, registry, session, claimed, args, approval_hash

    def test_provisioning_recovery_requires_label_lookup_and_confirmed_absence(self):
        store, _registry, _session, claimed, args, _approval_hash = self._prepared_release_fixture()
        reservation_args = {key: value for key, value in args.items() if key not in {"container_id", "gate_pid"}}
        reservation = store.create_execution_provisioning_reservation(**reservation_args)
        store.mark_execution_provisioning_reconciliation_required(
            reservation["reservation_id"], failure_code="docker_create_ambiguous",
        )
        with self.assertRaises(WorkflowTransitionError):
            store.finalize_absent_execution_provisioning_reservation(
                reservation["reservation_id"], evidence={"daemon_absent": True},
            )
        result = store.finalize_absent_execution_provisioning_reservation(
            reservation["reservation_id"],
            evidence={"label_lookup_completed": True, "match_count": 0, "daemon_absent": True},
        )
        self.assertEqual(result["state"], "terminal")
        self.assertEqual(store.get(claimed.run_id).state, "interrupted")
        self.assertEqual(store.get(claimed.run_id).error_code, "provisioning_reconciled")
        self.assertEqual(store.get_execution_provisioning_reservation(reservation["reservation_id"])["state"],
                         "terminal")
        self.assertEqual(store.list_unresolved_execution_provisioning_reservations(), [])

    def test_provisioning_recovery_accepts_only_verified_exact_id_cleanup(self):
        store, _registry, _session, _claimed, args, _approval_hash = self._prepared_release_fixture()
        reservation_args = {key: value for key, value in args.items() if key not in {"container_id", "gate_pid"}}
        reservation = store.create_execution_provisioning_reservation(**reservation_args)
        store.mark_execution_provisioning_reconciliation_required(
            reservation["reservation_id"], failure_code="daemon_response_lost",
        )
        invalid = {"label_lookup_completed": True, "match_count": 1, "daemon_absent": True,
                   "cleanup_method": "container_name", "cleanup_verified": True}
        with self.assertRaises(WorkflowTransitionError):
            store.finalize_absent_execution_provisioning_reservation(
                reservation["reservation_id"], evidence=invalid,
            )
        valid = {"label_lookup_completed": True, "match_count": 1, "daemon_absent": True,
                 "cleanup_method": "exact_container_id", "cleanup_verified": True}
        result = store.finalize_absent_execution_provisioning_reservation(
            reservation["reservation_id"], evidence=valid,
        )
        self.assertEqual(result["task_state"], "interrupted")
    def test_provisioning_reservation_precedes_docker_and_converts_atomically(self):
        store, _registry, _session, claimed, args, _approval_hash = self._prepared_release_fixture()
        reservation_args = {key: value for key, value in args.items() if key not in {"container_id", "gate_pid"}}
        reservation = store.create_execution_provisioning_reservation(**reservation_args)
        self.assertEqual(reservation["state"], "provisioning")
        self.assertTrue(reservation["container_name"].startswith("yuki-gate-"))
        self.assertEqual(reservation["docker_label"],
                         "com.yuki.execution-reservation=" + reservation["reservation_id"])
        self.assertEqual(store.get_execution_provisioning_reservation(reservation["reservation_id"])["state"],
                         "provisioning")
        self.assertEqual(store.list_unresolved_execution_provisioning_reservations()[0]["reservation_id"],
                         reservation["reservation_id"])
        with store._connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM execution_release_intents").fetchone()[0], 0)
        intent = store.create_execution_release_intent(**args, reservation_id=reservation["reservation_id"])
        self.assertEqual(intent["state"], "authorized")
        self.assertEqual(store.get_execution_provisioning_reservation(reservation["reservation_id"])["state"],
                         "converted")
        with store._connect() as db:
            row = db.execute("SELECT provisioning_reservation_id FROM execution_release_intents WHERE task_id=?",
                             (claimed.run_id,)).fetchone()
        self.assertEqual(row["provisioning_reservation_id"], reservation["reservation_id"])
        self.assertEqual(store.list_unresolved_execution_provisioning_reservations(), [])

    def test_provisioning_conversion_survives_lease_heartbeat_version_advance(self):
        store, _registry, session, claimed, args, _approval_hash = self._prepared_release_fixture()
        reservation_args = {key: value for key, value in args.items() if key not in {"container_id", "gate_pid"}}
        reservation = store.create_execution_provisioning_reservation(**reservation_args)

        renewed = store.renew_lease(
            claimed.run_id, worker_id=session.worker_id,
            expected_version=claimed.version,
            expected_worker_session=(session.worker_id, session.session_token),
        )
        self.assertEqual(renewed.version, claimed.version + 1)

        # Conversion uses the current lease/session and immutable authorization
        # tuple, not a stale version snapshot captured before Docker create.
        intent = store.create_execution_release_intent(
            **args, reservation_id=reservation["reservation_id"],
        )
        self.assertEqual(intent["state"], "authorized")
        with store._connect() as db:
            row = db.execute(
                "SELECT task_version, provisioning_reservation_id FROM execution_release_intents WHERE task_id=?",
                (claimed.run_id,),
            ).fetchone()
        self.assertEqual(row["task_version"], renewed.version)
        self.assertEqual(row["provisioning_reservation_id"], reservation["reservation_id"])
        self.assertEqual(
            store.get_execution_provisioning_reservation(reservation["reservation_id"])["state"],
            "converted",
        )

    def test_provisioning_reservation_conversion_rejects_mismatched_argv(self):
        store, _registry, _session, claimed, args, _approval_hash = self._prepared_release_fixture()
        reservation_args = {key: value for key, value in args.items() if key not in {"container_id", "gate_pid"}}
        reservation = store.create_execution_provisioning_reservation(**reservation_args)
        changed = dict(args)
        changed["argv"] = ["/usr/bin/unexpected-command"]
        with self.assertRaisesRegex(WorkflowConflict, "does not match"):
            store.create_execution_release_intent(**changed, reservation_id=reservation["reservation_id"])
        self.assertEqual(store.get(claimed.run_id).state, "running")
        self.assertEqual(store.get_execution_provisioning_reservation(reservation["reservation_id"])["state"],
                         "provisioning")
        with store._connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM execution_release_intents").fetchone()[0], 0)
    def test_execution_release_intent_requires_provisioning_reservation(self):
        store, _registry, _session, claimed, args, _approval_hash = (
            self._prepared_release_fixture()
        )
        with self.assertRaises(TypeError):
            store.create_execution_release_intent(**args)
        self.assertEqual(store.list_unresolved_execution_provisioning_reservations(), [])
        self.assertEqual(store.get(claimed.run_id).state, "running")

    def test_execution_release_intent_atomically_binds_approved_task_and_gate(self):
        store, _registry, _session, claimed, args, _approval_hash = (
            self._prepared_release_fixture()
        )
        reservation = self._reserve_release(store, args)
        intent = store.create_execution_release_intent(
            **args, reservation_id=reservation["reservation_id"],
        )
        self.assertEqual(intent["state"], "authorized")
        self.assertEqual(intent["task_id"], claimed.run_id)
        self.assertEqual(intent["container_id"], "b" * 64)
        self.assertEqual(
            intent["argv_digest"],
            hashlib.sha256(
                b'["/usr/local/bin/yuki-approved-analysis","--safe-mode"]'
            ).hexdigest(),
        )
        with store._connect() as db:
            row = db.execute(
                "SELECT state, worker_session_hash, approval_session_hash, "
                "execution_spec_digest, image_digest, argv_json, container_id, gate_pid "
                "FROM execution_release_intents WHERE task_id=?",
                (claimed.run_id,),
            ).fetchone()
        self.assertEqual(row["state"], "authorized")
        self.assertEqual(
            row["worker_session_hash"],
            hashlib.sha256(args["worker_session"][1].encode("utf-8")).hexdigest(),
        )
        self.assertEqual(row["approval_session_hash"], _approval_hash)
        self.assertEqual(row["execution_spec_digest"], args["execution_spec_digest"])
        self.assertEqual(row["image_digest"], "a" * 64)
        self.assertEqual(row["container_id"], "b" * 64)
        self.assertEqual(row["gate_pid"], 1234)
        with self.assertRaisesRegex(WorkflowConflict, "already has a one-shot"):
            store.create_execution_release_intent(
                **args, reservation_id=reservation["reservation_id"],
            )

    def test_execution_release_intent_fails_when_approval_session_was_revoked(self):
        store, _registry, _session, _claimed, args, approval_hash = (
            self._prepared_release_fixture(strict_sessions=True)
        )
        reservation = self._reserve_release(store, args)
        with store._connect() as db:
            db.execute(
                "UPDATE auth_sessions SET revoked_at=? WHERE token_hash=?",
                (datetime.now(timezone.utc).isoformat(), approval_hash),
            )
        with self.assertRaisesRegex(WorkflowConflict, "revoked, expired"):
            store.create_execution_release_intent(
                **args, reservation_id=reservation["reservation_id"],
            )
        with store._connect() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM execution_release_intents"
            ).fetchone()[0]
        self.assertEqual(count, 0)

    def test_release_intent_committed_before_approval_revocation_wins_ordering(self):
        store, _registry, _session, claimed, args, approval_hash = (
            self._prepared_release_fixture(strict_sessions=True)
        )
        intent, _reservation = self._create_reserved_release_intent(store, args)
        with store._connect() as db:
            db.execute(
                "UPDATE auth_sessions SET revoked_at=? WHERE token_hash=?",
                (datetime.now(timezone.utc).isoformat(), approval_hash),
            )
            row = db.execute(
                "SELECT state, task_id, task_version FROM execution_release_intents "
                "WHERE intent_id=?", (intent["intent_id"],),
            ).fetchone()
        self.assertEqual(row["state"], "authorized")
        self.assertEqual(row["task_id"], claimed.run_id)
        self.assertEqual(row["task_version"], claimed.version)
        self.assertFalse(store.execution_approval_is_active(claimed.run_id))

    def test_execution_release_intent_fences_replaced_worker_session(self):
        store, registry, session, _claimed, args, _approval_hash = (
            self._prepared_release_fixture()
        )
        reservation = self._reserve_release(store, args)
        registry.register(session.worker_id)
        with self.assertRaisesRegex(WorkflowConflict, "not current or fresh"):
            store.create_execution_release_intent(
                **args, reservation_id=reservation["reservation_id"],
            )
        with store._connect() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM execution_release_intents"
            ).fetchone()[0]
        self.assertEqual(count, 0)


    def test_release_intent_lifecycle_transitions_are_cas_and_audited(self):
        store, _registry, _session, _claimed, args, _approval_hash = (
            self._prepared_release_fixture()
        )
        intent, _reservation = self._create_reserved_release_intent(store, args)
        intent_id = intent["intent_id"]
        first = store.transition_execution_release_intent(
            intent_id, expected_state="authorized", to_state="delivering",
            evidence={"delivery_attempt": 1},
        )
        second = store.transition_execution_release_intent(
            intent_id, expected_state="delivering", to_state="released",
            evidence={"delivery_acknowledged": True, "exec_observed": True},
        )
        third = store.transition_execution_release_intent(
            intent_id, expected_state="released", to_state="running",
            evidence={"monitor_started": True},
        )
        self.assertEqual([first["sequence"], second["sequence"], third["sequence"]], [1, 2, 3])
        with self.assertRaises(WorkflowConflict):
            store.transition_execution_release_intent(
                intent_id, expected_state="released", to_state="running",
                evidence={"monitor_started": True},
            )
        record = store.get_execution_release_intent(intent_id)
        self.assertEqual(record["state"], "running")
        self.assertEqual([event["to_state"] for event in record["events"]],
                         ["delivering", "released", "running"])
        self.assertEqual(record["argv"], args["argv"])

    def test_running_release_intent_requires_result_and_verified_cleanup_before_terminal(self):
        store, _registry, _session, _claimed, args, _approval_hash = (
            self._prepared_release_fixture()
        )
        intent, _reservation = self._create_reserved_release_intent(store, args)
        store.transition_execution_release_intent(
            intent["intent_id"], expected_state="authorized",
            to_state="delivering", evidence={"delivery_attempt": 1},
        )
        store.transition_execution_release_intent(
            intent["intent_id"], expected_state="delivering",
            to_state="released",
            evidence={"delivery_acknowledged": True, "exec_observed": True},
        )
        store.transition_execution_release_intent(
            intent["intent_id"], expected_state="released",
            to_state="running", evidence={"monitor_started": True},
        )
        with self.assertRaises(WorkflowTransitionError):
            store.transition_execution_release_intent(
                intent["intent_id"], expected_state="running",
                to_state="terminal",
                evidence={"result_recorded": True, "daemon_absent": False},
                cleanup_verified=False,
            )
        terminal = store.transition_execution_release_intent(
            intent["intent_id"], expected_state="running",
            to_state="terminal",
            evidence={"result_recorded": True, "daemon_absent": True},
            cleanup_verified=True,
        )
        self.assertEqual(terminal["state"], "terminal")

    def test_release_intent_reconciliation_requires_verified_daemon_absence(self):
        store, _registry, _session, _claimed, args, _approval_hash = (
            self._prepared_release_fixture()
        )
        intent, _reservation = self._create_reserved_release_intent(store, args)
        store.transition_execution_release_intent(
            intent["intent_id"], expected_state="authorized",
            to_state="reconciliation_required",
            evidence={"failure_code": "ambiguous_delivery"},
        )
        with self.assertRaises(WorkflowTransitionError):
            store.transition_execution_release_intent(
                intent["intent_id"], expected_state="reconciliation_required",
                to_state="terminal", evidence={"daemon_absent": False},
                cleanup_verified=True,
            )
        self.assertEqual(
            store.list_reconciliation_required_execution_intents()[0]["intent_id"],
            intent["intent_id"],
        )
        with self.assertRaises(WorkflowTransitionError):
            store.transition_execution_release_intent(
                intent["intent_id"], expected_state="reconciliation_required",
                to_state="terminal", evidence={"daemon_absent": True},
                cleanup_verified=False,
            )
        result = store.transition_execution_release_intent(
            intent["intent_id"], expected_state="reconciliation_required",
            to_state="terminal",
            evidence={"daemon_absent": True, "cleanup_method": "exact_container_id"},
            cleanup_verified=True,
        )
        self.assertEqual(result["state"], "terminal")
        self.assertEqual(store.list_reconciliation_required_execution_intents(), [])

    def test_release_intent_rejects_invalid_state_edges_and_unbounded_evidence(self):
        store, _registry, _session, _claimed, args, _approval_hash = (
            self._prepared_release_fixture()
        )
        intent, _reservation = self._create_reserved_release_intent(store, args)
        with self.assertRaises(WorkflowTransitionError):
            store.transition_execution_release_intent(
                intent["intent_id"], expected_state="authorized",
                to_state="released", evidence={},
            )
        with self.assertRaises(ValueError):
            store.transition_execution_release_intent(
                intent["intent_id"], expected_state="authorized",
                to_state="delivering", evidence={"blob": "x" * 9000},
            )
        self.assertEqual(
            store.get_execution_release_intent(intent["intent_id"])["state"],
            "authorized",
        )

    def test_reconciliation_finalization_interrupts_task_and_closes_intent_atomically(self):
        store, _registry, _session, claimed, args, _approval_hash = (
            self._prepared_release_fixture()
        )
        intent, _reservation = self._create_reserved_release_intent(store, args)
        store.transition_execution_release_intent(
            intent["intent_id"], expected_state="authorized",
            to_state="reconciliation_required",
            evidence={"failure_code": "ambiguous_delivery"},
        )
        result = store.finalize_reconciled_execution_intent(
            intent["intent_id"],
            evidence={
                "daemon_absent": True,
                "cleanup_verified": True,
                "cleanup_method": "exact_container_id",
                "daemon_inspect_absent": True,
            },
        )
        self.assertEqual(result["state"], "terminal")
        self.assertEqual(result["task_state"], "interrupted")
        task = store.get(claimed.run_id)
        self.assertEqual(task.state, "interrupted")
        self.assertEqual(task.error_code, "execution_reconciled")
        self.assertIsNone(task.lease_owner)
        with store._connect() as db:
            events = db.execute(
                "SELECT kind, payload_json FROM task_events WHERE task_id=? ORDER BY sequence",
                (claimed.run_id,),
            ).fetchall()
        terminal_events = [row for row in events if row["kind"] == "task.interrupted"]
        self.assertEqual(len(terminal_events), 1)
        self.assertEqual(
            json.loads(terminal_events[0]["payload_json"])["release_intent_id"],
            intent["intent_id"],
        )
        persisted_intent = store.get_execution_release_intent(intent["intent_id"])
        self.assertEqual(persisted_intent["state"], "terminal")
        self.assertEqual(
            persisted_intent["events"][-1]["to_state"], "terminal",
        )

    def test_reconciliation_finalization_requires_exact_id_cleanup_evidence(self):
        store, _registry, _session, claimed, args, _approval_hash = (
            self._prepared_release_fixture()
        )
        intent, _reservation = self._create_reserved_release_intent(store, args)
        store.transition_execution_release_intent(
            intent["intent_id"], expected_state="authorized",
            to_state="reconciliation_required",
            evidence={"failure_code": "daemon_unknown"},
        )
        for evidence in (
            {"daemon_absent": True, "cleanup_verified": True, "cleanup_method": "name"},
            {"daemon_absent": False, "cleanup_verified": True, "cleanup_method": "exact_container_id"},
            {"daemon_absent": True, "cleanup_verified": False, "cleanup_method": "exact_container_id"},
        ):
            with self.subTest(evidence=evidence):
                with self.assertRaises(WorkflowTransitionError):
                    store.finalize_reconciled_execution_intent(
                        intent["intent_id"], evidence=evidence,
                    )
        self.assertEqual(store.get(claimed.run_id).state, "running")
        self.assertEqual(
            store.get_execution_release_intent(intent["intent_id"])["state"],
            "reconciliation_required",
        )

if __name__ == "__main__":
    unittest.main()

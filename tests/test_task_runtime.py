import sqlite3
from concurrent.futures import ThreadPoolExecutor
import tempfile
import unittest
from pathlib import Path

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowConflict, WorkflowRunStore, WorkflowTransitionError
from core.auth import BuiltInAuthService


class TaskRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "tasks.sqlite3"))
        self.grants = {"task:create", "task:read", "task:progress", "task:artifact",
                       "task:complete", "task:fail", "task:cancel", "task:retry", "task:list", "task:approve", "task:lease:renew"}
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: (actor in {"alice", "bob"} and action in self.grants) or (actor == "supervisor" and action == "task:recover"),
        )
        self.steps = [{"name": "review", "action": "emit", "argument": "inspect",
                       "requires_approval": False}]

    def create(self, key="task-1"):
        return self.runtime.enqueue(actor_id="alice", idempotency_key=key,
                                    name="test-task", steps=self.steps)

    def claim(self, task):
        return self.store.claim_next(worker_id="worker-a")

    def test_task_records_are_persistently_owner_scoped(self):
        alice_task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="owner-shared-key",
            name="same-task", steps=self.steps,
        )
        bob_task = self.runtime.enqueue(
            actor_id="bob", idempotency_key="bob-private-key",
            name="same-task", steps=self.steps,
        )
        self.assertEqual(self.store.get(alice_task.task_id).owner_id, "alice")
        self.assertEqual(self.store.get(bob_task.task_id).owner_id, "bob")
        self.assertEqual(
            [task.task_id for task in self.runtime.list_tasks(actor_id="alice")],
            [alice_task.task_id],
        )
        self.assertEqual(
            [task.task_id for task in self.runtime.list_tasks(actor_id="bob")],
            [bob_task.task_id],
        )
        with self.assertRaises(KeyError):
            self.runtime.get(actor_id="alice", task_id=bob_task.task_id)
        with self.assertRaises(KeyError):
            self.runtime.events(actor_id="alice", task_id=bob_task.task_id)
        bob_same_key = self.runtime.enqueue(
            actor_id="bob", idempotency_key="owner-shared-key",
            name="same-task", steps=self.steps,
        )
        self.assertNotEqual(alice_task.task_id, bob_same_key.task_id)
        self.assertEqual(self.store.get(bob_same_key.task_id).owner_id, "bob")
        self.assertCountEqual(
            [task.task_id for task in self.runtime.list_tasks(actor_id="bob")],
            [bob_task.task_id, bob_same_key.task_id],
        )

    def test_approval_is_rejected_for_task_without_approval_requirement(self):
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="no-approval-required",
            name="low-risk-task",
            steps=[{"name": "inspect", "action": "emit", "argument": "x",
                    "requires_approval": False}],
        )
        with self.assertRaisesRegex(WorkflowTransitionError, "does not require approval"):
            self.runtime.approve(
                actor_id="alice", task_id=task.task_id,
                session_id="opaque-session-token-123456789",
                expected_version=task.version,
            )
        self.assertIsNone(self.store.get(task.task_id).approved_by)

    def test_owner_cannot_mutate_another_owners_leased_task(self):
        bob_task = self.runtime.enqueue(
            actor_id="bob", idempotency_key="bob-lease-owner",
            name="bob-task", steps=self.steps,
        )
        claimed = self.store.claim_next(worker_id="worker-a")
        self.assertEqual(claimed.run_id, bob_task.task_id)
        with self.assertRaises(KeyError):
            self.runtime.renew_lease(
                actor_id="alice", task_id=bob_task.task_id,
                worker_id="worker-a", expected_version=claimed.version,
            )
        with self.assertRaises(KeyError):
            self.runtime.complete(
                actor_id="alice", task_id=bob_task.task_id,
                expected_version=claimed.version, worker_id="worker-a",
                result={"unexpected": True},
            )
        self.assertEqual(self.store.get(bob_task.task_id).state, "running")

    def test_legacy_unowned_tasks_are_quarantined_and_owner_is_immutable(self):
        legacy = self.store.create(
            idempotency_key="legacy-unowned", workflow_name="legacy-task",
            definition=self.steps,
        )
        self.assertIsNone(legacy.owner_id)
        self.assertEqual(self.runtime.list_tasks(actor_id="alice"), [])
        with self.assertRaises(KeyError):
            self.runtime.get(actor_id="alice", task_id=legacy.run_id)
        owned = self.create("immutable-owner")
        with self.store._connect() as db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    "UPDATE workflow_runs SET owner_id='bob' WHERE run_id=?",
                    (owned.task_id,),
                )
        self.assertEqual(self.store.get(owned.task_id).owner_id, "alice")

    def test_enqueue_is_idempotent_and_event_is_persisted(self):
        first = self.create()
        second = self.create()
        self.assertEqual(first.task_id, second.task_id)
        events = self.runtime.events(actor_id="alice", task_id=first.task_id)
        self.assertEqual([e.kind for e in events], ["task.created"])
        self.assertEqual(events[0].payload["step_count"], 1)

    def test_task_listing_requires_separate_capability_and_is_bounded(self):
        first = self.create("list-first")
        second = self.create("list-second")
        listed = self.runtime.list_tasks(actor_id="alice", limit=1)
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0].task_id, second.task_id)
        with self.assertRaises(PermissionError):
            self.runtime.list_tasks(actor_id="supervisor")
        with self.assertRaises(ValueError):
            self.runtime.list_tasks(actor_id="alice", limit=101)
        with self.assertRaises(ValueError):
            self.runtime.list_tasks(actor_id="alice", state="unknown")

    def test_redacted_dashboard_summaries_exclude_task_payloads(self):
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="dashboard-private",
            name="private-review",
            steps=[{"name": "review", "action": "emit",
                    "argument": "private customer data",
                    "requires_approval": False}],
        )
        summaries = self.runtime.list_task_summaries(actor_id="alice", state="queued", limit=10)
        summary = next(item for item in summaries if item.task_id == task.task_id)
        self.assertEqual(summary.name, "private-review")
        self.assertEqual(summary.state, "queued")
        self.assertFalse(hasattr(summary, "steps"))
        self.assertFalse(hasattr(summary, "result"))
        with self.assertRaises(PermissionError):
            self.runtime.list_task_summaries(actor_id="supervisor")

    def test_event_stream_supports_bounded_incremental_pages(self):
        task = self.create("event-pagination")
        claimed = self.store.claim_next(worker_id="worker-a")
        first = self.runtime.record_progress(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, message="first update", percent=25,
        )
        self.runtime.record_progress(
            actor_id="alice", task_id=task.task_id,
            expected_version=first.version, message="second update", percent=50,
        )
        page_one = self.runtime.events(
            actor_id="alice", task_id=task.task_id, after_sequence=1, limit=1,
        )
        page_two = self.runtime.events(
            actor_id="alice", task_id=task.task_id,
            after_sequence=page_one[-1].sequence, limit=1,
        )
        self.assertEqual([event.sequence for event in page_one], [2])
        self.assertEqual([event.sequence for event in page_two], [3])
        self.assertEqual(page_one[0].payload["message"], "first update")
        with self.assertRaises(ValueError):
            self.runtime.events(actor_id="alice", task_id=task.task_id, limit=501)
        with self.assertRaises(PermissionError):
            self.runtime.events(actor_id="supervisor", task_id=task.task_id)

    def test_recent_events_returns_newest_bounded_page_and_enforces_owner(self):
        task = self.create("recent-event-page")
        claimed = self.store.claim_next(worker_id="worker-a")
        first = self.runtime.record_progress(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, message="first", percent=10,
        )
        second = self.runtime.record_progress(
            actor_id="alice", task_id=task.task_id,
            expected_version=first.version, message="second", percent=20,
        )
        self.runtime.record_progress(
            actor_id="alice", task_id=task.task_id,
            expected_version=second.version, message="third", percent=30,
        )
        recent = self.runtime.recent_events(
            actor_id="alice", task_id=task.task_id, limit=2,
        )
        self.assertEqual([event.sequence for event in recent], [3, 4])
        self.assertEqual(recent[0].payload["message"], "second")
        with self.assertRaises(KeyError):
            self.runtime.recent_events(actor_id="bob", task_id=task.task_id)
        with self.assertRaises(PermissionError):
            self.runtime.recent_events(actor_id="supervisor", task_id=task.task_id)
        with self.assertRaises(ValueError):
            self.runtime.recent_events(actor_id="alice", task_id=task.task_id, limit=501)

    def test_session_revocation_uses_privileged_task_cancel_authorization(self):
        auth = BuiltInAuthService(
            str(Path(self.tmp.name) / "auth.sqlite3"), password_iterations=100_000,
        )
        admin = auth.bootstrap_admin("task.admin", "A sufficiently long admin password 7!")
        session = auth.authenticate("task.admin", "A sufficiently long admin password 7!")
        runtime = TaskRuntime(self.store, authorize=auth.task_runtime_authorizer())
        task = runtime.enqueue(
            actor_id=admin.user_id, idempotency_key="auth-revocation-cancel",
            name="approval-gated", steps=[{
                "name": "inspect", "action": "emit", "argument": "safe",
                "requires_approval": True,
            }],
        )
        runtime.approve(
            actor_id=admin.user_id, task_id=task.task_id,
            session_id=session.token, expected_version=task.version,
        )
        cancelled = runtime.revoke_session_approvals(session.token)
        self.assertEqual([item.task_id for item in cancelled], [task.task_id])
        self.assertEqual(self.store.get(task.task_id).state, "cancelled")

    def test_session_revocation_cancels_approvals_after_owner_is_disabled(self):
        auth = BuiltInAuthService(
            str(Path(self.tmp.name) / "disabled-owner-auth.sqlite3"),
            password_iterations=100_000,
        )
        admin = auth.bootstrap_admin("disabled.admin", "A sufficiently long admin password 7!")
        session = auth.authenticate("disabled.admin", "A sufficiently long admin password 7!")
        runtime = TaskRuntime(self.store, authorize=auth.task_runtime_authorizer())
        task = runtime.enqueue(
            actor_id=admin.user_id, idempotency_key="disabled-owner-approved-task",
            name="approval-gated", steps=[{
                "name": "inspect", "action": "emit", "argument": "safe",
                "requires_approval": True,
            }],
        )
        runtime.approve(
            actor_id=admin.user_id, task_id=task.task_id,
            session_id=session.token, expected_version=task.version,
        )

        self.assertTrue(auth.disable_user(admin.user_id))
        self.assertIsNone(auth.resolve_session(session.token))
        # Revocation is a system lifecycle action and must not depend on
        # permissions that were intentionally withdrawn by account disabling.
        cancelled = runtime.revoke_session_approvals(session.token)

        self.assertEqual([item.task_id for item in cancelled], [task.task_id])
        self.assertEqual(self.store.get(task.task_id).state, "cancelled")
        events = self.store.list_task_events(task.task_id)
        self.assertEqual(events[-1].kind, "task.cancelled")
        self.assertEqual(events[-1].actor_id, "system:session-revocation")
        self.assertEqual(events[-1].payload["approved_by"], admin.user_id)

    def test_session_revocation_pages_beyond_first_hundred_queued_tasks(self):
        session = "revoked-session"
        protected = "different-session"
        definition = [{
            "name": "review", "action": "emit", "argument": "bounded",
            "requires_approval": True,
        }]
        approved_ids = []
        for index in range(105):
            task = self.runtime.enqueue(
                actor_id="alice", idempotency_key=f"session-page-{index}",
                name="approved-task", steps=definition,
            )
            approved = self.runtime.approve(
                actor_id="alice", task_id=task.task_id, session_id=session,
                expected_version=task.version,
            )
            approved_ids.append(approved.task_id)
        other = self.runtime.enqueue(
            actor_id="alice", idempotency_key="other-session-task",
            name="other-session-task", steps=definition,
        )
        self.runtime.approve(
            actor_id="alice", task_id=other.task_id, session_id=protected,
            expected_version=other.version,
        )
        unapproved = self.runtime.enqueue(
            actor_id="alice", idempotency_key="unapproved-task",
            name="unapproved-task", steps=definition,
        )

        cancelled = self.runtime.revoke_session_approvals(session)
        self.assertEqual({task.task_id for task in cancelled}, set(approved_ids))
        self.assertTrue(all(task.state == "cancelled" for task in cancelled))
        self.assertEqual(self.store.get(other.task_id).state, "queued")
        self.assertEqual(self.store.get(unapproved.task_id).state, "queued")

    def test_approval_and_audit_event_roll_back_together(self):
        definition = [{"name": "protected", "action": "emit", "argument": "work",
                       "requires_approval": True}]
        task = self.runtime.enqueue(actor_id="alice", idempotency_key="atomic-approval",
                                    name="protected-task", steps=definition)
        with self.store._connect() as db:
            db.execute("""
                CREATE TRIGGER reject_approval_audit BEFORE INSERT ON task_events
                WHEN NEW.kind='task.approved'
                BEGIN SELECT RAISE(ABORT, 'injected audit failure'); END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.runtime.approve(actor_id="alice", task_id=task.task_id,
                                 session_id="test-session", expected_version=task.version)
        unchanged = self.store.get(task.task_id)
        self.assertEqual(unchanged.state, "queued")
        self.assertEqual(unchanged.version, task.version)
        self.assertIsNone(unchanged.approved_by)
        self.assertEqual([event.kind for event in self.store.list_task_events(task.task_id)],
                         ["task.created"])

    def test_terminal_transition_and_audit_event_roll_back_together(self):
        task = self.create("atomic-completion")
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute("""
                CREATE TRIGGER reject_completion_audit BEFORE INSERT ON task_events
                WHEN NEW.kind='task.completed'
                BEGIN SELECT RAISE(ABORT, 'injected audit failure'); END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.runtime.complete(actor_id="alice", task_id=task.task_id,
                                  expected_version=claimed.version, worker_id="worker-a",
                                  result={"ok": True})
        unchanged = self.store.get(task.task_id)
        self.assertEqual(unchanged.state, "running")
        self.assertEqual(unchanged.version, claimed.version)
        self.assertIsNone(unchanged.result)
        self.assertEqual([event.kind for event in self.store.list_task_events(task.task_id)],
                         ["task.created"])

    def test_authorization_fails_closed(self):
        with self.assertRaises(PermissionError):
            TaskRuntime(self.store).enqueue(actor_id="alice", idempotency_key="no-auth",
                                            name="task", steps=self.steps)
        broken = TaskRuntime(self.store, authorize=lambda *_: (_ for _ in ()).throw(RuntimeError()))
        with self.assertRaises(PermissionError):
            broken.enqueue(actor_id="alice", idempotency_key="broken-auth",
                           name="task", steps=self.steps)

    def test_progress_is_versioned_and_durable(self):
        task = self.create()
        claimed = self.claim(task)
        updated = self.runtime.record_progress(actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, message="Analyzing", percent=25)
        self.assertEqual(updated.version, claimed.version + 1)
        with self.assertRaises(WorkflowConflict):
            self.runtime.record_progress(actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, message="stale")
        self.assertEqual([e.kind for e in self.runtime.events(actor_id="alice", task_id=task.task_id)],
                         ["task.created", "task.progress"])

    def test_artifact_is_journaled(self):
        task = self.create()
        claimed = self.claim(task)
        self.runtime.record_artifact(actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, artifact_type="report",
            reference="artifact://report-1", metadata={"format": "markdown"})
        event = self.runtime.events(actor_id="alice", task_id=task.task_id)[-1]
        self.assertEqual(event.kind, "task.artifact")
        self.assertEqual(event.payload["reference"], "artifact://report-1")

    def test_only_current_worker_can_complete(self):
        task = self.create()
        claimed = self.claim(task)
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.complete(actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, worker_id="worker-b", result={})
        done = self.runtime.complete(actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, worker_id="worker-a", result={"ok": True})
        self.assertEqual(done.state, "succeeded")
        self.assertEqual(self.runtime.events(actor_id="alice", task_id=task.task_id)[-1].kind,
                         "task.completed")

    def test_expired_lease_cannot_complete(self):
        task = self.create()
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute("UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                       (task.task_id,))
        with self.assertRaises(WorkflowConflict):
            self.runtime.complete(actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, worker_id="worker-a", result={})

    def test_fail_rejects_expired_lease_at_atomic_commit_boundary(self):
        task = self.create("expired-failure-lease")
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                (task.task_id,),
            )

        with self.assertRaises(WorkflowConflict):
            self.runtime.fail(
                actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, worker_id="worker-a",
                error_code="provider_error",
            )

        unchanged = self.store.get(task.task_id)
        self.assertEqual(unchanged.state, "running")
        self.assertEqual(unchanged.version, claimed.version)
        self.assertEqual(unchanged.lease_owner, "worker-a")
        self.assertEqual(
            [event.kind for event in self.store.list_task_events(task.task_id)],
            ["task.created"],
        )

    def test_cancel_is_versioned_and_terminal(self):
        task = self.create()
        cancelled = self.runtime.cancel(actor_id="alice", task_id=task.task_id,
                                         expected_version=task.version)
        self.assertEqual(cancelled.state, "cancelled")
        self.assertEqual(self.runtime.events(actor_id="alice", task_id=task.task_id)[-1].kind,
                         "task.cancelled")
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.cancel(actor_id="alice", task_id=task.task_id,
                                 expected_version=cancelled.version)


    def test_retry_requires_permission_and_failed_or_interrupted_state(self):
        task = self.create("retry-permission")
        with self.assertRaises(PermissionError):
            self.runtime.retry_failed(actor_id="supervisor", task_id=task.task_id,
                                      expected_version=task.version)
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.retry_failed(actor_id="alice", task_id=task.task_id,
                                      expected_version=task.version)

    def test_retry_creates_fresh_task_with_provenance_and_is_idempotent(self):
        task = self.create("retry-source")
        claimed = self.claim(task)
        failed = self.runtime.fail(actor_id="alice", task_id=task.task_id,
                                   expected_version=claimed.version, worker_id="worker-a",
                                   error_code="provider_error")
        retried = self.runtime.retry_failed(actor_id="alice", task_id=task.task_id,
                                             expected_version=failed.version)
        self.assertNotEqual(retried.task_id, task.task_id)
        self.assertEqual(retried.state, "queued")
        self.assertEqual(retried.attempts, 0)
        events = self.runtime.events(actor_id="alice", task_id=retried.task_id)
        self.assertEqual([event.kind for event in events], ["task.created"])
        self.assertEqual(events[0].payload["retry_of"], task.task_id)
        again = self.runtime.retry_failed(actor_id="alice", task_id=task.task_id,
                                          expected_version=failed.version)
        self.assertEqual(again.task_id, retried.task_id)

    def test_concurrent_retry_requests_share_one_audited_retry(self):
        task = self.create("retry-concurrent-source")
        claimed = self.claim(task)
        failed = self.runtime.fail(
            actor_id="alice", task_id=task.task_id, expected_version=claimed.version,
            worker_id="worker-a", error_code="provider_error",
        )
        with ThreadPoolExecutor(max_workers=8) as pool:
            retries = list(pool.map(
                lambda _: self.runtime.retry_failed(
                    actor_id="alice", task_id=task.task_id,
                    expected_version=failed.version,
                ),
                range(16),
            ))
        self.assertEqual(len({item.task_id for item in retries}), 1)
        events = self.store.list_task_events(retries[0].task_id)
        self.assertEqual([event.kind for event in events], ["task.created"])
        self.assertEqual(events[0].payload["retry_of"], task.task_id)
        self.assertEqual(events[0].payload["source_version"], failed.version)

    def test_retry_creation_and_provenance_roll_back_together(self):
        task = self.create("retry-atomic-source")
        claimed = self.claim(task)
        failed = self.runtime.fail(
            actor_id="alice", task_id=task.task_id, expected_version=claimed.version,
            worker_id="worker-a", error_code="provider_error",
        )
        retry_key = f"retry:{task.task_id}:{failed.version}"
        with self.store._connect() as db:
            db.execute("""
                CREATE TRIGGER reject_retry_created_event BEFORE INSERT ON task_events
                WHEN NEW.kind='task.created'
                BEGIN SELECT RAISE(ABORT, 'injected retry audit failure'); END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.runtime.retry_failed(
                actor_id="alice", task_id=task.task_id,
                expected_version=failed.version,
            )
        with self.store._connect() as db:
            self.assertIsNone(db.execute(
                "SELECT 1 FROM workflow_runs WHERE idempotency_key=?", (retry_key,),
            ).fetchone())

    def test_retry_rejects_stale_version_and_requires_fresh_approval(self):
        protected_steps = [{"name": "protected", "action": "emit", "argument": "work",
                            "requires_approval": True}]
        task = self.runtime.enqueue(actor_id="alice", idempotency_key="retry-protected",
                                    name="protected-task", steps=protected_steps)
        approved = self.store.approve(task.task_id, actor_id="alice", session_id="test-session",
                                      expected_version=task.version)
        claimed = self.store.claim_next(worker_id="worker-a")
        self.assertIsNotNone(claimed)
        failed = self.runtime.fail(actor_id="alice", task_id=task.task_id,
                                   expected_version=claimed.version, worker_id="worker-a",
                                   error_code="provider_error")
        retried = self.runtime.retry_failed(actor_id="alice", task_id=task.task_id,
                                            expected_version=failed.version)
        with self.assertRaises(WorkflowConflict):
            self.runtime.retry_failed(actor_id="alice", task_id=task.task_id,
                                      expected_version=task.version)
        self.assertIsNone(self.store.claim_next(worker_id="worker-b"))
        self.assertEqual(self.store.get(retried.task_id).state, "queued")

    def test_invalid_progress_payload_is_rejected(self):
        task = self.create()
        claimed = self.claim(task)
        with self.assertRaises(ValueError):
            self.runtime.record_progress(actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, message="x" * 1001)
        with self.assertRaises(ValueError):
            self.runtime.record_progress(actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, message="ok", percent=True)

    def test_recovered_worker_cannot_renew_its_stale_lease(self):
        task = self.create("recover-stale-worker")
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                (task.task_id,),
            )

        recovered = self.runtime.recover_expired(actor_id="supervisor")
        self.assertEqual([item.task_id for item in recovered], [task.task_id])
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.renew_lease(
                actor_id="alice", task_id=task.task_id, worker_id="worker-a",
                expected_version=claimed.version,
            )

    def test_expired_lease_recovery_is_authorized_and_journaled(self):
        task = self.create("recover-expired")
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute("UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                       (task.task_id,))
        with self.assertRaises(PermissionError):
            self.runtime.recover_expired(actor_id="alice")
        recovered = self.runtime.recover_expired(actor_id="supervisor")
        self.assertEqual([item.task_id for item in recovered], [task.task_id])
        self.assertEqual(recovered[0].state, "interrupted")
        events = self.runtime.events(actor_id="alice", task_id=task.task_id)
        self.assertEqual(events[-1].kind, "task.interrupted")
        self.assertFalse(events[-1].payload["automatic_replay"])

    def test_expired_lease_and_interruption_event_roll_back_together(self):
        task = self.create("recover-expired-atomic")
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                (task.task_id,),
            )
            db.execute("""
                CREATE TRIGGER reject_interrupted_audit BEFORE INSERT ON task_events
                WHEN NEW.kind='task.interrupted'
                BEGIN SELECT RAISE(ABORT, 'injected audit failure'); END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.runtime.recover_expired(actor_id="supervisor")
        unchanged = self.store.get(task.task_id)
        self.assertEqual(unchanged.state, "running")
        self.assertEqual(unchanged.version, claimed.version)
        self.assertEqual(unchanged.lease_owner, "worker-a")
        self.assertEqual([event.kind for event in self.store.list_task_events(task.task_id)],
                         ["task.created"])


    def test_learning_reconciliation_guard_cancels_before_cursor_advance(self):
        class Learning:
            def consent_state_for_owner(self, owner_id):
                return {"local_learning": True, "model_training": False, "consent_epoch": 0}
            def record_task_outcome(self, *args, **kwargs):
                raise AssertionError("no event should be recorded")

        runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: (
                actor == "alice" and action == "task:learning:reconcile" and task == ""
            ),
            learning_service=Learning(),
            learning_owner_resolver=lambda run: run.owner_id,
        )
        with self.assertRaisesRegex(
            RuntimeError, "learning_reconciliation_cancelled",
        ):
            runtime.reconcile_learning_events_with_guard(
                actor_id="alice", should_continue=lambda: False,
            )
        self.assertEqual(self.store.get_learning_reconciliation_cursor("alice"), 0)

    def test_learning_reconciliation_guard_fails_closed_on_callback_error(self):
        class Learning:
            def consent_state_for_owner(self, owner_id):
                return {"local_learning": True, "model_training": False, "consent_epoch": 0}
            def record_task_outcome(self, *args, **kwargs):
                raise AssertionError("no event should be recorded")

        runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "alice" and action == "task:learning:reconcile",
            learning_service=Learning(),
            learning_owner_resolver=lambda run: run.owner_id,
        )
        def broken_guard():
            raise OSError("private lease state")
        with self.assertRaisesRegex(RuntimeError, "learning_reconciliation_cancelled") as raised:
            runtime.reconcile_learning_events_with_guard(
                actor_id="alice", should_continue=broken_guard,
            )
        self.assertIsNone(raised.exception.__cause__)
        self.assertEqual(self.store.get_learning_reconciliation_cursor("alice"), 0)



if __name__ == "__main__":
    unittest.main()

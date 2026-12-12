import sqlite3
import tempfile
import unittest
from pathlib import Path

from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowConflict, WorkflowRunStore, WorkflowTransitionError


class TaskRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "tasks.sqlite3"))
        self.grants = {"task:create", "task:read", "task:progress", "task:artifact",
                       "task:complete", "task:fail", "task:cancel", "task:retry", "task:retry:any", "task:list", "task:approve"}
        self.runtime = TaskRuntime(
            self.store,
            authorize=self.authorize_task_action,
        )
        self.steps = [{"name": "review", "action": "emit", "argument": "inspect",
                       "requires_approval": False}]

    def authorize_task_action(self, actor, action, task_id):
        if actor == "supervisor":
            return action == "task:recover"
        if actor not in {"alice", "bob"} or action not in self.grants:
            return False
        if action in {"task:create", "task:list"}:
            return True
        run = self.store.get(task_id)
        if run is None:
            return False
        # Legacy unowned tasks require a separate, explicit migration privilege.
        if run.owner_hash is None and actor == "alice" and action == "task:retry:any":
            return True
        return run.owner_hash == self.store.owner_digest(actor)

    def create(self, key="task-1"):
        return self.runtime.enqueue(actor_id="alice", idempotency_key=key,
                                    name="test-task", steps=self.steps)

    def claim(self, task):
        return self.store.claim_next(worker_id="worker-a")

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

    def test_owner_scopes_idempotency_and_dashboard_listing(self):
        alice = self.runtime.enqueue(
            actor_id="alice", idempotency_key="shared-client-key",
            name="alice-task", steps=self.steps,
        )
        bob = self.runtime.enqueue(
            actor_id="bob", idempotency_key="shared-client-key",
            name="bob-task", steps=self.steps,
        )
        self.assertNotEqual(alice.task_id, bob.task_id)
        self.assertEqual(
            [task.task_id for task in self.runtime.list_tasks(actor_id="alice")],
            [alice.task_id],
        )
        self.assertEqual(
            [task.task_id for task in self.runtime.list_tasks(actor_id="bob")],
            [bob.task_id],
        )
        alice_summary = self.runtime.list_task_summaries(actor_id="alice")
        self.assertEqual([item.task_id for item in alice_summary], [alice.task_id])

    def test_owner_cannot_read_cancel_or_retry_another_owners_task(self):
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="alice-private-task",
            name="alice-private", steps=self.steps,
        )
        with self.assertRaises(PermissionError):
            self.runtime.get(actor_id="bob", task_id=task.task_id)
        with self.assertRaises(PermissionError):
            self.runtime.cancel(
                actor_id="bob", task_id=task.task_id,
                expected_version=task.version,
            )
        with self.assertRaises(PermissionError):
            self.runtime.retry_failed(
                actor_id="bob", task_id=task.task_id,
                expected_version=task.version,
            )

    def test_runtime_enforces_owner_even_when_host_grants_generic_task_actions(self):
        generic_grants = {
            "task:create", "task:read", "task:cancel", "task:retry", "task:progress",
        }
        runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task_id: action in generic_grants,
        )
        task = runtime.enqueue(
            actor_id="alice", idempotency_key="generic-grant-private",
            name="private-task", steps=self.steps,
        )

        with self.assertRaises(PermissionError):
            runtime.get(actor_id="bob", task_id=task.task_id)
        with self.assertRaises(PermissionError):
            runtime.cancel(
                actor_id="bob", task_id=task.task_id,
                expected_version=task.version,
            )
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET state='failed', error_code='test_failure' WHERE run_id=?",
                (task.task_id,),
            )
        failed = self.store.get(task.task_id)
        with self.assertRaises(PermissionError):
            runtime.retry_failed(
                actor_id="bob", task_id=task.task_id,
                expected_version=failed.version,
            )

        generic_grants.add("task:read:any")
        self.assertEqual(runtime.get(actor_id="bob", task_id=task.task_id).task_id, task.task_id)

    def test_worker_requires_explicit_any_permission_for_cross_owner_progress(self):
        grants = {"task:create", "task:progress"}
        runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task_id: action in grants,
        )
        task = runtime.enqueue(
            actor_id="alice", idempotency_key="worker-owner-bound",
            name="worker-task", steps=self.steps,
        )
        claimed = self.store.claim_next(worker_id="worker-a")
        with self.assertRaises(PermissionError):
            runtime.record_progress(
                actor_id="worker-service", task_id=task.task_id,
                expected_version=claimed.version, message="working", percent=25,
            )

        grants.add("task:progress:any")
        updated = runtime.record_progress(
            actor_id="worker-service", task_id=task.task_id,
            expected_version=claimed.version, message="working", percent=25,
        )
        self.assertEqual(updated.task_id, task.task_id)

    def test_generic_retry_cannot_claim_legacy_unowned_task(self):
        legacy = self.store.create(
            idempotency_key="legacy-unowned-denied",
            workflow_name="legacy-task",
            definition=self.steps,
        )
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET state='failed', error_code='legacy_failure' WHERE run_id=?",
                (legacy.run_id,),
            )
        source = self.store.get(legacy.run_id)
        runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task_id: action == "task:retry",
        )
        with self.assertRaises(PermissionError):
            runtime.retry_failed(
                actor_id="alice", task_id=legacy.run_id,
                expected_version=source.version,
            )

    def test_retry_assigns_owner_to_legacy_unowned_task(self):
        legacy = self.store.create(
            idempotency_key="legacy-unowned",
            workflow_name="legacy-task",
            definition=self.steps,
        )
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET state='failed', error_code='legacy_failure' WHERE run_id=?",
                (legacy.run_id,),
            )
        source = self.store.get(legacy.run_id)
        retried = self.runtime.retry_failed(
            actor_id="alice", task_id=legacy.run_id,
            expected_version=source.version,
        )
        stored = self.store.get(retried.task_id)
        self.assertEqual(stored.owner_hash, self.store.owner_digest("alice"))
        self.assertEqual(
            [item.task_id for item in self.runtime.list_tasks(actor_id="alice")],
            [retried.task_id],
        )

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

    def test_session_revocation_cancels_running_task_with_lease_fence(self):
        session = "revoked-running-session"
        definition = [{
            "name": "review", "action": "emit", "argument": "bounded",
            "requires_approval": True,
        }]
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="session-running-revoke",
            name="approved-running-task", steps=definition,
        )
        self.runtime.approve(
            actor_id="alice", task_id=task.task_id, session_id=session,
            expected_version=task.version,
        )
        claimed = self.store.claim_next(worker_id="running-specialist")
        self.assertEqual(claimed.run_id, task.task_id)
        self.assertEqual(claimed.state, "running")

        revoked = self.runtime.revoke_session_approvals(session)
        self.assertEqual([item.task_id for item in revoked], [task.task_id])
        self.assertEqual(revoked[0].state, "cancelled")
        stored = self.store.get(task.task_id)
        self.assertEqual(stored.state, "cancelled")
        self.assertIsNone(stored.lease_owner)
        events = self.runtime.events(actor_id="alice", task_id=task.task_id)
        self.assertEqual(events[-1].kind, "task.cancelled")
        self.assertEqual(events[-1].payload["reason"], "session_revoked")
        self.assertEqual(events[-1].payload["prior_state"], "running")

    def test_session_revocation_does_not_cancel_running_task_after_lease_expiry(self):
        session = "expired-running-session"
        definition = [{
            "name": "review", "action": "emit", "argument": "bounded",
            "requires_approval": True,
        }]
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="session-running-expired",
            name="approved-expired-task", steps=definition,
        )
        self.runtime.approve(
            actor_id="alice", task_id=task.task_id, session_id=session,
            expected_version=task.version,
        )
        self.store.claim_next(worker_id="expired-specialist")
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                (task.task_id,),
            )

        revoked = self.runtime.revoke_session_approvals(session)
        self.assertEqual(revoked, [])
        stored = self.store.get(task.task_id)
        self.assertEqual(stored.state, "running")
        self.assertEqual(stored.lease_owner, "expired-specialist")

    def test_revoked_session_cannot_approve_or_claim_new_tasks(self):
        session = "permanently-revoked-session"
        protected = [{
            "name": "review", "action": "emit", "argument": "bounded",
            "requires_approval": True,
        }]
        first = self.runtime.enqueue(
            actor_id="alice", idempotency_key="revoke-before-approve",
            name="protected-task", steps=protected,
        )
        self.runtime.revoke_session_approvals(session)
        with self.assertRaisesRegex(WorkflowTransitionError, "revoked session"):
            self.runtime.approve(
                actor_id="alice", task_id=first.task_id, session_id=session,
                expected_version=first.version,
            )
        second = self.runtime.enqueue(
            actor_id="alice", idempotency_key="revoke-prevents-claim",
            name="protected-task", steps=protected,
        )
        # A task approved before revocation is cancelled by the revocation scan;
        # a fresh task cannot be approved by reusing the revoked session.
        with self.assertRaisesRegex(WorkflowTransitionError, "revoked session"):
            self.runtime.approve(
                actor_id="alice", task_id=second.task_id, session_id=session,
                expected_version=second.version,
            )
        self.assertIsNone(self.store.claim_next(worker_id="revoked-session-worker"))
        self.assertEqual(self.store.get(second.task_id).state, "queued")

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

    def test_future_offset_lease_can_complete(self):
        task = self.create("future-offset-lease")
        claimed = self.claim(task)
        future = (datetime.now(timezone.utc) + timedelta(minutes=5)).astimezone(
            timezone(timedelta(hours=-5))
        )
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                (future.isoformat(), task.task_id),
            )
        completed = self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version, worker_id="worker-a", result={"ok": True},
        )
        self.assertEqual(completed.state, "succeeded")

    def test_expired_lease_cannot_complete(self):
        task = self.create()
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute("UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                       (task.task_id,))
        with self.assertRaises(WorkflowConflict):
            self.runtime.complete(actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, worker_id="worker-a", result={})

    def test_expired_lease_cannot_fail_task(self):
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
        # The persistence boundary repeats the lease check inside its write
        # transaction, closing the race between application preflight and CAS.
        with self.assertRaises(WorkflowConflict):
            self.store.transition_with_event(
                task.task_id, expected_version=claimed.version,
                to_state="failed", error_code="provider_error",
                event_kind="task.failed", actor_id="alice",
                event_payload={"state_version": claimed.version + 1},
                expected_lease_owner="worker-a",
            )
        unchanged = self.store.get(task.task_id)
        self.assertEqual(unchanged.state, "running")
        self.assertEqual(unchanged.version, claimed.version)
        self.assertEqual([event.kind for event in self.store.list_task_events(task.task_id)],
                         ["task.created"])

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
        retry_record = self.store.get(retried.task_id)
        self.assertIsNone(retry_record.approved_by)
        self.assertIsNone(retry_record.approved_at)
        self.assertIsNone(retry_record.approved_session_hash)
        self.assertEqual(retry_record.state, "queued")
        self.assertIsNone(self.store.claim_next(worker_id="worker-b"))

    def test_invalid_progress_payload_is_rejected(self):
        task = self.create()
        claimed = self.claim(task)
        with self.assertRaises(ValueError):
            self.runtime.record_progress(actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, message="x" * 1001)
        with self.assertRaises(ValueError):
            self.runtime.record_progress(actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, message="ok", percent=True)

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
        self.assertEqual(
            events[-1].payload["owner_hash"],
            self.store.owner_digest("alice"),
        )
        self.assertEqual(events[-1].payload["previous_worker_id"], "worker-a")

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


    def test_retry_lineage_is_bounded_to_three_generations(self):
        task = self.create("retry-lineage-root")
        current = task
        for generation in range(1, 4):
            claimed = self.store.claim_next(worker_id=f"retry-worker-{generation}")
            self.assertIsNotNone(claimed)
            failed = self.runtime.fail(
                actor_id="alice", task_id=claimed.run_id,
                expected_version=claimed.version,
                worker_id=f"retry-worker-{generation}",
                error_code="provider_error",
            )
            current = self.runtime.retry_failed(
                actor_id="alice", task_id=failed.task_id,
                expected_version=failed.version,
            )
            self.assertEqual(current.state, "queued")
        claimed = self.store.claim_next(worker_id="retry-worker-final")
        failed = self.runtime.fail(
            actor_id="alice", task_id=claimed.run_id,
            expected_version=claimed.version, worker_id="retry-worker-final",
            error_code="provider_error",
        )
        with self.assertRaisesRegex(WorkflowTransitionError, "retry_limit_exceeded"):
            self.runtime.retry_failed(
                actor_id="alice", task_id=failed.task_id,
                expected_version=failed.version,
            )

    def test_specialist_task_retry_requires_fresh_coordinator_dispatch(self):
        specialist = self.runtime.enqueue(
            actor_id="alice", idempotency_key="specialist-no-direct-retry",
            name="agent-translator-translation", steps=self.steps,
        )
        claimed = self.store.claim_next(worker_id="specialist-worker")
        failed = self.runtime.fail(
            actor_id="alice", task_id=specialist.task_id,
            expected_version=claimed.version, worker_id="specialist-worker",
            error_code="specialist_handler_failed",
        )
        with self.assertRaisesRegex(
            WorkflowTransitionError, "redispatched through the coordinator"
        ):
            self.runtime.retry_failed(
                actor_id="alice", task_id=failed.task_id,
                expected_version=failed.version,
            )


    def test_retry_fails_closed_when_creation_provenance_is_missing(self):
        task = self.create("retry-missing-provenance")
        claimed = self.store.claim_next(worker_id="missing-provenance-worker")
        failed = self.runtime.fail(
            actor_id="alice", task_id=task.task_id,
            expected_version=claimed.version,
            worker_id="missing-provenance-worker",
            error_code="provider_error",
        )
        with self.store._connect() as db:
            db.execute(
                "DELETE FROM task_events WHERE task_id=? AND kind='task.created'",
                (task.task_id,),
            )
        with self.assertRaisesRegex(
            WorkflowTransitionError, "creation evidence is missing"
        ):
            self.runtime.retry_failed(
                actor_id="alice", task_id=failed.task_id,
                expected_version=failed.version,
            )


if __name__ == "__main__":
    unittest.main()

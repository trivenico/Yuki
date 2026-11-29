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
                       "task:complete", "task:fail", "task:cancel", "task:retry", "task:list", "task:approve", "task:lease:renew", "task:claim"}
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: (actor == "alice" and action in self.grants) or (actor == "supervisor" and action == "task:recover"),
        )
        self.steps = [{"name": "review", "action": "emit", "argument": "inspect",
                       "requires_approval": False}]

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

    def test_evented_approval_expires_before_worker_claim(self):
        definition = [{
            "name": "protected", "action": "emit", "argument": "work",
            "requires_approval": True,
        }]
        task = self.runtime.enqueue(
            actor_id="alice", idempotency_key="evented-approval-expiry",
            name="protected-task", steps=definition,
        )
        approved = self.runtime.approve(
            actor_id="alice", task_id=task.task_id, session_id="session-expiry",
            expected_version=task.version,
        )
        self.assertIsNotNone(self.store.get(task.task_id).approved_expires_at)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET approved_expires_at=? WHERE run_id=?",
                ("2000-01-01T00:00:00+00:00", task.task_id),
            )
        self.assertIsNone(self.store.claim_next(worker_id="worker-expired"))
        self.assertEqual(
            [event.kind for event in self.store.list_task_events(task.task_id)],
            ["task.created", "task.approved"],
        )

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

    def test_expired_lease_cannot_fail(self):
        task = self.create()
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
                error_code="worker_failed",
            )





    def test_runtime_claim_returns_token_separate_from_task_record(self):
        task = self.create("runtime-claim-facade")
        claim = self.runtime.claim_next(actor_id="alice", worker_id="worker-facade")
        self.assertIsNotNone(claim)
        self.assertEqual(claim.task.task_id, task.task_id)
        self.assertFalse(hasattr(claim.task, "lease_token"))
        self.assertTrue(self.store.verify_lease_credential(
            task.task_id, worker_id="worker-facade",
            lease_generation=claim.task.lease_generation, lease_token=claim.lease_token,
        ))
        with self.assertRaises(PermissionError):
            self.runtime.claim_next(actor_id="supervisor", worker_id="worker-facade")


    def test_credential_backed_progress_and_artifact_require_current_lease(self):
        task = self.create("credential-event-fencing")
        claim = self.store.claim_next_with_credential(worker_id="worker-a")
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.record_progress(
                actor_id="alice", task_id=task.task_id,
                expected_version=claim.run.version, message="missing token",
            )
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.record_artifact(
                actor_id="alice", task_id=task.task_id,
                expected_version=claim.run.version, artifact_type="report",
                reference="artifact://stale",
                worker_id="worker-a", lease_generation=claim.run.lease_generation,
                lease_token="x" * len(claim.lease_token),
            )
        progress = self.runtime.record_progress(
            actor_id="alice", task_id=task.task_id,
            expected_version=claim.run.version, message="valid progress",
            worker_id="worker-a", lease_generation=claim.run.lease_generation,
            lease_token=claim.lease_token,
        )
        artifact = self.runtime.record_artifact(
            actor_id="alice", task_id=task.task_id,
            expected_version=progress.version, artifact_type="report",
            reference="artifact://valid", worker_id="worker-a",
            lease_generation=claim.run.lease_generation, lease_token=claim.lease_token,
        )
        self.assertEqual(artifact.version, progress.version + 1)
        events = self.runtime.events(actor_id="alice", task_id=task.task_id)
        self.assertEqual([e.kind for e in events[-2:]], ["task.progress", "task.artifact"])


    def test_runtime_renews_credential_backed_lease_without_changing_epoch(self):
        task = self.create("runtime-credential-renew")
        claim = self.store.claim_next_with_credential(worker_id="worker-a")
        renewed = self.runtime.renew_lease(
            actor_id="alice", task_id=task.task_id, worker_id="worker-a",
            expected_version=claim.run.version,
            lease_generation=claim.run.lease_generation, lease_token=claim.lease_token,
        )
        self.assertEqual(renewed.lease_generation, claim.run.lease_generation)
        self.assertTrue(self.store.verify_lease_credential(
            task.task_id, worker_id="worker-a",
            lease_generation=renewed.lease_generation, lease_token=claim.lease_token,
        ))


    def test_credential_backed_claim_requires_token_for_completion_and_failure(self):
        task = self.create("credential-backed-terminal")
        claim = self.store.claim_next_with_credential(worker_id="worker-a")
        self.assertEqual(claim.run.run_id, task.task_id)
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.complete(
                actor_id="alice", task_id=task.task_id,
                expected_version=claim.run.version, worker_id="worker-a", result={"ok": True},
            )
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.fail(
                actor_id="alice", task_id=task.task_id,
                expected_version=claim.run.version, worker_id="worker-a",
                error_code="worker_failed",
            )
        completed = self.runtime.complete(
            actor_id="alice", task_id=task.task_id,
            expected_version=claim.run.version, worker_id="worker-a",
            lease_generation=claim.run.lease_generation, lease_token=claim.lease_token,
            result={"ok": True},
        )
        self.assertEqual(completed.state, "succeeded")
        with self.store._connect() as db:
            row = db.execute(
                "SELECT lease_token_hash FROM workflow_runs WHERE run_id=?", (task.task_id,)
            ).fetchone()
        self.assertIsNone(row["lease_token_hash"])

    def test_wrong_credential_cannot_fail_credential_backed_claim(self):
        task = self.create("credential-backed-failure")
        claim = self.store.claim_next_with_credential(worker_id="worker-a")
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.fail(
                actor_id="alice", task_id=task.task_id,
                expected_version=claim.run.version, worker_id="worker-a",
                lease_generation=claim.run.lease_generation,
                lease_token="x" * len(claim.lease_token), error_code="worker_failed",
            )
        failed = self.runtime.fail(
            actor_id="alice", task_id=task.task_id,
            expected_version=claim.run.version, worker_id="worker-a",
            lease_generation=claim.run.lease_generation,
            lease_token=claim.lease_token, error_code="worker_failed",
        )
        self.assertEqual(failed.state, "failed")


    def test_running_task_cannot_be_cancelled_without_worker_stop_protocol(self):
        task = self.create("running-cancel-fenced")
        claim = self.runtime.claim_next(actor_id="alice", worker_id="worker-a")
        self.assertEqual(claim.task.task_id, task.task_id)
        with self.assertRaises(WorkflowTransitionError):
            self.runtime.cancel(
                actor_id="alice", task_id=task.task_id,
                expected_version=claim.task.version,
            )
        current = self.store.get(task.task_id)
        self.assertEqual(current.state, "running")
        self.assertEqual(current.lease_owner, "worker-a")
        self.assertTrue(self.store.verify_lease_credential(
            task.task_id, worker_id="worker-a",
            lease_generation=claim.task.lease_generation,
            lease_token=claim.lease_token,
        ))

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


    def test_store_requires_exact_lease_owner_for_terminal_transition(self):
        task = self.create("atomic-owner-guard")
        claimed = self.claim(task)
        with self.assertRaises(WorkflowTransitionError):
            self.store.transition_with_event(
                task.task_id, expected_version=claimed.version,
                to_state="succeeded", event_kind="task.completed",
                actor_id="alice", event_payload={"state_version": claimed.version + 1},
                result={"ok": True}, worker_id="worker-imposter",
            )

    def test_store_atomically_rejects_expired_lease_terminal_transition(self):
        task = self.create("atomic-expiry-guard")
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                (task.task_id,),
            )
        with self.assertRaises(WorkflowConflict):
            self.store.transition_with_event(
                task.task_id, expected_version=claimed.version,
                to_state="succeeded", event_kind="task.completed",
                actor_id="alice", event_payload={"state_version": claimed.version + 1},
                result={"ok": True}, worker_id="worker-a",
            )
        unchanged = self.store.get(task.task_id)
        self.assertEqual(unchanged.state, "running")
        self.assertEqual(unchanged.version, claimed.version)
        self.assertEqual(unchanged.lease_owner, "worker-a")

    def test_concurrent_retries_create_one_child_and_one_event(self):
        task = self.create("retry-concurrent")
        claimed = self.claim(task)
        failed = self.runtime.fail(actor_id="alice", task_id=task.task_id,
                                   expected_version=claimed.version, worker_id="worker-a",
                                   error_code="provider_error")
        barrier = __import__("threading").Barrier(6)
        results = []
        errors = []

        def retry():
            try:
                barrier.wait(timeout=3)
                results.append(self.runtime.retry_failed(
                    actor_id="alice", task_id=task.task_id,
                    expected_version=failed.version,
                ))
            except Exception as exc:
                errors.append(exc)

        threads = [__import__("threading").Thread(target=retry) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=5)
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 6)
        self.assertEqual(len({item.task_id for item in results}), 1)
        events = self.store.list_task_events(results[0].task_id)
        self.assertEqual([event.kind for event in events], ["task.created"])
        self.assertEqual(events[0].payload["retry_of"], task.task_id)

    def test_retry_rejects_idempotency_key_occupied_without_matching_provenance(self):
        task = self.create("retry-key-collision-source")
        claimed = self.claim(task)
        failed = self.runtime.fail(actor_id="alice", task_id=task.task_id,
                                   expected_version=claimed.version, worker_id="worker-a",
                                   error_code="provider_error")
        self.store.create(
            idempotency_key=f"retry:{task.task_id}:{failed.version}",
            workflow_name="test-task", definition=self.steps,
        )
        with self.assertRaises(WorkflowConflict):
            self.runtime.retry_failed(actor_id="alice", task_id=task.task_id,
                                      expected_version=failed.version)

    def test_retry_and_creation_event_roll_back_together(self):
        task = self.create("retry-atomic-audit")
        claimed = self.claim(task)
        failed = self.runtime.fail(actor_id="alice", task_id=task.task_id,
                                   expected_version=claimed.version, worker_id="worker-a",
                                   error_code="provider_error")
        with self.store._connect() as db:
            db.execute("""
                CREATE TRIGGER reject_retry_audit BEFORE INSERT ON task_events
                WHEN NEW.kind='task.created'
                AND NEW.payload_json LIKE '%\"retry_of\"%'
                BEGIN SELECT RAISE(ABORT, 'injected retry audit failure'); END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.runtime.retry_failed(actor_id="alice", task_id=task.task_id,
                                      expected_version=failed.version)
        with self.store._connect() as db:
            self.assertEqual(db.execute(
                "SELECT COUNT(*) FROM workflow_runs WHERE idempotency_key=?",
                (f"retry:{task.task_id}:{failed.version}",),
            ).fetchone()[0], 0)

if __name__ == "__main__":
    unittest.main()

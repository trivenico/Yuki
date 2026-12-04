"""Regression tests for the tenant-scoped SQLite workflow storage slice."""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path

from automation.task_ownership import TaskOwnerContext
from automation.tenant_workflow_store import TenantWorkflowRunStore
from automation.workflow_store import WorkflowConflict, WorkflowRunStore, WorkflowTransitionError


class TenantWorkflowRunStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = WorkflowRunStore(str(Path(self.temp.name) / "workflow.sqlite3"))
        self.tenant_store = TenantWorkflowRunStore(self.store)
        self.owner_a = TaskOwnerContext("tenant-a", "principal-a")
        self.owner_a2 = TaskOwnerContext("tenant-a", "principal-b")
        self.owner_b = TaskOwnerContext("tenant-b", "principal-a")
        self.definition = [{
            "name": "report",
            "action": "emit",
            "argument": "hello",
            "requires_approval": False,
        }]

    def tearDown(self):
        self.temp.cleanup()

    def create(self, owner, key="same-key", definition=None):
        return self.tenant_store.create(
            owner=owner,
            idempotency_key=key,
            workflow_name="report",
            definition=self.definition if definition is None else definition,
        )

    def test_existing_rows_are_legacy_unassigned_and_invisible(self):
        legacy = self.store.create(
            idempotency_key="legacy-key",
            workflow_name="legacy",
            definition=self.definition,
        )
        self.tenant_store = TenantWorkflowRunStore(self.store)
        self.assertIsNone(self.tenant_store.get(owner=self.owner_a, run_id=legacy.run_id))
        self.assertEqual(self.tenant_store.list(owner=self.owner_a), [])
        with self.store._connect() as db:
            row = db.execute(
                "SELECT ownership_status, tenant_id, owner_principal_id "
                "FROM workflow_runs WHERE run_id=?", (legacy.run_id,)
            ).fetchone()
        self.assertEqual(row["ownership_status"], "legacy_unassigned")
        self.assertIsNone(row["tenant_id"])
        self.assertIsNone(row["owner_principal_id"])

    def test_same_idempotency_key_is_independent_between_tenants(self):
        a = self.create(self.owner_a)
        b = self.create(self.owner_b)
        self.assertNotEqual(a.run.run_id, b.run.run_id)
        self.assertEqual(a.tenant_id, "tenant-a")
        self.assertEqual(b.tenant_id, "tenant-b")

    def test_same_tenant_same_key_and_digest_replays_same_run(self):
        first = self.create(self.owner_a)
        replay = self.create(self.owner_a)
        self.assertEqual(first.run.run_id, replay.run.run_id)

    def test_same_tenant_same_key_different_digest_conflicts(self):
        self.create(self.owner_a)
        changed = [{"name": "report", "action": "emit", "argument": "changed",
                    "requires_approval": False}]
        with self.assertRaises(WorkflowConflict):
            self.create(self.owner_a, definition=changed)

    def test_idempotency_replay_cannot_disclose_another_principals_task(self):
        self.create(self.owner_a)
        with self.assertRaises(PermissionError):
            self.create(self.owner_a2)

    def test_get_and_list_are_scoped_to_tenant_and_principal(self):
        a = self.create(self.owner_a)
        b = self.create(self.owner_b)
        self.assertEqual(
            self.tenant_store.get(owner=self.owner_a, run_id=a.run.run_id).run.run_id,
            a.run.run_id,
        )
        self.assertIsNone(
            self.tenant_store.get(owner=self.owner_a, run_id=b.run.run_id)
        )
        self.assertEqual(
            [item.run.run_id for item in self.tenant_store.list(owner=self.owner_a)],
            [a.run.run_id],
        )

    def test_event_reads_are_scoped_to_persisted_owner(self):
        created = self.create(self.owner_a)
        self.tenant_store.approve(
            owner=self.owner_a,
            run_id=created.run.run_id,
            actor_id="principal-a",
            session_id="session-a",
            expected_version=created.run.version,
        )
        own_events = self.tenant_store.events(
            owner=self.owner_a, run_id=created.run.run_id,
        )
        foreign_events = self.tenant_store.events(
            owner=self.owner_a2, run_id=created.run.run_id,
        )
        self.assertEqual(len(own_events), 1)
        self.assertEqual(own_events[0].kind, "task.approved")
        self.assertEqual(foreign_events, [])

    def test_claim_skips_more_than_one_hundred_unapproved_tasks(self):
        gated_definition = [{
            "name": "report", "action": "emit", "argument": "gated",
            "requires_approval": True,
        }]
        for index in range(105):
            self.create(
                self.owner_a, key=f"gated-{index}",
                definition=gated_definition,
            )
        eligible = self.create(
            self.owner_a, key="eligible-after-gated-prefix",
            definition=self.definition,
        )
        claimed = self.tenant_store.claim_next(
            owner=self.owner_a, worker_id="worker-a",
        )
        self.assertEqual(claimed.run.run_id, eligible.run.run_id)

    def test_worker_claim_is_scoped_to_exact_tenant_and_principal(self):
        created = self.create(self.owner_a)
        self.assertIsNone(
            self.tenant_store.claim_next(owner=self.owner_a2, worker_id="worker-b")
        )
        self.assertIsNone(
            self.tenant_store.claim_next(owner=self.owner_b, worker_id="worker-c")
        )
        claimed = self.tenant_store.claim_next(
            owner=self.owner_a, worker_id="worker-a", lease_seconds=30,
        )
        self.assertEqual(claimed.run.run_id, created.run.run_id)
        self.assertEqual(claimed.run.state, "running")
        self.assertEqual(claimed.run.lease_owner, "worker-a")
        self.assertEqual(claimed.run.attempts, 1)
        self.assertEqual(claimed.run.version, created.run.version + 1)
        self.assertIsNone(
            self.tenant_store.claim_next(owner=self.owner_a, worker_id="worker-a")
        )

    def test_parallel_workers_claim_only_their_own_tenant_tasks(self):
        task_a = self.create(self.owner_a, key="parallel-tenant-a")
        task_b = self.create(self.owner_b, key="parallel-tenant-b")
        rendezvous = threading.Barrier(2)
        claimed = {}
        errors = []

        def claim(label, owner):
            try:
                rendezvous.wait(timeout=5)
                claimed[label] = self.tenant_store.claim_next(
                    owner=owner, worker_id=f"worker-{label}", lease_seconds=30,
                )
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=claim, args=("a", self.owner_a)),
            threading.Thread(target=claim, args=("b", self.owner_b)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertEqual(claimed["a"].run.run_id, task_a.run.run_id)
        self.assertEqual(claimed["b"].run.run_id, task_b.run.run_id)
        self.assertEqual(claimed["a"].run.lease_owner, "worker-a")
        self.assertEqual(claimed["b"].run.lease_owner, "worker-b")
        self.assertIsNone(self.tenant_store.get(owner=self.owner_a, run_id=task_b.run.run_id))
        self.assertIsNone(self.tenant_store.get(owner=self.owner_b, run_id=task_a.run.run_id))

    def test_worker_claim_requires_session_bound_approval(self):
        gated_definition = [{
            "name": "report",
            "action": "emit",
            "argument": "sensitive",
            "requires_approval": True,
        }]
        created = self.create(self.owner_a, key="approval-gated", definition=gated_definition)
        self.assertIsNone(
            self.tenant_store.claim_next(owner=self.owner_a, worker_id="worker-a")
        )
        self.tenant_store.approve(
            owner=self.owner_a,
            run_id=created.run.run_id,
            actor_id="principal-a",
            session_id="session-a",
            expected_version=created.run.version,
        )
        claimed = self.tenant_store.claim_next(
            owner=self.owner_a, worker_id="worker-a",
        )
        self.assertEqual(claimed.run.state, "running")
        self.assertEqual(claimed.run.approved_session_hash, __import__("hashlib").sha256(
            b"session-a"
        ).hexdigest())

    def test_expired_lease_recovery_is_tenant_and_principal_scoped(self):
        a = self.create(self.owner_a, key="recover-a")
        b = self.create(self.owner_b, key="recover-b")
        claimed_a = self.tenant_store.claim_next(
            owner=self.owner_a, worker_id="worker-a",
        )
        claimed_b = self.tenant_store.claim_next(
            owner=self.owner_b, worker_id="worker-b",
        )
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                ("2000-01-01T00:00:00+00:00", a.run.run_id),
            )
        self.assertEqual(
            self.tenant_store.recover_expired(
                owner=self.owner_b, actor_id="recovery-b",
                authorize=lambda actor, action, task_id: True,
            ),
            [],
        )
        recovered = self.tenant_store.recover_expired(
            owner=self.owner_a, actor_id="recovery-a",
            authorize=lambda actor, action, task_id: True,
        )
        self.assertEqual(len(recovered), 1)
        self.assertEqual(recovered[0].run.run_id, a.run.run_id)
        self.assertEqual(recovered[0].run.state, "interrupted")
        self.assertEqual(recovered[0].run.error_code, "lease_expired")
        still_running = self.tenant_store.get(owner=self.owner_b, run_id=b.run.run_id)
        self.assertEqual(still_running.run.state, "running")
        events = self.tenant_store.events(owner=self.owner_a, run_id=a.run.run_id)
        self.assertEqual(events[-1].kind, "task.interrupted")
        self.assertFalse(events[-1].payload["automatic_replay"])

    def test_expired_lease_recovery_requires_task_scoped_host_authorization(self):
        created = self.create(self.owner_a, key="recovery-auth")
        self.tenant_store.claim_next(owner=self.owner_a, worker_id="worker-a")
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                ("2000-01-01T00:00:00+00:00", created.run.run_id),
            )
        with self.assertRaises(PermissionError):
            self.tenant_store.recover_expired(
                owner=self.owner_a,
                actor_id="untrusted-recovery-actor",
                authorize=lambda actor, action, task_id: False,
            )
        still_running = self.tenant_store.get(
            owner=self.owner_a, run_id=created.run.run_id,
        )
        self.assertEqual(still_running.run.state, "running")
        self.assertEqual(still_running.run.lease_owner, "worker-a")

    def test_worker_lease_renewal_and_finish_are_owner_fenced(self):
        created = self.create(self.owner_a)
        claimed = self.tenant_store.claim_next(
            owner=self.owner_a, worker_id="worker-a", lease_seconds=30,
        )
        with self.assertRaises(KeyError):
            self.tenant_store.renew_lease(
                owner=self.owner_b, run_id=created.run.run_id,
                worker_id="worker-a", expected_version=claimed.run.version,
            )
        with self.assertRaises(WorkflowTransitionError):
            self.tenant_store.renew_lease(
                owner=self.owner_a, run_id=created.run.run_id,
                worker_id="worker-b", expected_version=claimed.run.version,
            )
        renewed = self.tenant_store.renew_lease(
            owner=self.owner_a, run_id=created.run.run_id,
            worker_id="worker-a", expected_version=claimed.run.version,
            lease_seconds=45,
        )
        self.assertEqual(renewed.run.version, claimed.run.version + 1)
        with self.assertRaises(WorkflowTransitionError):
            self.tenant_store.finish(
                owner=self.owner_a, run_id=created.run.run_id,
                worker_id="worker-b", expected_version=renewed.run.version,
                state="succeeded", actor_id="worker-b", result={"ok": True},
            )
        finished = self.tenant_store.finish(
            owner=self.owner_a, run_id=created.run.run_id,
            worker_id="worker-a", expected_version=renewed.run.version,
            state="succeeded", actor_id="worker-a", result={"ok": True},
        )
        self.assertEqual(finished.run.state, "succeeded")
        self.assertIsNone(finished.run.lease_owner)
        self.assertEqual(finished.run.result, {"ok": True})
        events = self.tenant_store.events(owner=self.owner_a, run_id=created.run.run_id)
        self.assertEqual([event.kind for event in events], ["task.completed"])

    def test_tenant_approval_is_scoped_and_audited(self):
        created = self.create(self.owner_a)
        with self.assertRaises(KeyError):
            self.tenant_store.approve(
                owner=self.owner_a2,
                run_id=created.run.run_id,
                actor_id="principal-b",
                session_id="session-b",
                expected_version=created.run.version,
            )
        approved = self.tenant_store.approve(
            owner=self.owner_a,
            run_id=created.run.run_id,
            actor_id="principal-a",
            session_id="session-a",
            expected_version=created.run.version,
        )
        self.assertEqual(approved.run.approved_by, "principal-a")
        self.assertEqual(approved.run.version, created.run.version + 1)
        events = self.tenant_store.events(owner=self.owner_a, run_id=created.run.run_id)
        self.assertEqual([event.kind for event in events], ["task.approved"])

    def test_progress_event_requires_current_worker_lease(self):
        created = self.create(self.owner_a)
        with self.assertRaises(WorkflowTransitionError):
            self.tenant_store.append_event(
                owner=self.owner_a, run_id=created.run.run_id,
                kind="task.progress", actor_id="worker-a", worker_id="worker-a",
                payload={"message": "not claimed"}, expected_version=created.run.version,
            )
        claimed = self.tenant_store.claim_next(
            owner=self.owner_a, worker_id="worker-a",
        )
        event = self.tenant_store.append_event(
            owner=self.owner_a, run_id=created.run.run_id,
            kind="task.progress", actor_id="worker-a", worker_id="worker-a",
            payload={"message": "working"}, expected_version=claimed.run.version,
        )
        self.assertEqual(event.kind, "task.progress")
        with self.assertRaises(PermissionError):
            self.tenant_store.append_event(
                owner=self.owner_a, run_id=created.run.run_id,
                kind="task.artifact", actor_id="forged-actor", worker_id="worker-a",
                payload={"reference": "artifact"}, expected_version=claimed.run.version + 1,
            )

    def test_owner_cannot_impersonate_another_principal_for_approval_or_cancel(self):
        created = self.create(self.owner_a)
        with self.assertRaises(PermissionError):
            self.tenant_store.approve(
                owner=self.owner_a, run_id=created.run.run_id,
                actor_id="admin-impersonation", session_id="session",
                expected_version=created.run.version,
            )
        with self.assertRaises(PermissionError):
            self.tenant_store.cancel(
                owner=self.owner_a, run_id=created.run.run_id,
                actor_id="admin-impersonation", expected_version=created.run.version,
            )

    def test_tenant_cancel_is_scoped_and_audited(self):
        created = self.create(self.owner_a)
        with self.assertRaises(KeyError):
            self.tenant_store.cancel(
                owner=self.owner_b,
                run_id=created.run.run_id,
                actor_id="principal-a",
                expected_version=created.run.version,
            )
        cancelled = self.tenant_store.cancel(
            owner=self.owner_a,
            run_id=created.run.run_id,
            actor_id="principal-a",
            expected_version=created.run.version,
            reason="owner_requested",
        )
        self.assertEqual(cancelled.run.state, "cancelled")
        self.assertEqual(cancelled.run.version, created.run.version + 1)
        events = self.tenant_store.events(owner=self.owner_a, run_id=created.run.run_id)
        self.assertEqual([event.kind for event in events], ["task.cancelled"])
        self.assertEqual(events[0].payload["reason"], "owner_requested")

    def test_tenant_event_write_rejects_foreign_owner(self):
        created = self.create(self.owner_a)
        with self.assertRaises(KeyError):
            self.tenant_store.append_event(
                owner=self.owner_b,
                run_id=created.run.run_id,
                kind="task.progress",
                actor_id="foreign-worker",
                worker_id="foreign-worker",
                payload={"message": "no"},
                expected_version=created.run.version,
            )

    def test_ownership_is_immutable_at_sqlite_boundary(self):
        created = self.create(self.owner_a)
        with self.store._connect() as db:
            with self.assertRaises(Exception):
                db.execute(
                    "UPDATE workflow_runs SET tenant_id='tenant-b' WHERE run_id=?",
                    (created.run.run_id,),
                )

    def test_migration_is_idempotent(self):
        first = self.create(self.owner_a)
        self.tenant_store = TenantWorkflowRunStore(self.store)
        replay = self.create(self.owner_a)
        self.assertEqual(first.run.run_id, replay.run.run_id)

    def test_database_rejects_owned_insert_without_identity(self):
        with self.store._connect() as db:
            with self.assertRaises(Exception):
                db.execute("""
                    INSERT INTO workflow_runs (
                        run_id, idempotency_key, request_digest, workflow_name,
                        definition_json, state, created_at, updated_at,
                        ownership_status
                    ) VALUES (
                        'forged-owned-row', 'forged-key', 'digest', 'forged',
                        '[]', 'queued', '2026-01-01T00:00:00+00:00',
                        '2026-01-01T00:00:00+00:00', 'owned'
                    )
                """)

    def test_database_rejects_noncanonical_owned_identity(self):
        with self.store._connect() as db:
            with self.assertRaises(Exception):
                db.execute("""
                    INSERT INTO workflow_runs (
                        run_id, idempotency_key, request_digest, workflow_name,
                        definition_json, state, created_at, updated_at,
                        ownership_status, tenant_id, owner_principal_id
                    ) VALUES (
                        'whitespace-owned-row', 'whitespace-key', 'digest', 'forged',
                        '[]', 'queued', '2026-01-01T00:00:00+00:00',
                        '2026-01-01T00:00:00+00:00', 'owned', 'tenant-a', ' '
                    )
                """)

    def test_legacy_global_worker_cannot_claim_tenant_owned_task(self):
        created = self.create(self.owner_a)
        self.assertIsNone(self.store.claim_next(worker_id="legacy-worker"))
        self.assertIsNone(self.store.get(created.run.run_id))
        self.assertEqual(self.store.list_runs(), [])
        self.assertEqual(
            self.store.list_task_events(created.run.run_id), []
        )

    def test_legacy_global_mutations_cannot_touch_tenant_owned_task(self):
        created = self.create(self.owner_a)
        with self.assertRaises(KeyError):
            self.store.append_task_event(
                created.run.run_id,
                kind="task.progress",
                actor_id="legacy-worker",
                payload={"message": "must not write"},
                expected_version=created.run.version,
            )
        with self.assertRaises(KeyError):
            self.store.approve(
                created.run.run_id,
                actor_id="legacy-user",
                session_id="legacy-session",
                expected_version=created.run.version,
            )
        with self.assertRaises(KeyError):
            self.store.transition(
                created.run.run_id,
                expected_version=created.run.version,
                to_state="cancelled",
            )

    def test_invalid_owner_type_fails_closed(self):
        with self.assertRaises(TypeError):
            self.tenant_store.list(owner={"tenant_id": "tenant-a"}, limit=10)


    def test_concurrent_expired_lease_recovery_fences_stale_worker(self):
        created = self.create(self.owner_a, key="parallel-expired-recovery")
        claimed = self.tenant_store.claim_next(
            owner=self.owner_a, worker_id="worker-stale", lease_seconds=30,
        )
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                ("2000-01-01T00:00:00+00:00", created.run.run_id),
            )

        rendezvous = threading.Barrier(2)
        outcomes = []
        errors = []

        def recover(label):
            try:
                rendezvous.wait(timeout=5)
                result = self.tenant_store.recover_expired(
                    owner=self.owner_a,
                    actor_id=f"recovery-{label}",
                    authorize=lambda actor, action, task_id: (
                        action == "task:lease:recover"
                        and task_id == created.run.run_id
                    ),
                )
                outcomes.append(result)
            except Exception as exc:
                errors.append(exc)

        threads = [
            threading.Thread(target=recover, args=("a",)),
            threading.Thread(target=recover, args=("b",)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(errors, [])
        self.assertEqual(sum(len(batch) for batch in outcomes), 1)

        recovered = self.tenant_store.get(
            owner=self.owner_a, run_id=created.run.run_id,
        )
        self.assertEqual(recovered.run.state, "interrupted")
        self.assertIsNone(recovered.run.lease_owner)
        self.assertEqual(recovered.run.attempts, 1)

        # The worker holding the pre-recovery lease cannot commit a late result.
        with self.assertRaises((WorkflowConflict, WorkflowTransitionError)):
            self.tenant_store.finish(
                owner=self.owner_a,
                run_id=created.run.run_id,
                worker_id="worker-stale",
                expected_version=claimed.run.version,
                state="succeeded",
                actor_id="worker-stale",
                result={"output": "late result"},
            )
        after_stale_finish = self.tenant_store.get(
            owner=self.owner_a, run_id=created.run.run_id,
        )
        self.assertEqual(after_stale_finish.run.state, "interrupted")
        self.assertIsNone(after_stale_finish.run.result)


if __name__ == "__main__":
    unittest.main()


    def test_exact_expired_lease_recovery_only_mutates_requested_task(self):
        first = self.create(self.owner_a, key="exact-recover-first")
        second = self.create(self.owner_a, key="exact-recover-second")
        claimed_first = self.tenant_store.claim_next(owner=self.owner_a, worker_id="worker-first")
        claimed_second = self.tenant_store.claim_next(owner=self.owner_a, worker_id="worker-second")
        with self.store._connect() as db:
            for run_id in (first.run.run_id, second.run.run_id):
                db.execute(
                    "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                    ("2000-01-01T00:00:00+00:00", run_id),
                )
        authorized = []
        recovered = self.tenant_store.recover_expired_task(
            owner=self.owner_a,
            run_id=first.run.run_id,
            actor_id="recovery-service",
            expected_version=claimed_first.run.version,
            authorize=lambda actor, action, task_id: authorized.append((action, task_id)) or True,
        )
        self.assertEqual(recovered.run.run_id, first.run.run_id)
        self.assertEqual(recovered.run.state, "interrupted")
        self.assertEqual(
            authorized,
            [("task:lease:recover", first.run.run_id)],
        )
        still_running = self.tenant_store.get(owner=self.owner_a, run_id=second.run.run_id)
        self.assertEqual(still_running.run.state, "running")
        self.assertEqual(still_running.run.lease_owner, "worker-second")

    def test_exact_expired_lease_recovery_rejects_wrong_owner_and_denial(self):
        created = self.create(self.owner_a, key="exact-recover-denied")
        self.tenant_store.claim_next(owner=self.owner_a, worker_id="worker-a")
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                ("2000-01-01T00:00:00+00:00", created.run.run_id),
            )
        with self.assertRaises(KeyError):
            self.tenant_store.recover_expired_task(
                owner=self.owner_b, run_id=created.run.run_id,
                actor_id="recovery", expected_version=1, authorize=lambda *args: True,
            )
        with self.assertRaises(PermissionError):
            self.tenant_store.recover_expired_task(
                owner=self.owner_a, run_id=created.run.run_id,
                actor_id="recovery", expected_version=1, authorize=lambda *args: False,
            )
        still_running = self.tenant_store.get(owner=self.owner_a, run_id=created.run.run_id)
        self.assertEqual(still_running.run.state, "running")

    def test_exact_expired_lease_recovery_rejects_live_lease(self):
        created = self.create(self.owner_a, key="exact-recover-live")
        self.tenant_store.claim_next(owner=self.owner_a, worker_id="worker-a")
        with self.assertRaises(WorkflowConflict):
            self.tenant_store.recover_expired_task(
                owner=self.owner_a, run_id=created.run.run_id,
                actor_id="recovery", authorize=lambda *args: True,
            )


    def test_exact_expired_lease_recovery_rejects_stale_expected_version(self):
        created = self.create(self.owner_a, key="exact-recover-stale")
        claimed = self.tenant_store.claim_next(owner=self.owner_a, worker_id="worker-a")
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at=? WHERE run_id=?",
                ("2000-01-01T00:00:00+00:00", created.run.run_id),
            )
        with self.assertRaises(WorkflowConflict):
            self.tenant_store.recover_expired_task(
                owner=self.owner_a,
                run_id=created.run.run_id,
                actor_id="recovery",
                expected_version=claimed.run.version - 1,
                authorize=lambda *args: True,
            )
        still_running = self.tenant_store.get(owner=self.owner_a, run_id=created.run.run_id)
        self.assertEqual(still_running.run.state, "running")

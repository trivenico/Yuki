import sqlite3
import tempfile
import unittest
from pathlib import Path

from automation.agent_execution_spec import AgentExecutionSpec
from automation.mission_store import MissionStore, MissionConflict
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowConflict, WorkflowRunStore, WorkflowTransitionError


class TaskRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "tasks.sqlite3"))
        self.grants = {"task:create", "task:read", "task:progress", "task:artifact",
                       "task:complete", "task:fail", "task:cancel", "task:retry", "task:list", "task:approve", "task:claim"}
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

    def test_authenticated_owner_and_execution_spec_are_persisted_and_immutable(self):
        spec = AgentExecutionSpec(
            spec_id="coding-spec-v1", role="coder",
            instructions="Run approved coding checks",
            capabilities=("sandbox.execute",),
        )
        other_spec = AgentExecutionSpec(
            spec_id="different-spec", role="coder",
            instructions="Alternative registered coding spec",
            capabilities=("sandbox.execute",),
        )
        registry = {spec.spec_id: spec, other_spec.spec_id: other_spec}
        trusted_runtime = TaskRuntime(
            self.store, authorize=lambda actor, action, task: actor == "alice" and action in self.grants,
            execution_spec_resolver=registry.get,
        )
        task = trusted_runtime.enqueue(
            actor_id="alice", idempotency_key="identity-bound",
            name="coding-task", steps=self.steps,
            agent_execution_spec_id="coding-spec-v1",
        )
        self.assertEqual(task.owner_id, "alice")
        self.assertEqual(task.agent_execution_spec_id, "coding-spec-v1")
        self.assertEqual(len(task.agent_execution_spec_sha256), 64)
        approved = trusted_runtime.approve(
            actor_id="alice", task_id=task.task_id,
            session_id="owner-session-identity-bound", expected_version=task.version,
        )
        claimed = trusted_runtime.claim_next_executable(
            actor_id="alice", worker_id="alice", lease_seconds=45,
        )
        self.assertEqual(claimed.task_id, task.task_id)
        self.assertEqual(claimed.owner_id, "alice")
        self.assertEqual(claimed.agent_execution_spec_id, "coding-spec-v1")
        self.assertEqual(claimed.agent_execution_spec_sha256, task.agent_execution_spec_sha256)
        loaded = trusted_runtime.get(actor_id="alice", task_id=task.task_id)
        self.assertEqual(loaded.owner_id, "alice")
        self.assertEqual(loaded.agent_execution_spec_id, "coding-spec-v1")
        self.assertEqual(loaded.agent_execution_spec_sha256, task.agent_execution_spec_sha256)
        with self.assertRaises(WorkflowConflict):
            trusted_runtime.enqueue(
                actor_id="alice", idempotency_key="identity-bound",
                name="coding-task", steps=self.steps,
                agent_execution_spec_id="different-spec",
            )
        with self.assertRaises(PermissionError):
            self.runtime.enqueue(
                actor_id="alice", idempotency_key="unregistered-spec",
                name="coding-task", steps=self.steps,
                agent_execution_spec_id="coding-spec-v1",
            )
    def _mission_executable_fixture(self, *, required=("sandbox.execute",), spec_caps=("sandbox.execute",)):
        spec = AgentExecutionSpec(
            spec_id="mission-coder-v1", role="coder",
            instructions="Execute the approved coding task in the gate-first sandbox",
            capabilities=tuple(spec_caps), approval_policy="not_requested",
        )
        registry = {spec.spec_id: spec}
        owner_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "alice" and action in self.grants,
            execution_spec_resolver=registry.get,
        )
        missions = MissionStore(
            self.store,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "mission:create", "mission:task:link", "mission:task:claim",
            },
        )
        missions.create(
            mission_id="mission-exec-1", plan_id="plan-exec-1", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "implement", "executor_agent_id": "coder",
                "dependencies": [], "acceptance_criteria": ["approved change"],
                "required_capabilities": list(required),
            }]},
        )
        task = owner_runtime.enqueue(
            actor_id="alice", idempotency_key="mission-exec-task",
            name="agent-coder-implement",
            steps=[{"name": "execute", "action": "emit", "argument": "approved"}],
            agent_execution_spec_id=spec.spec_id,
        )
        task = owner_runtime.approve(
            actor_id="alice", task_id=task.task_id, session_id="mission-exec-session",
            expected_version=task.version,
        )
        missions.link_task(
            mission_id="mission-exec-1", owner_id="alice",
            subtask_id="implement", task_id=task.task_id,
        )
        worker_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, resource: actor == "gate-worker" and action == "task:claim",
            execution_spec_resolver=registry.get,
        )
        return missions, worker_runtime, task, spec

    def test_mission_executable_claim_validates_exact_assignment_and_spec(self):
        missions, runtime, task, spec = self._mission_executable_fixture()
        claimed = runtime.claim_mission_executable_task(
            missions=missions, actor_id="gate-worker", owner_id="alice",
            mission_id="mission-exec-1", subtask_id="implement",
            specialist_id="coder", task_id=task.task_id,
            worker_id="gate-worker",
        )
        self.assertEqual(claimed.task_id, task.task_id)
        self.assertEqual(claimed.state, "running")
        self.assertEqual(claimed.lease_owner, "gate-worker")
        self.assertEqual(claimed.agent_execution_spec_id, spec.spec_id)
        with self.assertRaises(MissionConflict):
            runtime.claim_mission_executable_task(
                missions=missions, actor_id="gate-worker", owner_id="alice",
                mission_id="mission-exec-1", subtask_id="implement",
                specialist_id="coder", task_id=task.task_id,
                worker_id="gate-worker",
            )

    def test_mission_executable_claim_fails_closed_on_capability_gap(self):
        missions, runtime, task, _ = self._mission_executable_fixture(
            required=("sandbox.execute", "workspace.write"),
            spec_caps=("sandbox.execute",),
        )
        with self.assertRaises(MissionConflict):
            runtime.claim_mission_executable_task(
                missions=missions, actor_id="gate-worker", owner_id="alice",
                mission_id="mission-exec-1", subtask_id="implement",
                specialist_id="coder", task_id=task.task_id,
                worker_id="gate-worker",
            )
        self.assertEqual(self.store.get(task.task_id).state, "queued")

    def test_mission_executable_claim_rejects_wrong_specialist_and_owner(self):
        missions, runtime, task, _ = self._mission_executable_fixture()
        with self.assertRaises(MissionConflict):
            runtime.claim_mission_executable_task(
                missions=missions, actor_id="gate-worker", owner_id="alice",
                mission_id="mission-exec-1", subtask_id="implement",
                specialist_id="reviewer", task_id=task.task_id,
                worker_id="gate-worker",
            )
        with self.assertRaises(PermissionError):
            runtime.claim_mission_executable_task(
                missions=missions, actor_id="gate-worker", owner_id="mallory",
                mission_id="mission-exec-1", subtask_id="implement",
                specialist_id="coder", task_id=task.task_id,
                worker_id="gate-worker",
            )
        self.assertEqual(self.store.get(task.task_id).state, "queued")

    def test_executable_claim_skips_generic_workflows_and_requires_authorization(self):
        generic = self.runtime.enqueue(
            actor_id="alice", idempotency_key="generic-before-coder",
            name="generic", steps=self.steps,
        )
        spec = AgentExecutionSpec(
            spec_id="worker-coder-v1", role="coder",
            instructions="Execute the approved coding task",
            capabilities=("sandbox.execute",),
        )
        registry_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: (
                actor == "alice" and action in self.grants
            ) or (
                actor == "worker-a" and action == "task:claim"
            ),
            execution_spec_resolver={spec.spec_id: spec}.get,
        )
        executable = registry_runtime.enqueue(
            actor_id="alice", idempotency_key="registered-coder-task",
            name="coding", steps=self.steps,
            agent_execution_spec_id=spec.spec_id,
        )
        executable = registry_runtime.approve(
            actor_id="alice", task_id=executable.task_id,
            session_id="owner-session-1", expected_version=executable.version,
        )
        claimed = registry_runtime.claim_next_executable(
            actor_id="worker-a", worker_id="worker-a", lease_seconds=45,
        )
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.task_id, executable.task_id)
        self.assertEqual(claimed.owner_id, "alice")
        self.assertEqual(claimed.agent_execution_spec_id, spec.spec_id)
        self.assertEqual(self.store.get(generic.task_id).state, "queued")

        denied_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: False,
        )
        with self.assertRaises(PermissionError):
            denied_runtime.claim_next_executable(
                actor_id="worker-a", worker_id="worker-a",
            )
        self.assertEqual(self.store.get(generic.task_id).state, "queued")

    def test_generic_worker_cannot_claim_execution_spec_bound_task(self):
        spec = AgentExecutionSpec(
            spec_id="coder-isolated-v1", role="coder",
            instructions="Execute only through gate-first worker",
            capabilities=("sandbox.execute",),
        )
        registry_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: (
                actor == "alice" and action in self.grants
            ),
            execution_spec_resolver={spec.spec_id: spec}.get,
        )
        executable = registry_runtime.enqueue(
            actor_id="alice", idempotency_key="isolated-executable",
            name="coding", steps=self.steps,
            agent_execution_spec_id=spec.spec_id,
        )
        generic = self.runtime.enqueue(
            actor_id="alice", idempotency_key="ordinary-generic",
            name="ordinary", steps=self.steps,
        )
        claimed = self.store.claim_next(worker_id="legacy-specialist")
        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.run_id, generic.task_id)
        self.assertEqual(self.store.get(executable.task_id).state, "queued")

        # A generic worker must not drain the executable queue when no
        # ordinary workflow is waiting.
        self.assertIsNone(self.store.claim_next(worker_id="legacy-specialist"))
        self.assertEqual(self.store.get(executable.task_id).state, "queued")

    def test_generic_claim_requires_explicit_worker_authorization(self):
        task = self.create()
        denied = TaskRuntime(self.store, authorize=lambda actor, action, task_id: False)
        with self.assertRaises(PermissionError):
            denied.claim_next(actor_id="untrusted-worker", worker_id="worker-a")
        self.assertEqual(self.store.get(task.task_id).state, "queued")
        claimed = self.runtime.claim_next(actor_id="alice", worker_id="worker-a")
        self.assertEqual(claimed.task_id, task.task_id)
        self.assertEqual(claimed.state, "running")

    def test_generic_claim_rejects_nul_byte_in_worker_id(self):
        task = self.create("nul-worker-id")
        with self.assertRaises(ValueError):
            self.runtime.claim_next(actor_id="alice", worker_id="worker\x00bad")
        self.assertEqual(self.store.get(task.task_id).state, "queued")

    def test_executable_claim_requires_worker_identity_to_match_actor(self):
        spec = AgentExecutionSpec(
            spec_id="coder-claim-identity-v1", role="coder",
            instructions="Execute only through gate-first worker",
            capabilities=("sandbox.execute",), approval_policy="not_requested",
        )
        registry = {spec.spec_id: spec}
        runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task_id: (
                (actor == "alice" and action == "task:create")
                or (actor == "worker-a" and action == "task:claim")
            ),
            execution_spec_resolver=registry.get,
        )
        task = runtime.enqueue(
            actor_id="alice", idempotency_key="claim-identity-bound",
            name="coding", steps=self.steps, agent_execution_spec_id=spec.spec_id,
        )
        with self.assertRaises(PermissionError):
            runtime.claim_next_executable(
                actor_id="worker-a", worker_id="different-worker",
            )
        self.assertEqual(self.store.get(task.task_id).state, "queued")
        claimed = runtime.claim_next_executable(
            actor_id="worker-a", worker_id="worker-a",
        )
        self.assertEqual(claimed.task_id, task.task_id)
        self.assertEqual(claimed.lease_owner, "worker-a")

    def test_executable_claim_rejects_registry_spec_drift(self):
        original = AgentExecutionSpec(
            spec_id="coder-drift-v1", role="coder",
            instructions="Original approved coding instructions",
            capabilities=("sandbox.execute",),
        )
        changed = AgentExecutionSpec(
            spec_id="coder-drift-v1", role="coder",
            instructions="Changed instructions under the same ID",
            capabilities=("sandbox.execute",),
        )
        registry = {original.spec_id: original}
        runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: (
                actor == "alice" and action in self.grants
            ) or (
                actor == "worker-a" and action == "task:claim"
            ),
            execution_spec_resolver=registry.get,
        )
        task = runtime.enqueue(
            actor_id="alice", idempotency_key="registry-drift",
            name="coding", steps=self.steps,
            agent_execution_spec_id=original.spec_id,
        )
        registry[original.spec_id] = changed
        claimed = runtime.claim_next_executable(
            actor_id="worker-a", worker_id="worker-a",
        )
        self.assertIsNone(claimed)
        self.assertEqual(self.store.get(task.task_id).state, "queued")

    def test_executable_claim_rejects_unimplemented_per_action_approval(self):
        spec = AgentExecutionSpec(
            spec_id="coder-per-action-v1", role="coder",
            instructions="Execute actions only after approval",
            capabilities=("sandbox.execute",),
            approval_policy="per_action",
        )
        runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: (
                actor == "alice" and action in self.grants
            ) or (
                actor == "worker-a" and action == "task:claim"
            ),
            execution_spec_resolver={spec.spec_id: spec}.get,
        )
        task = runtime.enqueue(
            actor_id="alice", idempotency_key="per-action-policy",
            name="coding", steps=self.steps,
            agent_execution_spec_id=spec.spec_id,
        )
        claimed = runtime.claim_next_executable(
            actor_id="worker-a", worker_id="worker-a",
        )
        self.assertIsNone(claimed)
        self.assertEqual(self.store.get(task.task_id).state, "queued")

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

    def test_malformed_or_naive_lease_cannot_complete_task(self):
        for index, expiry in enumerate(("not-a-timestamp", "2999-01-01T00:00:00")):
            task = self.create(f"invalid-complete-lease-{index}")
            claimed = self.claim(task)
            with self.store._connect() as db:
                db.execute(
                    "UPDATE workflow_runs SET lease_expires_at = ? WHERE run_id = ?",
                    (expiry, task.task_id),
                )
            with self.assertRaises(WorkflowConflict):
                self.runtime.complete(
                    actor_id="alice", task_id=task.task_id,
                    expected_version=claimed.version, worker_id="worker-a", result={},
                )
            self.assertEqual(self.store.get(task.task_id).state, "running")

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


    def test_expired_worker_lease_cannot_fail_task(self):
        task = self.create("expired-fail-lease")
        claimed = self.claim(task)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at = ? WHERE run_id = ?",
                ("2000-01-01T00:00:00+00:00", task.task_id),
            )
        with self.assertRaises(WorkflowConflict):
            self.runtime.fail(
                actor_id="alice", task_id=task.task_id,
                expected_version=claimed.version, worker_id="worker-a",
                error_code="provider_error",
            )
        self.assertEqual(self.store.get(task.task_id).state, "running")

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


if __name__ == "__main__":
    unittest.main()

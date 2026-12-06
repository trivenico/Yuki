import hashlib
import tempfile
import unittest
from pathlib import Path

from automation.agent_execution_spec import AgentExecutionSpec
from automation.mission_store import MissionStore
from automation.mission_execution_reconciler import MissionExecutionReconciler
from automation.mission_gate_first_worker_supervisor import MissionGateFirstWorkerSupervisor
from automation.gate_first_mission_composition import build_gate_first_mission_supervisor
from automation.gate_first_coding_worker import (ExecutionEvidenceRecovery, GateFirstCodingWorker, GateFirstCodingWorkerError, ReviewEvidencePersister)
from automation.review_evidence_store import ReviewEvidenceStore
from automation.execution_evidence_stager import ExecutionEvidenceStager
from automation.gate_first_worker_authorization import GateFirstWorkerAuthorizer
from automation.gate_first_recovery_scheduler import GateFirstAuthenticatedRecoveryScheduler
from automation.gate_first_recovery_supervisor import GateFirstCodingRecoverySupervisor
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.sandbox_executor import SandboxExecutionProfile, SandboxExecutionResult
from core.sandbox_policy import SandboxPolicy


class FakeGateExecutor:
    def __init__(self, *, fail=False):
        self.fail = fail

    def execute(self, *, task, worker_id, execution_spec, profile,
                cancellation_check, lifecycle_callback):
        self.assertions = (task.task_id, worker_id, execution_spec.spec_id, profile.spec_id)
        if cancellation_check():
            raise AssertionError("task unexpectedly cancelled")
        container_id = "a" * 64
        lifecycle_callback("task.sandbox.started", container_id, None)
        if self.fail:
            lifecycle_callback("task.sandbox.failed", container_id, None)
            raise RuntimeError("simulated executor failure")
        result = SandboxExecutionResult(
            exit_code=0, stdout=b"created patch", stderr=b"",
            duration_seconds=0.25, timed_out=False,
            output_truncated=False, container_id=container_id,
        )
        lifecycle_callback("task.sandbox.completed", container_id, result)
        return result


class GateFirstCodingWorkerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "worker.sqlite3"))
        self.spec = AgentExecutionSpec(
            spec_id="coding-worker-v1", role="coder",
            instructions="Implement only the approved change",
            capabilities=("sandbox.execute",),
            approval_policy="not_requested",
        )
        self.registry = {self.spec.spec_id: self.spec}
        self.mission_task_id = None
        self.owner_runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "alice" and action in {"task:create", "task:approve", "task:read"},
            execution_spec_resolver=self.registry.get,
        )
        self.authorizer = GateFirstWorkerAuthorizer(self.store, service_actor_id="gate-worker")
        self.runtime = TaskRuntime(
            self.store, authorize=self.authorizer,
            execution_spec_resolver=self.registry.get,
        )
        self.task = self.owner_runtime.enqueue(
            actor_id="alice", idempotency_key="gate-worker-success",
            name="approved-coding-task",
            steps=[{"name": "execute", "action": "emit", "argument": "approved"}],
            agent_execution_spec_id=self.spec.spec_id,
        )
        self.task = self.owner_runtime.approve(
            actor_id="alice", task_id=self.task.task_id, session_id="test-session",
            expected_version=self.task.version,
        )
        self.evidence_store = ReviewEvidenceStore(
            str(Path(self.tmp.name) / "evidence.sqlite3"),
            authorize=lambda actor, action, resource: (
                actor == "alice" and (
                    (action == "agent:evidence:write" and resource in {self.task.task_id, self.mission_task_id})
                    or (action == "agent:evidence:read" and resource == "approved-review-1")
                )
            ),
            task_state=lambda actor, task_id: (
                self.store.get(task_id).state
                if actor == "alice" and self.store.get(task_id).owner_id == actor
                else "unavailable"
            ),
            review_allows_evidence=lambda actor, review, ref, digest: (
                actor == "alice" and review == "approved-review-1"
            ),
            audit=lambda event: None,
        )
        self.evidence_persister = ReviewEvidencePersister(self.evidence_store)
        self.evidence_stager = ExecutionEvidenceStager(
            self.store,
            authorize=lambda actor, action, task: (
                actor == "alice" and task in {self.task.task_id, self.mission_task_id}
                and action in {"agent:evidence:stage", "agent:evidence:recover"}
            ),
            task_state=lambda actor, task: (
                self.store.get(task).state
                if actor == "alice" and self.store.get(task).owner_id == actor
                else "unavailable"
            ),
        )

    def _profile(self, spec, digest):
        self.assertEqual(spec.spec_id, self.spec.spec_id)
        self.assertEqual(len(digest), 64)
        return SandboxExecutionProfile(
            spec_id=spec.spec_id,
            image="example.test/yuki@sha256:" + "b" * 64,
            policy=SandboxPolicy(timeout_seconds=600),
            command=("python", "-m", "yuki_coder"),
            workspace_resolver=lambda task: "/workspace",
        )

    def test_claim_execute_persist_evidence_and_complete(self):
        executor = FakeGateExecutor()
        worker = GateFirstCodingWorker(
            runtime=self.runtime, actor_id="gate-worker", executor=executor,
            profile_resolver=self._profile, evidence_persister=self.evidence_persister,
            evidence_stager=self.evidence_stager,
            lease_seconds=90, renew_before_seconds=30,
        )
        completed = worker.run_once()
        self.assertEqual(completed.state, "succeeded")
        self.assertEqual(completed.result["status"], "succeeded")
        events = self.runtime.events(actor_id="gate-worker", task_id=self.task.task_id)
        kinds = [event.kind for event in events]
        self.assertIn("task.sandbox.started", kinds)
        self.assertIn("task.sandbox.completed", kinds)
        self.assertIn("task.evidence.registered", kinds)
        evidence_event = next(event for event in events if event.kind == "task.evidence.registered")
        evidence_bytes = b"stdout:" + bytes([10]) + b"created patch" + bytes([10]) + b"stderr:" + bytes([10])
        resolved = self.evidence_store.resolve_for_review(
            actor_id="alice", review_id="approved-review-1",
            evidence_ref=evidence_event.payload["reference"],
            expected_sha256=evidence_event.payload["sha256"],
        )
        self.assertEqual(resolved.content, evidence_bytes)
        self.assertEqual(evidence_event.payload["sha256"], hashlib.sha256(evidence_bytes).hexdigest())
        self.assertEqual(evidence_event.payload["size_bytes"], len(evidence_bytes))
        self.assertIsNone(worker.run_once())

    def test_mission_claimed_task_runs_through_gate_first_lifecycle(self):
        mission_task = self.owner_runtime.enqueue(
            actor_id="alice", idempotency_key="mission-gate-worker-task",
            name="agent-coder-implement",
            steps=[{"name": "execute", "action": "emit", "argument": "approved"}],
            agent_execution_spec_id=self.spec.spec_id,
        )
        mission_task = self.owner_runtime.approve(
            actor_id="alice", task_id=mission_task.task_id,
            session_id="mission-gate-worker-session", expected_version=mission_task.version,
        )
        self.mission_task_id = mission_task.task_id
        missions = MissionStore(
            self.store,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "mission:create", "mission:task:link", "mission:task:claim",
            },
        )
        missions.create(
            mission_id="gate-worker-mission", plan_id="gate-worker-plan",
            owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "implement", "executor_agent_id": "coder",
                "dependencies": [], "acceptance_criteria": ["patch is produced"],
                "required_capabilities": ["sandbox.execute"],
            }]},
        )
        missions.link_task(
            mission_id="gate-worker-mission", owner_id="alice",
            subtask_id="implement", task_id=mission_task.task_id,
        )
        worker = GateFirstCodingWorker(
            runtime=self.runtime, actor_id="gate-worker", executor=FakeGateExecutor(),
            profile_resolver=self._profile, evidence_persister=self.evidence_persister,
            evidence_stager=self.evidence_stager,
            lease_seconds=90, renew_before_seconds=30,
        )
        completed = worker.run_mission_once(
            missions=missions, owner_id="alice", mission_id="gate-worker-mission",
            subtask_id="implement", specialist_id="coder", task_id=mission_task.task_id,
        )
        self.assertEqual(completed.task_id, mission_task.task_id)
        self.assertEqual(completed.state, "succeeded")
        events = self.runtime.events(actor_id="gate-worker", task_id=mission_task.task_id)
        self.assertIn("task.evidence.registered", [event.kind for event in events])

    def test_gate_first_mission_supervisor_executes_and_reconciles_exact_assignment(self):
        task = self.owner_runtime.enqueue(
            actor_id="alice", idempotency_key="supervised-gate-first-task",
            name="agent-coder-implement",
            steps=[{"name": "execute", "action": "emit", "argument": "approved"}],
            agent_execution_spec_id=self.spec.spec_id,
        )
        task = self.owner_runtime.approve(
            actor_id="alice", task_id=task.task_id,
            session_id="supervised-gate-first-session", expected_version=task.version,
        )
        self.mission_task_id = task.task_id
        missions = MissionStore(
            self.store,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "mission:create", "mission:read", "mission:task:link",
                "mission:task:claim", "mission:task:complete",
            },
        )
        missions.create(
            mission_id="supervised-gate-first", plan_id="supervised-gate-first-plan",
            owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "implement", "executor_agent_id": "coder",
                "dependencies": [], "acceptance_criteria": ["patch is produced"],
                "required_capabilities": ["sandbox.execute"],
            }]},
        )
        missions.link_task(
            mission_id="supervised-gate-first", owner_id="alice",
            subtask_id="implement", task_id=task.task_id,
        )
        worker = GateFirstCodingWorker(
            runtime=self.runtime, actor_id="gate-worker", executor=FakeGateExecutor(),
            profile_resolver=self._profile, evidence_persister=self.evidence_persister,
            evidence_stager=self.evidence_stager,
        )
        mismatched_reconciler = MissionExecutionReconciler(
            missions, self.runtime,
            authorize_reconciliation=lambda owner, mission: owner == "alice",
            resolve_task_actor=lambda owner, mission, subtask, task_id, specialist: "other-worker",
        )
        mismatched = MissionGateFirstWorkerSupervisor(
            missions, {"coder": worker}, mismatched_reconciler,
            authorize_supervision=lambda owner, mission: owner == "alice",
        ).run_cycle(owner_id="alice", mission_id="supervised-gate-first", max_tasks=1)
        self.assertEqual(mismatched["counts"]["attempted"], 0)
        self.assertEqual(mismatched["counts"]["rejected"], 1)
        self.assertEqual(self.store.get(task.task_id).state, "queued")

        supervisor = build_gate_first_mission_supervisor(
            missions=missions, workers={"coder": worker},
            evidence_stager=self.evidence_stager,
            authorize_supervision=lambda owner, mission: owner == "alice",
            authorize_reconciliation=lambda owner, mission: owner == "alice",
        )
        report = supervisor.run_cycle(
            owner_id="alice", mission_id="supervised-gate-first", max_tasks=1,
        )
        self.assertEqual(report["counts"]["attempted"], 1)
        self.assertEqual(report["counts"]["succeeded"], 1)
        self.assertEqual(report["counts"]["reconciled"], 1)
        self.assertEqual(report["dispatches"], 0)
        self.assertEqual(
            missions.list_subtasks(
                mission_id="supervised-gate-first", owner_id="alice",
            )[0]["state"],
            "succeeded",
        )

    def test_staged_output_survives_evidence_persistence_failure(self):
        stager = ExecutionEvidenceStager(
            self.store,
            authorize=lambda actor, action, task: (
                (actor == "alice" and task == self.task.task_id
                 and action in {"agent:evidence:stage", "agent:evidence:recover"})
                or (actor in {"alice", "bob"} and task == ""
                    and action == "agent:evidence:recover:list")
            ),
            task_state=lambda actor, task: (
                self.store.get(task).state
                if actor == "alice" and self.store.get(task) is not None
                and self.store.get(task).owner_id == actor
                else "unavailable"
            ),
        )

        def unavailable_persister(task, result):
            raise RuntimeError("simulated evidence vault outage")

        worker = GateFirstCodingWorker(
            runtime=self.runtime, actor_id="gate-worker", executor=FakeGateExecutor(),
            profile_resolver=self._profile, evidence_persister=unavailable_persister,
            evidence_stager=stager,
        )
        with self.assertRaises(GateFirstCodingWorkerError):
            worker.run_once()
        self.assertEqual(self.store.get(self.task.task_id).state, "succeeded")
        staged = stager.get_for_succeeded_task(
            actor_id="alice", task_id=self.task.task_id,
        )
        expected = b"stdout:" + bytes([10]) + b"created patch" + bytes([10]) + b"stderr:" + bytes([10])
        self.assertEqual(staged.content, expected)
        self.assertEqual(staged.sha256, hashlib.sha256(expected).hexdigest())

        recovery = ExecutionEvidenceRecovery(
            runtime=self.runtime, actor_id="gate-worker",
            evidence_stager=stager, evidence_persister=self.evidence_persister,
        )
        supervisor = GateFirstCodingRecoverySupervisor(
            evidence_stager=stager, recovery=recovery,
        )
        authenticated_alice = object()
        authenticated_bob = object()
        scheduler = GateFirstAuthenticatedRecoveryScheduler(
            supervisor=supervisor,
            resolve_owner=lambda principal: (
                "alice" if principal is authenticated_alice
                else "bob" if principal is authenticated_bob
                else None
            ),
        )
        report = scheduler.run_cycle(principal=authenticated_alice)
        self.assertEqual(report.recovered_task_ids, (self.task.task_id,))
        self.assertEqual(report.failed_task_ids, ())
        recovered_task = self.runtime.get(
            actor_id="gate-worker", task_id=self.task.task_id,
        )
        self.assertEqual(recovered_task.state, "succeeded")
        # A different authenticated tenant sees no recoverable work, and a
        # direct attempt with a known foreign task ID is rejected by recovery.
        foreign_report = scheduler.run_cycle(principal=authenticated_bob)
        self.assertTrue(foreign_report.idle)
        with self.assertRaises(GateFirstCodingWorkerError):
            recovery.recover(owner_id="bob", task_id=self.task.task_id)
        evidence_events = [
            event for event in self.runtime.events(
                actor_id="gate-worker", task_id=self.task.task_id,
            ) if event.kind == "task.evidence.registered"
        ]
        self.assertEqual(len(evidence_events), 1)
        receipt = evidence_events[0].payload
        resolved = self.evidence_store.resolve_for_review(
            actor_id="alice", review_id="approved-review-1",
            evidence_ref=receipt["reference"], expected_sha256=receipt["sha256"],
        )
        self.assertEqual(resolved.content, expected)
        replayed = recovery.recover(owner_id="alice", task_id=self.task.task_id)
        self.assertEqual(replayed.version, recovered_task.version)
        self.assertEqual(
            len([event for event in self.runtime.events(
                actor_id="gate-worker", task_id=self.task.task_id,
            ) if event.kind == "task.evidence.registered"]),
            1,
        )

    def test_evidence_receipt_must_bind_to_exact_source_task(self):
        worker = GateFirstCodingWorker(
            runtime=self.runtime, actor_id="gate-worker", executor=FakeGateExecutor(),
            profile_resolver=self._profile,
            evidence_stager=self.evidence_stager,
            evidence_persister=lambda task, result: {
                "reference": "a" * 48, "source_task_id": "another-owner-task",
                "sha256": "b" * 64, "media_type": "text/plain",
                "size_bytes": 10,
            },
        )
        with self.assertRaises(GateFirstCodingWorkerError):
            worker.run_once()
        # Execution itself succeeded; invalid evidence binding is surfaced as
        # a reconciliation gap, never attached to this task.
        self.assertEqual(self.store.get(self.task.task_id).state, "succeeded")
        events = self.store.list_task_events(self.task.task_id)
        self.assertNotIn("task.evidence.registered", [event.kind for event in events])

    def test_recovery_rejects_conflicting_attachment_before_vault_write(self):
        stager = ExecutionEvidenceStager(
            self.store,
            authorize=lambda actor, action, task: (
                actor == "alice" and task == self.task.task_id
                and action in {"agent:evidence:stage", "agent:evidence:recover"}
            ),
            task_state=lambda actor, task: (
                self.store.get(task).state
                if actor == "alice" and self.store.get(task).owner_id == actor
                else "unavailable"
            ),
        )

        def unavailable_persister(task, result):
            raise RuntimeError("simulated evidence vault outage")

        worker = GateFirstCodingWorker(
            runtime=self.runtime, actor_id="gate-worker", executor=FakeGateExecutor(),
            profile_resolver=self._profile, evidence_persister=unavailable_persister,
            evidence_stager=stager,
        )
        with self.assertRaises(GateFirstCodingWorkerError):
            worker.run_once()
        completed = self.store.get(self.task.task_id)
        self.runtime.record_completed_evidence(
            actor_id="gate-worker", task_id=self.task.task_id,
            expected_version=completed.version, reference="x" * 48,
            sha256="f" * 64, media_type="text/plain", size_bytes=10,
        )
        recovery = ExecutionEvidenceRecovery(
            runtime=self.runtime, actor_id="gate-worker",
            evidence_stager=stager, evidence_persister=self.evidence_persister,
        )
        with self.assertRaises(GateFirstCodingWorkerError):
            recovery.recover(owner_id="alice", task_id=self.task.task_id)
        evidence_events = [
            event for event in self.runtime.events(
                actor_id="gate-worker", task_id=self.task.task_id,
            ) if event.kind == "task.evidence.registered"
        ]
        self.assertEqual(len(evidence_events), 1)
        self.assertEqual(evidence_events[0].payload["reference"], "x" * 48)

    def test_profile_mismatch_fails_task_closed(self):
        def bad_profile(spec, digest):
            profile = self._profile(spec, digest)
            return SandboxExecutionProfile(
                spec_id="different-spec", image=profile.image,
                policy=profile.policy, command=profile.command,
                workspace_resolver=profile.workspace_resolver,
            )
        worker = GateFirstCodingWorker(
            runtime=self.runtime, actor_id="gate-worker", executor=FakeGateExecutor(),
            profile_resolver=bad_profile,
            evidence_stager=self.evidence_stager,
            evidence_persister=self.evidence_persister,
        )
        with self.assertRaises(GateFirstCodingWorkerError):
            worker.run_once()
        failed = self.store.get(self.task.task_id)
        self.assertEqual(failed.state, "failed")



    def test_gate_first_mission_supervisor_cooperative_stop_is_fail_closed(self):
        task = self.owner_runtime.enqueue(
            actor_id="alice", idempotency_key="supervised-gate-first-stop",
            name="agent-coder-implement",
            steps=[{"name": "execute", "action": "emit", "argument": "approved"}],
            agent_execution_spec_id=self.spec.spec_id,
        )
        task = self.owner_runtime.approve(
            actor_id="alice", task_id=task.task_id,
            session_id="supervised-gate-first-stop-session", expected_version=task.version,
        )
        self.mission_task_id = task.task_id
        missions = MissionStore(
            self.store,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "mission:create", "mission:read", "mission:task:link",
                "mission:task:claim", "mission:task:complete",
            },
        )
        missions.create(
            mission_id="supervised-gate-first-stop", plan_id="supervised-gate-first-stop-plan",
            owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "implement", "executor_agent_id": "coder",
                "dependencies": [], "acceptance_criteria": ["patch is produced"],
                "required_capabilities": ["sandbox.execute"],
            }]},
        )
        missions.link_task(
            mission_id="supervised-gate-first-stop", owner_id="alice",
            subtask_id="implement", task_id=task.task_id,
        )
        worker = GateFirstCodingWorker(
            runtime=self.runtime, actor_id="gate-worker", executor=FakeGateExecutor(),
            profile_resolver=self._profile, evidence_persister=self.evidence_persister,
            evidence_stager=self.evidence_stager,
        )
        supervisor = build_gate_first_mission_supervisor(
            missions=missions, workers={"coder": worker},
            evidence_stager=self.evidence_stager,
            authorize_supervision=lambda owner, mission: owner == "alice",
            authorize_reconciliation=lambda owner, mission: owner == "alice",
        )
        report = supervisor.run_cycle(
            owner_id="alice", mission_id="supervised-gate-first-stop",
            max_tasks=1, should_stop=lambda: True,
        )
        self.assertEqual(report["stopped"], "operator_requested")
        self.assertEqual(report["counts"]["attempted"], 0)
        self.assertEqual(self.store.get(task.task_id).state, "queued")

    def test_gate_first_mission_supervisor_stop_callback_failure_prevents_claim(self):
        # A failed cancellation/stop signal is not interpreted as permission to continue.
        task = self.owner_runtime.enqueue(
            actor_id="alice", idempotency_key="supervised-gate-first-stop-error",
            name="agent-coder-implement",
            steps=[{"name": "execute", "action": "emit", "argument": "approved"}],
            agent_execution_spec_id=self.spec.spec_id,
        )
        task = self.owner_runtime.approve(
            actor_id="alice", task_id=task.task_id,
            session_id="supervised-gate-first-stop-error-session", expected_version=task.version,
        )
        self.mission_task_id = task.task_id
        missions = MissionStore(
            self.store,
            authorize=lambda actor, action, resource: actor == "alice" and action in {
                "mission:create", "mission:read", "mission:task:link",
                "mission:task:claim", "mission:task:complete",
            },
        )
        missions.create(
            mission_id="supervised-gate-first-stop-error", plan_id="supervised-gate-first-stop-error-plan",
            owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "implement", "executor_agent_id": "coder",
                "dependencies": [], "acceptance_criteria": ["patch is produced"],
                "required_capabilities": ["sandbox.execute"],
            }]},
        )
        missions.link_task(
            mission_id="supervised-gate-first-stop-error", owner_id="alice",
            subtask_id="implement", task_id=task.task_id,
        )
        worker = GateFirstCodingWorker(
            runtime=self.runtime, actor_id="gate-worker", executor=FakeGateExecutor(),
            profile_resolver=self._profile, evidence_persister=self.evidence_persister,
            evidence_stager=self.evidence_stager,
        )
        supervisor = build_gate_first_mission_supervisor(
            missions=missions, workers={"coder": worker},
            evidence_stager=self.evidence_stager,
            authorize_supervision=lambda owner, mission: owner == "alice",
            authorize_reconciliation=lambda owner, mission: owner == "alice",
        )
        def unavailable_stop():
            raise RuntimeError("stop source unavailable")
        report = supervisor.run_cycle(
            owner_id="alice", mission_id="supervised-gate-first-stop-error",
            max_tasks=1, should_stop=unavailable_stop,
        )
        self.assertEqual(report["stopped"], "stop_check_unavailable")
        self.assertEqual(report["counts"]["attempted"], 0)
        self.assertEqual(self.store.get(task.task_id).state, "queued")

if __name__ == "__main__":
    unittest.main()

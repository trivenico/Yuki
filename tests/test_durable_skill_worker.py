"""Integration tests for the durable-task to approved-skill bridge."""
from __future__ import annotations

from pathlib import Path
import json
import tempfile
import unittest

from core.approved_skill_runtime import ApprovedSkillRuntime
from core.approved_skill_wiring import SkillApprovalStore
from core.durable_skill_worker import DurableSkillWorker
from core.durable_task_engine import DurableTaskEngine
from core.guarded_skill_runtime import OneShotSkillApprovals


class Registry:
    def __init__(self):
        self.skills = {}

    def register(self, skill):
        if skill.name in self.skills:
            raise ValueError("duplicate_skill")
        self.skills[skill.name] = skill

    def get(self, name):
        return self.skills.get(name)


class ReadSkill:
    name = "read_demo"
    risk = "low"
    requires_approval = False

    def execute(self, argument=""):
        return {"ok": True, "message": "done:" + argument, "secret_output": "do-not-persist"}


class HighRiskSkill:
    name = "write_demo"
    risk = "high"
    requires_approval = True

    def __init__(self):
        self.calls = 0

    def execute(self, argument=""):
        self.calls += 1
        return {"ok": True, "message": "written"}


class DurableSkillWorkerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.engine = DurableTaskEngine(root / "tasks.sqlite")
        self.addCleanup(self.engine.close)
        self.approvals = OneShotSkillApprovals()
        self.high_risk = HighRiskSkill()
        self.low_risk = ReadSkill()
        self.registry = Registry()
        approval_store = SkillApprovalStore(root / "approvals.sqlite")
        skills_root = root / "reviewed-skills"
        skills_root.mkdir()
        for skill in (self.low_risk, self.high_risk):
            manifest = {
                "name": skill.name,
                "description": "Test skill manifest",
                "risk": skill.risk,
                "permissions": [],
                "entrypoint": skill.name + ".py",
            }
            (skills_root / (skill.name + ".skill.json")).write_text(
                json.dumps(manifest), encoding="utf-8",
            )
        self.runtime = ApprovedSkillRuntime(
            self.registry,
            approval_store,
            invocation_approvals=self.approvals,
        )
        candidates = self.runtime.discover(skills_root)
        for candidate in candidates:
            approval_store.approve(candidate, approved_by="test-owner")
        wired = self.runtime.wire_approved(
            candidates,
            {self.low_risk.name: self.low_risk, self.high_risk.name: self.high_risk},
        )
        self.assertEqual(set(wired), {self.low_risk.name, self.high_risk.name})
        self.worker = DurableSkillWorker(self.engine, self.runtime, worker_id="test-worker")
        self.goal = self.engine.create_goal()

    def submit(self, skill_name, argument="", *, task_type="skill.invoke", max_attempts=1, key="task"):
        return self.engine.submit(
            self.goal,
            task_type,
            {"skill_name": skill_name, "argument": argument},
            idempotency_key=key,
            max_attempts=max_attempts,
        )

    def test_registered_low_risk_skill_runs_and_only_metadata_is_persisted(self):
        task = self.submit("read_demo", "hello")
        # Imported skills require a fresh one-shot approval independently of
        # their declared risk level; bind it to this exact invocation.
        self.approvals.approve("read_demo", "hello")
        result = self.worker.run_once()
        self.assertEqual(result["task_id"], task["id"])
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(result["message"], "done:hello")
        stored = self.engine.get_task(task["id"])
        self.assertNotIn("secret_output", str(stored["result"]))
        self.assertNotIn("do-not-persist", str(stored["result"]))

    def test_high_risk_skill_requires_fresh_approval_before_execution(self):
        task = self.submit("write_demo", "change")
        result = self.worker.run_once()
        self.assertEqual(result["status"], "approval_required")
        self.assertEqual(result["state"], "failed")
        self.assertEqual(self.high_risk.calls, 0)

    def test_high_risk_skill_executes_after_exact_argument_approval(self):
        task = self.submit("write_demo", "change", key="approved-task")
        self.approvals.approve("write_demo", "change")
        result = self.worker.run_once()
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(self.high_risk.calls, 1)
        self.assertEqual(self.engine.get_task(task["id"])["result"]["skill_name"], "write_demo")

    def test_unsupported_task_type_is_terminally_rejected_without_execution(self):
        task = self.submit(
            "read_demo", task_type="arbitrary.python",
            max_attempts=5, key="unsupported"
        )
        result = self.worker.run_once()
        self.assertEqual(result["status"], "unsupported_task")
        stored = self.engine.get_task(task["id"])
        self.assertEqual(stored["state"], "failed")
        self.assertEqual(stored["attempts"], 1)
        self.assertIn("not supported", stored["last_error"])

    def test_invalid_payload_is_rejected_without_skill_execution(self):
        task = self.engine.submit(
            self.goal,
            "skill.invoke",
            {"skill_name": "read_demo", "extra": "not allowed"},
            idempotency_key="invalid-payload",
            max_attempts=1,
        )
        result = self.worker.run_once()
        self.assertEqual(result["status"], "invalid_payload")
        self.assertEqual(self.engine.get_task(task["id"])["state"], "failed")

    def test_worker_exception_marks_single_attempt_task_failed(self):
        class RaisingRuntime:
            def invoke(self, _skill_name, _argument):
                raise RuntimeError("secret token should not be persisted")

        task = self.submit("read_demo", "raises", key="worker-exception")
        worker = DurableSkillWorker(
            self.engine, RaisingRuntime(), worker_id="raising-worker"
        )
        result = worker.run_once()
        self.assertEqual(result["state"], "failed")
        stored = self.engine.get_task(task["id"])
        self.assertEqual(stored["state"], "failed")
        self.assertNotIn("secret token", str(stored["last_error"]))
        self.assertEqual(stored["attempts"], 1)

    def test_worker_rejects_invalid_heartbeat_intervals(self):
        for interval in (True, 0, -1, float("nan"), float("inf"), 2.1, 301):
            with self.subTest(interval=interval):
                with self.assertRaises(ValueError):
                    DurableSkillWorker(
                        self.engine,
                        self.runtime,
                        worker_id="invalid-heartbeat",
                        lease_seconds=4,
                        heartbeat_interval_seconds=interval,
                    )

    def test_worker_renews_lease_during_long_running_invocation(self):
        import threading

        started = threading.Event()
        release = threading.Event()

        class SlowRuntime:
            def invoke(self, _skill_name, _argument):
                started.set()
                if not release.wait(timeout=8):
                    raise RuntimeError("test invocation timed out")
                return type("Result", (), {
                    "ok": True, "status": "completed", "message": "done"
                })()

        task = self.submit("read_demo", "slow", key="lease-heartbeat")
        worker = DurableSkillWorker(
            self.engine,
            SlowRuntime(),
            worker_id="heartbeat-worker",
            lease_seconds=2,
            heartbeat_interval_seconds=0.05,
        )
        outcomes = []
        thread = threading.Thread(target=lambda: outcomes.append(worker.run_once()))
        thread.start()
        self.assertTrue(started.wait(timeout=2))
        try:
            # Wait longer than the original lease; heartbeats must keep the
            # task owned and prevent another recovery/claim from stealing it.
            import time
            time.sleep(2.2)
            self.assertEqual(self.engine.recover_expired_leases(), 0)
            self.assertEqual(self.engine.get_task(task["id"])["state"], "running")
        finally:
            release.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive(), "worker did not finish after invocation release")
        self.assertEqual(outcomes[0]["state"], "succeeded")
        self.assertEqual(self.engine.get_task(task["id"])["state"], "succeeded")

    def test_worker_reports_committed_success_if_followup_response_fails(self):
        task = self.submit("read_demo", "commit-then-error", key="commit-response-error")
        self.approvals.approve("read_demo", "commit-then-error")
        original_complete = self.engine.complete

        def commit_then_raise(task_id, worker_id, result=None, *, lease_generation):
            original_complete(
                task_id, worker_id, result, lease_generation=lease_generation
            )
            raise RuntimeError("simulated lost response")

        self.engine.complete = commit_then_raise
        result = self.worker.run_once()
        self.assertEqual(result["task_id"], task["id"])
        self.assertEqual(result["state"], "succeeded")
        self.assertEqual(self.engine.get_task(task["id"])["state"], "succeeded")


    def test_worker_passes_claim_generation_to_all_terminal_transitions(self):
        class RecordingEngine:
            def __init__(self, engine):
                self.engine = engine
                self.seen = []

            def claim(self, worker_id, *, lease_seconds):
                claim = self.engine.claim(worker_id, lease_seconds=lease_seconds)
                self.generation = claim["lease_generation"]
                return claim

            def reject(self, task_id, worker_id, reason, *, lease_generation):
                self.seen.append(("reject", lease_generation))
                return self.engine.reject(
                    task_id, worker_id, reason, lease_generation=lease_generation
                )

            def heartbeat(self, task_id, worker_id, *, lease_generation, lease_seconds):
                self.seen.append(("heartbeat", lease_generation))
                return self.engine.heartbeat(
                    task_id, worker_id, lease_generation=lease_generation,
                    lease_seconds=lease_seconds,
                )

            def complete(self, task_id, worker_id, result=None, *, lease_generation):
                self.seen.append(("complete", lease_generation))
                return self.engine.complete(
                    task_id, worker_id, result, lease_generation=lease_generation
                )

            def fail(self, task_id, worker_id, error, *, lease_generation, retry_delay_seconds=0):
                self.seen.append(("fail", lease_generation))
                return self.engine.fail(
                    task_id, worker_id, error, lease_generation=lease_generation,
                    retry_delay_seconds=retry_delay_seconds,
                )

            def get_task(self, task_id):
                return self.engine.get_task(task_id)

        task = self.submit("read_demo", "fenced-worker", key="worker-generation")
        self.approvals.approve("read_demo", "fenced-worker")
        recording = RecordingEngine(self.engine)
        worker = DurableSkillWorker(
            recording, self.runtime, worker_id="recording-worker",
            lease_seconds=2, heartbeat_interval_seconds=0.05,
        )
        result = worker.run_once()
        self.assertEqual(result["state"], "succeeded")
        self.assertIn(("complete", recording.generation), recording.seen)
        self.assertTrue(all(generation == recording.generation
                            for _, generation in recording.seen))

    def test_worker_fails_closed_when_claim_has_no_generation(self):
        class MissingGenerationEngine:
            def claim(self, worker_id, *, lease_seconds):
                task = self.engine.claim(worker_id, lease_seconds=lease_seconds)
                task.pop("lease_generation", None)
                return task

        task = self.submit("read_demo", "must-not-run", key="missing-generation")
        self.approvals.approve("read_demo", "must-not-run")
        class NoInvokeRuntime:
            invoked = False
            def invoke(self, _skill_name, _argument):
                self.invoked = True
                raise AssertionError("missing claim generation must prevent invocation")

        runtime = NoInvokeRuntime()
        worker = DurableSkillWorker(
            MissingGenerationEngine(), runtime, worker_id="missing-generation-worker"
        )
        worker.engine.engine = self.engine
        result = worker.run_once()
        self.assertEqual(result["status"], "missing_lease_generation")
        self.assertEqual(self.engine.get_task(task["id"])["state"], "running")
        self.assertFalse(runtime.invoked)

    def test_worker_never_claims_unregistered_skill_as_success(self):
        task = self.submit("not_registered", key="missing-skill")
        result = self.worker.run_once()
        self.assertFalse(result["state"] == "succeeded")
        self.assertEqual(self.engine.get_task(task["id"])["state"], "failed")



    def test_unjoined_heartbeat_thread_keeps_invocation_outcome_unknown(self):
        import threading

        heartbeat_started = threading.Event()
        release_heartbeat = threading.Event()

        class FastRuntime:
            def invoke(self, _skill_name, _argument):
                return type("Result", (), {
                    "ok": True, "status": "completed", "message": "done"
                })()

        task = self.submit("read_demo", "heartbeat-stuck", key="heartbeat-stuck")
        worker = DurableSkillWorker(
            self.engine, FastRuntime(), worker_id="stuck-heartbeat-worker",
            lease_seconds=2, heartbeat_interval_seconds=0.05,
        )
        original_heartbeat = self.engine.heartbeat

        def blocked_heartbeat(task_id, worker_id, *, lease_generation, lease_seconds=60):
            heartbeat_started.set()
            release_heartbeat.wait(timeout=5)
            return original_heartbeat(
                task_id, worker_id, lease_generation=lease_generation,
                lease_seconds=lease_seconds,
            )

        self.engine.heartbeat = blocked_heartbeat
        outcomes = []
        thread = threading.Thread(target=lambda: outcomes.append(worker.run_once()))
        thread.start()
        try:
            self.assertTrue(heartbeat_started.wait(timeout=2))
            thread.join(timeout=3)
            self.assertFalse(thread.is_alive())
            self.assertEqual(outcomes[0]["status"], "lease_lost_outcome_unknown")
            self.assertEqual(outcomes[0]["state"], "unknown")
            self.assertEqual(self.engine.get_task(task["id"])["state"], "running")
        finally:
            release_heartbeat.set()
            thread.join(timeout=2)
            self.engine.heartbeat = original_heartbeat

    def test_heartbeat_loss_takes_precedence_when_invocation_also_raises(self):
        import threading

        heartbeat_failed = threading.Event()

        def lose_heartbeat(task_id, worker_id, *, lease_generation, lease_seconds=60):
            heartbeat_failed.set()
            raise RuntimeError("simulated lease renewal failure")

        class RaisingRuntime:
            def invoke(self, _skill_name, _argument):
                self.assertion = heartbeat_failed.wait(timeout=2)
                if not self.assertion:
                    raise AssertionError("heartbeat did not run")
                raise RuntimeError("invocation failed after lease loss")

        task = self.submit("read_demo", "lease-loss-and-error", key="heartbeat-loss-and-error")
        self.approvals.approve("read_demo", "lease-loss-and-error")
        original_heartbeat = self.engine.heartbeat
        self.engine.heartbeat = lose_heartbeat
        try:
            worker = DurableSkillWorker(
                self.engine, RaisingRuntime(), worker_id="heartbeat-error-worker",
                lease_seconds=2, heartbeat_interval_seconds=0.05,
            )
            result = worker.run_once()
        finally:
            self.engine.heartbeat = original_heartbeat

        self.assertEqual(result["status"], "lease_lost_outcome_unknown")
        self.assertEqual(result["state"], "unknown")
        self.assertEqual(self.engine.get_task(task["id"])["state"], "running")

    def test_heartbeat_loss_never_reports_side_effecting_invocation_as_success(self):
        import threading
        import time

        started = threading.Event()
        release = threading.Event()
        invoked = []

        class SlowRuntime:
            def invoke(self, _skill_name, _argument):
                invoked.append(True)
                started.set()
                if not release.wait(timeout=5):
                    raise RuntimeError("test invocation timed out")
                return type("Result", (), {
                    "ok": True, "status": "completed", "message": "done"
                })()

        task = self.submit("read_demo", "lease-lost", key="heartbeat-lost")
        worker = DurableSkillWorker(
            self.engine,
            SlowRuntime(),
            worker_id="heartbeat-loss-worker",
            lease_seconds=2,
            heartbeat_interval_seconds=0.05,
        )
        original_heartbeat = self.engine.heartbeat

        def lose_heartbeat(task_id, worker_id, *, lease_generation, lease_seconds=60):
            raise RuntimeError("simulated lease renewal failure")

        self.engine.heartbeat = lose_heartbeat
        outcomes = []
        thread = threading.Thread(target=lambda: outcomes.append(worker.run_once()))
        thread.start()
        self.assertTrue(started.wait(timeout=2))
        try:
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline and thread.is_alive():
                # The invocation remains in progress, but the worker must
                # observe the lost lease before it can commit success.
                time.sleep(0.02)
                if self.engine.get_task(task["id"])["state"] != "running":
                    break
        finally:
            release.set()
        thread.join(timeout=5)
        self.engine.heartbeat = original_heartbeat

        self.assertFalse(thread.is_alive())
        self.assertEqual(invoked, [True])
        self.assertEqual(outcomes[0]["status"], "lease_lost_outcome_unknown")
        self.assertEqual(outcomes[0]["state"], "unknown")
        # The stale worker must not terminally mutate a task after it loses
        # proof of the current lease. The lease supervisor/operator reconciles it.
        self.assertEqual(self.engine.get_task(task["id"])["state"], "running")


if __name__ == "__main__":
    unittest.main()

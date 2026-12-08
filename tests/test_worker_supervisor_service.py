import tempfile
import unittest
from pathlib import Path
from threading import Event

from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec
from automation.agent_health import AgentHealthStore
from automation.specialist_worker import SpecialistTaskWorker
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from automation.worker_supervisor import WorkerSupervisor


class WorkerSupervisorServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = WorkflowRunStore(str(Path(self.tmp.name) / "service.sqlite3"))
        grants = {"task:create", "task:read", "task:progress", "task:artifact",
                  "task:complete", "task:fail", "task:cancel", "task:lease:renew"}
        worker_grants = {
            "task:recover", "task:fail:any", "task:lease:renew:any",
            "task:complete:any", "task:artifact:any", "task:progress:any",
        }
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, _task: (
                actor == "alice" and action in grants
            ) or (actor == "worker-service" and action in worker_grants),
        )
        self.coordinator = SpecialistAgentCoordinator(
            self.runtime, str(Path(self.tmp.name) / "coordinator.sqlite3"),
            [SpecialistAgent("report-agent", "Reporter", frozenset({"reporting"}), "emit")],
            authorize=lambda actor, action, _plan: actor == "alice" and action in {
                "agent:plan", "agent:dispatch", "agent:read"
            },
        )
        self.worker = SpecialistTaskWorker(
            self.runtime, worker_id="service-worker", service_actor_id="worker-service",
            handlers={"report-agent": lambda request: "Report: " + request},
        )
        self.health = AgentHealthStore(str(Path(self.tmp.name) / "agent-health.sqlite"))
        self.supervisor = WorkerSupervisor(self.runtime, self.worker, agent_health_store=self.health)

    def create_task(self, key):
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key=key,
            subtasks=[SubtaskSpec("report", "Summarize supplied material", ("reporting",),
                                  requires_approval=False)],
        )
        plan = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        return plan.subtasks[0].task_id

    def test_worker_service_has_narrow_cross_owner_execution_grants(self):
        task_id = self.create_task("worker-grants")
        self.assertTrue(
            self.runtime._task_allowed("worker-service", "task:complete", task_id)
        )
        self.assertTrue(
            self.runtime._task_allowed("worker-service", "task:lease:renew", task_id)
        )
        # SpecialistInvocationOutput writes a correlation checkpoint through
        # AgentTaskJournal; this is a separate, narrowly scoped cross-owner grant.
        self.assertTrue(
            self.runtime._task_allowed("worker-service", "task:progress", task_id)
        )
        self.assertFalse(
            self.runtime._task_allowed("worker-service", "task:artifact", task_id)
        )
        self.assertFalse(
            self.runtime._task_allowed("worker-service", "task:read", task_id)
        )
        self.assertFalse(
            self.runtime._task_allowed("worker-service", "task:cancel", task_id)
        )
        self.assertTrue(
            self.runtime._task_allowed("alice", "task:read", task_id)
        )

    def test_run_forever_stops_cooperatively_and_publishes_health(self):
        self.create_task("one")
        stop = Event()
        snapshots = []

        def wait(_seconds):
            stop.set()

        result = self.supervisor.run_forever(
            stop_event=stop, wait=wait, on_health=snapshots.append,
        )
        self.assertEqual(result.status, "stopped")
        self.assertEqual(result.stopped_reason, "stop_requested")
        self.assertEqual(result.cycles, 1)
        self.assertEqual(result.processed_tasks, 1)
        self.assertEqual(result.succeeded_tasks, 1)
        self.assertGreaterEqual(len(snapshots), 3)
        self.assertEqual(snapshots[-1], result)

    def test_supervised_lifecycle_publishes_agent_heartbeat_and_stopped_state(self):
        stop = Event()
        def wait(_seconds):
            stop.set()
        self.supervisor.run_forever(stop_event=stop, wait=wait)
        row = self.health.snapshot()[0]
        self.assertEqual(row["agent_id"], "report-agent")
        self.assertEqual(row["status"], "stale")
        self.assertEqual(row["active_workers"], 0)

    def test_idle_service_uses_interruptible_wait(self):
        stop = Event()
        delays = []

        def wait(seconds):
            delays.append(seconds)
            stop.set()

        result = self.supervisor.run_forever(stop_event=stop, wait=wait)
        self.assertEqual(delays, [1.0])
        self.assertEqual(result.cycles, 1)
        self.assertEqual(result.status, "stopped")

    def test_repeated_cycle_errors_back_off_and_stop_at_limit(self):
        delays = []
        calls = []
        self.supervisor.run_cycle = lambda: (
            calls.append(True), (_ for _ in ()).throw(RuntimeError("private failure"))
        )[1]
        snapshots = []
        result = self.supervisor.run_forever(
            wait=delays.append, error_backoff_initial_seconds=0.1,
            error_backoff_max_seconds=0.15, max_consecutive_errors=3,
            on_health=snapshots.append,
        )
        self.assertEqual(len(calls), 3)
        self.assertEqual(delays, [0.1, 0.15])
        self.assertEqual(result.stopped_reason, "consecutive_error_limit")
        self.assertEqual(result.last_error_code, "worker_cycle_failed")
        self.assertEqual(result.status, "stopped")
        self.assertNotIn("private failure", repr(result))

    def test_authorization_failure_is_not_retried_without_bound(self):
        delays = []
        self.supervisor.run_cycle = lambda: (_ for _ in ()).throw(PermissionError("secret"))
        result = self.supervisor.run_forever(
            wait=delays.append, max_consecutive_errors=1,
        )
        self.assertEqual(result.last_error_code, "authorization_denied")
        self.assertEqual(result.stopped_reason, "authorization_failed")
        self.assertEqual(delays, [])

    def test_stop_before_start_does_not_run_cycle(self):
        stop = Event()
        stop.set()
        self.supervisor.run_cycle = lambda: self.fail("must not execute after stop")
        result = self.supervisor.run_forever(stop_event=stop)
        self.assertEqual(result.cycles, 0)
        self.assertEqual(result.stopped_reason, "stop_requested")

    def test_service_configuration_rejects_non_finite_intervals(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.supervisor.run_forever(idle_interval_seconds=value)
        with self.assertRaises(ValueError):
            self.supervisor.run_forever(error_backoff_initial_seconds=2,
                                        error_backoff_max_seconds=1)
        with self.assertRaises(ValueError):
            self.supervisor.run_forever(max_consecutive_errors=0)


if __name__ == "__main__":
    unittest.main()

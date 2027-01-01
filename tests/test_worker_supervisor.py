import tempfile
import unittest
from threading import Barrier, Lock
from pathlib import Path

from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec
from automation.specialist_worker import SpecialistTaskWorker
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from automation.worker_supervisor import WorkerSupervisor


class WorkerSupervisorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        db = str(Path(self.tmp.name) / "supervisor.sqlite3")
        self.store = WorkflowRunStore(db)
        grants = {"task:create", "task:read", "task:progress", "task:artifact",
                  "task:complete", "task:fail", "task:cancel", "task:lease:renew"}
        self.runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, _task: (
                actor == "alice" and action in grants
            ) or (actor == "worker-service" and action in grants | {"task:recover"}),
            worker_service_actor_ids=("worker-service",),
        )
        self.coordinator = SpecialistAgentCoordinator(
            self.runtime, db,
            [SpecialistAgent("report-agent", "Reporter", frozenset({"reporting"}), "emit")],
            authorize=lambda actor, action, _plan: actor == "alice" and action in {
                "agent:plan", "agent:dispatch", "agent:read"
            },
        )
        self.worker = SpecialistTaskWorker(
            self.runtime, worker_id="worker-1", service_actor_id="worker-service",
            handlers={"report-agent": lambda request: "Report: " + request},
            owner_id_provider=lambda: "alice",
        )

    def create_task(self, key):
        plan = self.coordinator.submit(
            actor_id="alice", idempotency_key=key,
            subtasks=[SubtaskSpec("report", "Summarize verified inputs", ("reporting",),
                                  requires_approval=False)],
        )
        plan = self.coordinator.advance(actor_id="alice", plan_id=plan.plan_id)
        return plan.subtasks[0].task_id

    def test_cycle_processes_only_configured_batch(self):
        first = self.create_task("first")
        second = self.create_task("second")
        supervisor = WorkerSupervisor(self.runtime, self.worker, max_tasks_per_cycle=1)
        one = supervisor.run_cycle()
        self.assertEqual(one.processed_count, 1)
        self.assertEqual(one.succeeded_count, 1)
        self.assertEqual(self.store.get(first).state, "succeeded")
        self.assertEqual(self.store.get(second).state, "queued")
        two = supervisor.run_cycle()
        self.assertEqual(two.processed_count, 1)
        self.assertEqual(two.succeeded_count, 1)
        self.assertEqual(self.store.get(second).state, "succeeded")

    def test_parallel_cycle_runs_independent_tasks_concurrently(self):
        self.create_task("parallel-a")
        self.create_task("parallel-b")
        rendezvous = Barrier(2, timeout=5)
        lock = Lock()
        active = 0
        peak = 0

        def concurrent_handler(request):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                rendezvous.wait()
                return "Report: " + request
            finally:
                with lock:
                    active -= 1

        owner_provider_calls = []
        worker = SpecialistTaskWorker(
            self.runtime, worker_id="parallel-worker",
            service_actor_id="worker-service",
            handlers={"report-agent": concurrent_handler},
            owner_id_provider=lambda: owner_provider_calls.append("alice") or "alice",
        )
        report = WorkerSupervisor(
            self.runtime, worker, max_tasks_per_cycle=2, max_workers=2,
        ).run_cycle()
        self.assertEqual(report.processed_count, 2)
        self.assertEqual(report.succeeded_count, 2)
        self.assertEqual(peak, 2)
        self.assertEqual(owner_provider_calls, ["alice"])

    def test_cycle_recovers_expired_leases_without_replay(self):
        task_id = self.create_task("expired")
        claimed = self.store.claim_next(worker_id="crashed-worker", lease_seconds=60)
        self.assertEqual(claimed.run_id, task_id)
        with self.store._connect() as db:
            db.execute("UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                       (task_id,))
        report = WorkerSupervisor(self.runtime, self.worker).run_cycle()
        self.assertEqual(report.recovered_task_ids, (task_id,))
        self.assertEqual(report.processed_count, 0)
        self.assertFalse(report.idle)
        self.assertEqual(self.store.get(task_id).state, "interrupted")
        self.assertEqual(self.runtime.events(actor_id="alice", task_id=task_id)[-1].kind,
                         "task.interrupted")

    def test_recovery_batch_full_signals_possible_remaining_backlog(self):
        task_ids = [self.create_task(f"recovery-limit-{index}") for index in range(2)]
        for task_id in task_ids:
            claimed = self.store.claim_next(worker_id=f"crashed-{task_id}", lease_seconds=60)
            self.assertEqual(claimed.run_id, task_id)
            with self.store._connect() as db:
                db.execute(
                    "UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                    (task_id,),
                )

        report = WorkerSupervisor(
            self.runtime, self.worker, recovery_limit=1,
        ).run_cycle()

        self.assertEqual(len(report.recovered_task_ids), 1)
        self.assertTrue(report.recovery_batch_full)
        self.assertFalse(report.idle)

    def test_supervisor_configuration_is_bounded(self):
        with self.assertRaises(ValueError):
            WorkerSupervisor(self.runtime, self.worker, max_tasks_per_cycle=0)
        with self.assertRaises(ValueError):
            WorkerSupervisor(self.runtime, self.worker, recovery_limit=101)
        with self.assertRaises(ValueError):
            WorkerSupervisor(self.runtime, self.worker, max_workers=17)
        other = TaskRuntime(self.store, authorize=lambda *_: True)
        with self.assertRaises(ValueError):
            WorkerSupervisor(other, self.worker)

    def test_shutdown_skips_expiry_recovery_and_new_dispatch(self):
        from threading import Event
        task_id = self.create_task("shutdown-no-recovery")
        claimed = self.store.claim_next(worker_id="crashed-before-shutdown", lease_seconds=60)
        self.assertEqual(claimed.run_id, task_id)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                (task_id,),
            )
        shutdown = Event()
        self.worker.shutdown_event = shutdown
        shutdown.set()

        report = WorkerSupervisor(self.runtime, self.worker).run_cycle()

        self.assertTrue(report.idle)
        self.assertEqual(report.recovered_task_ids, ())
        self.assertEqual(report.processed_count, 0)
        self.assertEqual(self.store.get(task_id).state, "running")

    def test_shutdown_during_expiry_recovery_prevents_new_dispatch(self):
        from threading import Event
        expired_task = self.create_task("shutdown-during-recovery-expired")
        queued_task = self.create_task("shutdown-during-recovery-queued")
        claimed = self.store.claim_next(worker_id="crashed-during-recovery", lease_seconds=60)
        self.assertEqual(claimed.run_id, expired_task)
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE run_id=?",
                (expired_task,),
            )

        shutdown = Event()
        self.worker.shutdown_event = shutdown
        recover_expired = self.runtime.recover_expired

        def recover_then_shutdown(*, actor_id, limit, owner_id=None):
            recovered = recover_expired(actor_id=actor_id, limit=limit, owner_id=owner_id)
            shutdown.set()
            return recovered

        self.runtime.recover_expired = recover_then_shutdown
        report = WorkerSupervisor(self.runtime, self.worker).run_cycle()

        self.assertEqual(report.recovered_task_ids, (expired_task,))
        self.assertEqual(report.processed_count, 0)
        self.assertEqual(report.succeeded_count, 0)
        self.assertEqual(self.store.get(expired_task).state, "interrupted")
        self.assertEqual(self.store.get(queued_task).state, "queued")

    def test_run_forever_reports_health_and_stops_when_signalled(self):
        from threading import Event
        from automation.agent_health import AgentHealthStore
        stop = Event()
        store = AgentHealthStore(str(Path(self.tmp.name) / "agent-health.sqlite3"))
        reports = []
        supervisor = WorkerSupervisor(self.runtime, self.worker, agent_health_store=store)
        def wait_and_stop(_seconds):
            stop.set()
        health = supervisor.run_forever(
            stop_event=stop, wait=wait_and_stop, on_health=reports.append,
        )
        self.assertEqual(health.status, "stopped")
        self.assertEqual(health.cycles, 1)
        self.assertEqual(health.stopped_reason, "stop_requested")
        self.assertEqual([item.status for item in reports], ["running", "running", "stopped"])
        self.assertEqual(store.snapshot()[0]["status"], "stale")

    def test_worker_shutdown_is_observed_when_supervisor_has_separate_stop_event(self):
        import time
        from threading import Event, Thread

        host_stop = Event()
        supervisor = WorkerSupervisor(self.runtime, self.worker)
        signal = Thread(
            target=lambda: (time.sleep(0.05), self.worker.shutdown_event.set()),
            daemon=True,
        )
        signal.start()
        health = supervisor.run_forever(
            stop_event=host_stop, idle_interval_seconds=10.0,
        )
        signal.join(timeout=1)
        self.assertFalse(signal.is_alive())
        self.assertEqual(health.status, "stopped")
        self.assertEqual(health.cycles, 1)
        self.assertEqual(health.stopped_reason, "stop_requested")

    def test_health_callback_failure_does_not_interrupt_worker_lifecycle(self):
        from threading import Event
        stop = Event()
        supervisor = WorkerSupervisor(self.runtime, self.worker)
        def wait_and_stop(_seconds):
            stop.set()
        def broken_observer(_health):
            raise RuntimeError("observer unavailable")
        health = supervisor.run_forever(
            stop_event=stop, wait=wait_and_stop, on_health=broken_observer,
        )
        self.assertEqual(health.status, "stopped")
        self.assertEqual(health.cycles, 1)
        self.assertEqual(health.stopped_reason, "stop_requested")

    def test_run_forever_stops_after_bounded_consecutive_errors(self):
        from automation.agent_health import AgentHealthStore
        store = AgentHealthStore(str(Path(self.tmp.name) / "error-health.sqlite3"))
        self.runtime.recover_expired = lambda **_kwargs: (_ for _ in ()).throw(RuntimeError("private detail"))
        supervisor = WorkerSupervisor(self.runtime, self.worker, agent_health_store=store)
        reports = []
        health = supervisor.run_forever(
            wait=lambda _seconds: None, max_consecutive_errors=2,
            on_health=reports.append,
        )
        self.assertEqual(health.status, "stopped")
        self.assertEqual(health.consecutive_errors, 2)
        self.assertEqual(health.last_error_code, "worker_cycle_failed")
        self.assertEqual(health.stopped_reason, "consecutive_error_limit")
        self.assertNotIn("private detail", repr(health))

    def test_empty_cycle_returns_idle(self):
        report = WorkerSupervisor(self.runtime, self.worker).run_cycle()
        self.assertTrue(report.idle)
        self.assertEqual(report.processed_count, 0)


if __name__ == "__main__":
    unittest.main()

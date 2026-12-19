import tempfile
import time
import unittest
from threading import Barrier, Event, Lock, Thread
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

        worker = SpecialistTaskWorker(
            self.runtime, worker_id="parallel-worker",
            service_actor_id="worker-service",
            handlers={"report-agent": concurrent_handler},
        )
        report = WorkerSupervisor(
            self.runtime, worker, max_tasks_per_cycle=2, max_workers=2,
        ).run_cycle()
        self.assertEqual(report.processed_count, 2)
        self.assertEqual(report.succeeded_count, 2)
        self.assertEqual(peak, 2)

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
        self.assertEqual(self.store.get(task_id).state, "interrupted")
        self.assertEqual(self.runtime.events(actor_id="alice", task_id=task_id)[-1].kind,
                         "task.interrupted")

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

    def test_empty_cycle_returns_idle(self):
        report = WorkerSupervisor(self.runtime, self.worker).run_cycle()
        self.assertTrue(report.idle)
        self.assertEqual(report.processed_count, 0)


    def test_owner_scoped_recovery_does_not_interrupt_other_users_leases(self):
        alice_hash = self.store.owner_digest("alice")
        bob_hash = self.store.owner_digest("bob")
        alice = self.store.create(
            idempotency_key="alice-expired", workflow_name="report-agent",
            definition=[{"name": "report", "action": "emit", "argument": "a", "requires_approval": False}],
            owner_hash=alice_hash,
        )
        bob = self.store.create(
            idempotency_key="bob-expired", workflow_name="report-agent",
            definition=[{"name": "report", "action": "emit", "argument": "b", "requires_approval": False}],
            owner_hash=bob_hash,
        )
        self.store.claim_next(worker_id="alice-worker", owner_id="alice")
        self.store.claim_next(worker_id="bob-worker", owner_id="bob")
        with self.store._connect() as db:
            db.execute(
                "UPDATE workflow_runs SET lease_expires_at='2000-01-01T00:00:00+00:00' "
                "WHERE run_id IN (?, ?)", (alice.run_id, bob.run_id),
            )
        recovered = self.runtime.recover_expired(
            actor_id="worker-service", owner_id="alice", limit=10,
        )
        self.assertEqual([item.task_id for item in recovered], [alice.run_id])
        self.assertEqual(self.store.get(alice.run_id).state, "interrupted")
        self.assertEqual(self.store.get(bob.run_id).state, "running")

    def test_worker_claim_is_restricted_to_its_configured_owner(self):
        alice_hash = self.store.owner_digest("alice")
        bob_hash = self.store.owner_digest("bob")
        alice = self.store.create(
            idempotency_key="alice-claim", workflow_name="report-agent",
            definition=[{"name": "report", "action": "emit", "argument": "alice", "requires_approval": False}],
            owner_hash=alice_hash,
        )
        bob = self.store.create(
            idempotency_key="bob-claim", workflow_name="report-agent",
            definition=[{"name": "report", "action": "emit", "argument": "bob", "requires_approval": False}],
            owner_hash=bob_hash,
        )
        worker = SpecialistTaskWorker(
            self.runtime, worker_id="alice-worker", service_actor_id="worker-service",
            handlers={"report-agent": lambda request: "Report: " + request},
            claim_owner_id="alice",
        )
        result = worker.run_once()
        self.assertEqual(result.task_id, alice.run_id)
        self.assertEqual(result.state, "succeeded")
        self.assertEqual(self.store.get(bob.run_id).state, "queued")

    def test_worker_cannot_renew_or_complete_another_owners_task(self):
        runtime = TaskRuntime(
            self.store,
            authorize=lambda actor, action, task: actor == "worker-service" and action in {
                "task:complete", "task:fail", "task:lease:renew",
            },
        )
        bob_task = self.store.create(
            idempotency_key="bob-private-running", workflow_name="report-agent",
            definition=[{"name": "report", "action": "emit", "argument": "secret", "requires_approval": False}],
            owner_hash=self.store.owner_digest("bob"),
        )
        claimed = self.store.claim_next(worker_id="bob-worker", owner_id="bob")
        with self.assertRaises(KeyError):
            runtime.renew_lease(
                actor_id="worker-service", task_id=bob_task.run_id,
                worker_id="bob-worker", expected_version=claimed.version,
                owner_id="alice",
            )
        with self.assertRaises(KeyError):
            runtime.complete(
                actor_id="worker-service", task_id=bob_task.run_id,
                worker_id="bob-worker", expected_version=claimed.version,
                result={"output": "not authorized"}, owner_id="alice",
            )
        self.assertEqual(self.store.get(bob_task.run_id).state, "running")
        completed = runtime.complete(
            actor_id="worker-service", task_id=bob_task.run_id,
            worker_id="bob-worker", expected_version=claimed.version,
            result={"output": "authorized"}, owner_id="bob",
        )
        self.assertEqual(completed.state, "succeeded")

    def test_supervisor_rejects_mismatched_claim_and_recovery_owners(self):
        worker = SpecialistTaskWorker(
            self.runtime, worker_id="alice-worker", service_actor_id="worker-service",
            handlers={"report-agent": lambda request: "Report: " + request},
            claim_owner_id="alice",
        )
        with self.assertRaisesRegex(ValueError, "must match"):
            WorkerSupervisor(self.runtime, worker, recovery_owner_id="bob")


    def test_dynamic_owner_revocation_stops_claiming_between_tasks(self):
        self.create_task("dynamic-owner-a")
        self.create_task("dynamic-owner-b")
        owner = ["alice"]
        def handler(request):
            owner[0] = None
            return "Report: " + request
        worker = SpecialistTaskWorker(
            self.runtime, worker_id="session-bound-worker",
            service_actor_id="worker-service",
            handlers={"report-agent": handler},
            owner_id_provider=lambda: owner[0],
        )
        report = WorkerSupervisor(
            self.runtime, worker, max_tasks_per_cycle=3,
        ).run_cycle()
        # The owner changed while the provider handler was in flight. The
        # worker must fence the output and leave the lease for recovery rather
        # than persisting a result under a revoked session.
        self.assertEqual(report.processed_count, 1)
        self.assertEqual(report.succeeded_count, 0)
        self.assertEqual(
            self.store.list_for_owner(owner_id="alice", state="running")[0].state,
            "running",
        )
        self.assertEqual(
            len(self.store.list_for_owner(owner_id="alice", state="queued")),
            1,
        )

    def test_supervisor_rejects_overlapping_worker_cycles(self):
        self.create_task("overlap")
        entered, release = Event(), Event()
        def handler(request):
            entered.set()
            self.assertTrue(release.wait(5))
            return "Report: " + request
        worker = SpecialistTaskWorker(
            self.runtime, worker_id="overlap-worker",
            service_actor_id="worker-service",
            handlers={"report-agent": handler},
        )
        supervisor = WorkerSupervisor(self.runtime, worker)
        errors = []
        thread = Thread(target=lambda: supervisor.run_cycle())
        thread.start()
        self.assertTrue(entered.wait(5))
        with self.assertRaisesRegex(RuntimeError, "already running"):
            supervisor.run_cycle()
        release.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())


    def test_parallel_workers_fence_all_inflight_results_after_session_revocation(self):
        first = self.create_task("parallel-session-revoke-a")
        second = self.create_task("parallel-session-revoke-b")
        owner = ["alice"]
        both_started = Event()
        started_lock = Lock()
        started_count = [0]
        release = Event()

        def handler(request):
            with started_lock:
                started_count[0] += 1
                if started_count[0] == 2:
                    both_started.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test did not release parallel handlers")
            return "must not persist after logout: " + request

        worker = SpecialistTaskWorker(
            self.runtime, worker_id="parallel-session-worker",
            service_actor_id="worker-service",
            handlers={"report-agent": handler},
            owner_id_provider=lambda: owner[0],
        )
        supervisor = WorkerSupervisor(
            self.runtime, worker, max_workers=2, max_tasks_per_cycle=2,
        )
        outcome = {}

        def run_cycle():
            outcome["report"] = supervisor.run_cycle()

        thread = Thread(target=run_cycle)
        thread.start()
        try:
            self.assertTrue(both_started.wait(timeout=5), "both parallel handlers did not start")
            owner[0] = None
        finally:
            release.set()
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive(), "parallel worker cycle did not finish")

        report = outcome["report"]
        self.assertEqual(report.processed_count, 2)
        self.assertEqual(report.succeeded_count, 0)
        self.assertEqual(report.failed_count, 0)
        for task_id in (first, second):
            persisted = self.store.get(task_id)
            self.assertEqual(persisted.state, "running")
            self.assertIsNone(persisted.result)
            self.assertNotIn(
                "task.completed",
                [event.kind for event in self.store.list_task_events(task_id)],
            )


    def test_shutdown_stops_parallel_claims_but_drains_inflight_tasks(self):
        first = self.create_task("shutdown-inflight-a")
        second = self.create_task("shutdown-inflight-b")
        third = self.create_task("shutdown-not-claimed")
        both_started = Event()
        release = Event()
        started_lock = Lock()
        started_count = [0]

        def handler(request):
            with started_lock:
                started_count[0] += 1
                if started_count[0] == 2:
                    both_started.set()
            if not release.wait(timeout=5):
                raise TimeoutError("test did not release in-flight handlers")
            return "Report: " + request

        worker = SpecialistTaskWorker(
            self.runtime, worker_id="shutdown-worker",
            service_actor_id="worker-service",
            handlers={"report-agent": handler},
        )
        supervisor = WorkerSupervisor(
            self.runtime, worker, max_tasks_per_cycle=3, max_workers=2,
        )
        stop = Event()
        outcome = {}
        thread = Thread(target=lambda: outcome.setdefault(
            "health", supervisor.run_forever(stop_event=stop),
        ))
        thread.start()
        try:
            self.assertTrue(both_started.wait(timeout=5), "both workers did not start")
            stop.set()
        finally:
            release.set()
        thread.join(timeout=10)

        self.assertFalse(thread.is_alive(), "supervisor did not stop after draining")
        health = outcome["health"]
        self.assertEqual(health.status, "stopped")
        self.assertEqual(health.stopped_reason, "stop_requested")
        self.assertEqual(health.processed_tasks, 2)
        self.assertEqual(health.succeeded_tasks, 2)
        self.assertEqual(self.store.get(first).state, "succeeded")
        self.assertEqual(self.store.get(second).state, "succeeded")
        self.assertEqual(self.store.get(third).state, "queued")


    def test_close_waits_for_active_cycle_and_rejects_new_work(self):
        self.create_task("shutdown-drain")
        entered, release, closed = Event(), Event(), Event()

        def handler(request):
            entered.set()
            self.assertTrue(release.wait(5))
            return "Report: " + request

        worker = SpecialistTaskWorker(
            self.runtime, worker_id="shutdown-worker",
            service_actor_id="worker-service",
            handlers={"report-agent": handler},
        )
        supervisor = WorkerSupervisor(self.runtime, worker)
        cycle_thread = Thread(target=supervisor.run_cycle)
        cycle_thread.start()
        self.assertTrue(entered.wait(2))

        close_thread = Thread(target=lambda: (supervisor.close(), closed.set()))
        close_thread.start()
        deadline = time.monotonic() + 2
        while not supervisor.closing and time.monotonic() < deadline:
            Event().wait(0.001)
        self.assertTrue(supervisor.closing, "shutdown did not fence new cycles")
        with self.assertRaisesRegex(RuntimeError, "supervisor is closed"):
            supervisor.run_cycle()
        self.assertFalse(closed.is_set(), "close must wait for the active cycle to drain")
        release.set()
        cycle_thread.join(5)
        close_thread.join(5)
        self.assertFalse(cycle_thread.is_alive())
        self.assertFalse(close_thread.is_alive())
        self.assertTrue(supervisor.closed)
        self.assertTrue(closed.is_set())
        with self.assertRaisesRegex(RuntimeError, "supervisor is closed"):
            supervisor.run_cycle()


    def test_close_wakes_run_forever_waiting_on_external_stop_event(self):
        worker = SpecialistTaskWorker(
            self.runtime, worker_id="shutdown-wakeup-worker",
            service_actor_id="worker-service",
            handlers={"report-agent": lambda request: "Report: " + request},
        )
        supervisor = WorkerSupervisor(self.runtime, worker)
        external_stop = Event()
        health_published = Event()
        outcome = {}

        def publish(health):
            if health.status == "running":
                health_published.set()

        thread = Thread(target=lambda: outcome.setdefault(
            "health",
            supervisor.run_forever(
                stop_event=external_stop,
                idle_interval_seconds=30,
                on_health=publish,
            ),
        ))
        thread.start()
        self.assertTrue(health_published.wait(2), "worker did not start")
        supervisor.close()
        thread.join(2)

        self.assertFalse(thread.is_alive(), "close did not wake the idle worker loop")
        self.assertTrue(supervisor.closed)
        self.assertEqual(outcome["health"].status, "stopped")
        self.assertEqual(outcome["health"].stopped_reason, "shutdown")


    def test_close_from_active_cycle_fails_fast_instead_of_deadlocking(self):
        self.create_task("self-close-guard")
        supervisor_holder = {}

        def handler(request):
            with self.assertRaisesRegex(RuntimeError, "active cycle"):
                supervisor_holder["supervisor"].close()
            return "shutdown request safely rejected"

        worker = SpecialistTaskWorker(
            self.runtime, worker_id="self-close-worker",
            service_actor_id="worker-service",
            handlers={"report-agent": handler},
        )
        supervisor = WorkerSupervisor(self.runtime, worker)
        supervisor_holder["supervisor"] = supervisor

        report = supervisor.run_cycle()

        self.assertEqual(report.succeeded_count, 1)
        self.assertFalse(supervisor.closed)


if __name__ == "__main__":
    unittest.main()

import multiprocessing
import os
import tempfile
import unittest
from pathlib import Path

from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.agent_health import AgentHealthStore
from automation.specialist_worker import SpecialistTaskWorker
from automation.task_runtime import TaskRuntime
from automation.worker_supervisor import WorkerSupervisor
from automation.workflow_store import WorkflowRunStore
from automation.worker_process_manager import WorkerProcessManager
from automation.posix_multiprocessing_worker_adapter import PosixMultiprocessingWorkerAdapter


class FakeStopEvent:
    def __init__(self):
        self.stopped = False

    def set(self):
        self.stopped = True

    def is_set(self):
        return self.stopped

    def wait(self, timeout):
        return self.stopped


class FakeReadyEvent:
    def __init__(self):
        self.ready = False
        self.on_wait = None

    def set(self):
        self.ready = True

    def wait(self, timeout):
        if self.on_wait is not None:
            callback, self.on_wait = self.on_wait, None
            callback()
        return self.ready


class FakeHandle:
    def __init__(self):
        self.alive = True
        self.join_calls = []

    def is_alive(self):
        if getattr(self, "fail_alive_check", False):
            raise RuntimeError("adapter liveness failure")
        return self.alive

    def join(self, timeout):
        self.join_calls.append(timeout)
        if (getattr(self, "stop_responsive", True)
                and getattr(self, "stop_event", None) and self.stop_event.stopped):
            self.alive = False


class FakeProcessAdapter:
    def __init__(self):
        self.handles = []
        self.exit_immediately = False
        self.fail_alive_check = False
        self.signal_ready = True
        self.exit_before_ready = False
        self.stop_responsive = True

    def create_stop_event(self):
        return FakeStopEvent()

    def create_ready_event(self):
        return FakeReadyEvent()

    def start(self, target, *, stop_event, ready_event, worker_id):
        handle = FakeHandle()
        handle.target = target
        handle.stop_event = stop_event
        handle.ready_event = ready_event
        handle.worker_id = worker_id
        if self.exit_immediately:
            handle.alive = False
        handle.fail_alive_check = self.fail_alive_check
        handle.stop_responsive = self.stop_responsive
        if self.exit_before_ready:
            ready_event.on_wait = lambda: setattr(handle, "alive", False)
        elif self.signal_ready and not self.exit_immediately:
            ready_event.set()
        self.handles.append(handle)
        return handle


class WorkerProcessManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.catalog = AgentManifestStore(str(root / "catalog.sqlite"))
        self.registry = AgentActivationRegistry(
            str(root / "activation.sqlite"), self.catalog,
            {"research": TrustedHandlerBinding(
                lambda value: value, frozenset({"research"}), frozenset(),
            )},
        )
        submitted = self.catalog.submit(owner_id="owner", manifest={
            "agent_id": "research", "name": "Research", "version": "1.0.0",
            "capabilities": ["research"], "action": "emit", "permissions": [],
        })
        approved = self.catalog.review(
            reviewer_id="admin", agent_id="research", version="1.0.0",
            expected_digest=submitted["digest"], approve=True,
        )
        self.digest = approved["digest"]
        self.registry.activate(
            actor_id="admin", agent_id="research", version="1.0.0",
            expected_digest=self.digest,
        )
        self.runtime = TaskRuntime(
            WorkflowRunStore(str(root / "tasks.sqlite")),
            authorize=lambda *_args: True,
        )
        self.worker = SpecialistTaskWorker(
            self.runtime, worker_id="research-worker", service_actor_id="worker",
            handlers={"research": lambda value: value},
            activation_registry=self.registry,
        )
        self.supervisor = WorkerSupervisor(
            self.runtime, self.worker,
            agent_health_store=AgentHealthStore(str(root / "health.sqlite")),
        )
        self.adapter = FakeProcessAdapter()
        self.manager = WorkerProcessManager(
            self.registry, self.adapter, readiness_timeout_seconds=0.1,
        )

    def test_start_uses_host_adapter_and_activation_enforced_supervisor(self):
        state = self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        self.assertEqual(state["status"], "running")
        self.assertEqual(len(self.adapter.handles), 1)
        self.assertTrue(callable(self.adapter.handles[0].target))
        self.assertIs(self.worker.activation_registry, self.registry)
        self.assertTrue(self.adapter.handles[0].ready_event.ready)

    def test_start_rejects_process_that_exits_before_start_returns(self):
        self.adapter.exit_immediately = True
        with self.assertRaisesRegex(RuntimeError, "worker_process_failed_to_start"):
            self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        self.assertEqual(self.manager.snapshot(), ())
        self.assertEqual(self.adapter.handles[0].join_calls, [0])

    def test_start_cleans_up_when_liveness_check_raises(self):
        self.adapter.fail_alive_check = True
        with self.assertRaisesRegex(RuntimeError, "worker_process_start_check_failed"):
            self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        handle = self.adapter.handles[0]
        self.assertTrue(handle.stop_event.stopped)
        self.assertEqual(handle.join_calls, [10.0])
        self.assertEqual(self.manager.snapshot(), ())

    def test_start_rejects_process_that_exits_before_readiness(self):
        self.adapter.exit_before_ready = True
        with self.assertRaisesRegex(RuntimeError, "worker_process_exited_before_ready"):
            self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        self.assertEqual(self.manager.snapshot(), ())

    def test_readiness_timeout_tracks_unresponsive_worker_for_follow_up_stop(self):
        self.adapter.signal_ready = False
        self.adapter.stop_responsive = False
        with self.assertRaisesRegex(TimeoutError, "worker_readiness_timeout"):
            self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        self.assertEqual(
            self.manager.snapshot(worker_id="research-worker")["status"],
            "starting_failed_stopping",
        )
        self.assertTrue(self.adapter.handles[0].stop_event.stopped)
        self.adapter.handles[0].stop_responsive = True
        self.assertEqual(
            self.manager.request_stop(worker_id="research-worker")["status"], "stopped",
        )

    @unittest.skipUnless(
        os.name == "posix" and "fork" in multiprocessing.get_all_start_methods(),
        "POSIX fork integration only",
    )
    def test_real_posix_child_reports_supervisor_readiness_and_stops(self):
        manager = WorkerProcessManager(
            self.registry, PosixMultiprocessingWorkerAdapter(),
            readiness_timeout_seconds=5.0,
        )
        state = manager.start(
            worker_id="research-worker", supervisor=self.supervisor,
        )
        self.assertEqual(state["status"], "running")
        stopped = manager.request_stop(worker_id="research-worker")
        self.assertEqual(stopped["status"], "stopped")
        self.assertTrue(stopped["graceful"])

    def test_start_rejects_worker_without_activation_registry(self):
        legacy = SpecialistTaskWorker(
            self.runtime, worker_id="legacy-worker", service_actor_id="worker",
            handlers={"research": lambda value: value},
        )
        supervisor = WorkerSupervisor(self.runtime, legacy)
        with self.assertRaisesRegex(ValueError, "worker_activation_registry_mismatch"):
            self.manager.start(worker_id="legacy-worker", supervisor=supervisor)
        self.assertEqual(self.adapter.handles, [])

    def test_start_fails_closed_for_unactivated_specialist(self):
        self.registry.deactivate(
            actor_id="admin", agent_id="research", expected_version="1.0.0",
            expected_digest=self.digest,
        )
        with self.assertRaisesRegex(ValueError, "worker_agent_not_activatable"):
            self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        self.assertEqual(self.adapter.handles, [])

    def test_duplicate_start_is_rejected_and_stop_is_cooperative(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        with self.assertRaisesRegex(ValueError, "worker_already_managed"):
            self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        stopped = self.manager.request_stop(worker_id="research-worker")
        self.assertEqual(stopped, {
            "worker_id": "research-worker", "status": "stopped", "graceful": True,
        })
        self.assertTrue(self.adapter.handles[0].stop_event.stopped)
        self.assertEqual(self.manager.snapshot(worker_id="research-worker")["status"], "not_managed")

    def test_exited_processes_are_pruned_without_restart(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        self.adapter.handles[0].alive = False
        self.assertEqual(self.manager.prune_exited(), ("research-worker",))
        self.assertEqual(self.adapter.handles, [self.adapter.handles[0]])
        self.assertEqual(self.manager.snapshot(), ())


if __name__ == "__main__":
    unittest.main()

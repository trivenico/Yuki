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


class FakeStopEvent:
    def __init__(self):
        self.stopped = False

    def set(self):
        self.stopped = True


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
        if (getattr(self, "stop_event", None) and self.stop_event.stopped
                and not getattr(self, "defer_stop", False)):
            self.alive = False


class FakeProcessAdapter:
    def __init__(self):
        self.handles = []
        self.exit_immediately = False
        self.fail_alive_check = False

    def create_stop_event(self):
        return FakeStopEvent()

    def start(self, target, *, stop_event, worker_id):
        handle = FakeHandle()
        handle.target = target
        handle.stop_event = stop_event
        handle.worker_id = worker_id
        if self.exit_immediately:
            handle.alive = False
        handle.fail_alive_check = self.fail_alive_check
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
        self.manager = WorkerProcessManager(self.registry, self.adapter)

    def test_start_uses_host_adapter_and_activation_enforced_supervisor(self):
        state = self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        self.assertEqual(state["status"], "running")
        self.assertEqual(len(self.adapter.handles), 1)
        self.assertTrue(callable(self.adapter.handles[0].target))
        self.assertIs(self.worker.activation_registry, self.registry)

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

    def test_stop_timeout_retains_handle_for_a_later_cooperative_retry(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        handle = self.adapter.handles[0]
        handle.defer_stop = True

        first = self.manager.request_stop(worker_id="research-worker")
        self.assertEqual(first, {
            "worker_id": "research-worker", "status": "stopping", "graceful": False,
        })
        self.assertEqual(self.manager.snapshot(worker_id="research-worker")["status"], "running")
        self.assertEqual(len(handle.join_calls), 1)

        handle.defer_stop = False
        second = self.manager.request_stop(worker_id="research-worker")
        self.assertEqual(second, {
            "worker_id": "research-worker", "status": "stopped", "graceful": True,
        })
        self.assertEqual(len(handle.join_calls), 2)
        self.assertEqual(self.manager.snapshot(worker_id="research-worker")["status"], "not_managed")

    def test_join_exception_retains_handle_for_a_later_shutdown_retry(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        handle = self.adapter.handles[0]
        original_join = handle.join
        attempts = {"count": 0}

        def flaky_join(timeout):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("temporary join failure")
            original_join(timeout)

        handle.join = flaky_join
        with self.assertRaisesRegex(RuntimeError, "temporary join failure"):
            self.manager.request_stop(worker_id="research-worker")

        self.assertEqual(self.manager.snapshot(worker_id="research-worker")["status"], "running")
        self.assertTrue(handle.stop_event.stopped)

        stopped = self.manager.request_stop(worker_id="research-worker")
        self.assertEqual(stopped, {
            "worker_id": "research-worker", "status": "stopped", "graceful": True,
        })
        self.assertEqual(attempts["count"], 2)
        self.assertEqual(self.manager.snapshot(worker_id="research-worker")["status"], "not_managed")

    def test_shutdown_liveness_check_exception_retains_handle_for_retry(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        handle = self.adapter.handles[0]
        handle.fail_alive_check = True

        with self.assertRaisesRegex(RuntimeError, "adapter liveness failure"):
            self.manager.request_stop(worker_id="research-worker")

        self.assertEqual(len(self.manager.snapshot()), 1)
        self.assertEqual(
            self.manager.snapshot(worker_id="research-worker")["status"], "unknown",
        )
        self.assertTrue(handle.stop_event.stopped)

        handle.fail_alive_check = False
        stopped = self.manager.request_stop(worker_id="research-worker")
        self.assertEqual(stopped, {
            "worker_id": "research-worker", "status": "stopped", "graceful": True,
        })
        self.assertEqual(self.manager.snapshot(), ())

    def test_stop_signal_exception_retains_handle_for_a_later_retry(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        handle = self.adapter.handles[0]
        stop_event = handle.stop_event
        original_set = stop_event.set
        attempts = {"count": 0}

        def flaky_set():
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise RuntimeError("temporary stop signal failure")
            original_set()

        stop_event.set = flaky_set
        with self.assertRaisesRegex(RuntimeError, "temporary stop signal failure"):
            self.manager.request_stop(worker_id="research-worker")

        self.assertEqual(self.manager.snapshot(worker_id="research-worker")["status"], "running")
        stop_event.set = original_set
        stopped = self.manager.request_stop(worker_id="research-worker")
        self.assertEqual(stopped, {
            "worker_id": "research-worker", "status": "stopped", "graceful": True,
        })
        self.assertEqual(attempts["count"], 1)
        self.assertEqual(self.manager.snapshot(), ())

    def test_prune_retains_handle_when_liveness_is_unknown(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        handle = self.adapter.handles[0]
        handle.fail_alive_check = True

        self.assertEqual(self.manager.prune_exited(), ())
        self.assertEqual(len(self.manager.snapshot()), 1)
        self.assertEqual(
            self.manager.snapshot(worker_id="research-worker")["status"], "unknown",
        )

        handle.fail_alive_check = False
        handle.alive = False
        self.assertEqual(self.manager.prune_exited(), ("research-worker",))
        self.assertEqual(self.manager.snapshot(), ())

    def test_exited_processes_are_pruned_without_restart(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        self.adapter.handles[0].alive = False
        self.assertEqual(self.manager.prune_exited(), ("research-worker",))
        self.assertEqual(self.adapter.handles, [self.adapter.handles[0]])
        self.assertEqual(self.manager.snapshot(), ())


if __name__ == "__main__":
    unittest.main()

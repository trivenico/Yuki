import tempfile
import unittest
from threading import Event, Thread
from pathlib import Path

from automation.agent_activation import AgentActivationRegistry, TrustedHandlerBinding
from automation.agent_catalog import AgentManifestStore
from automation.agent_health import AgentHealthStore
from automation.specialist_worker import SpecialistTaskWorker
from automation.task_runtime import TaskRuntime
from automation.worker_process_manager import WorkerProcessManager
from automation.worker_supervisor import WorkerSupervisor
from automation.workflow_store import WorkflowRunStore


class FakeStopEvent:
    def __init__(self):
        self._event = Event()

    @property
    def stopped(self):
        return self._event.is_set()

    def set(self):
        self._event.set()

    def is_set(self):
        return self._event.is_set()

    def wait(self, timeout=None):
        return self._event.wait(timeout)


class FakeHandle:
    def __init__(self, event, *, thread=None, ignore_stop=False, alive=True):
        self.event = event
        self.thread = thread
        self.ignore_stop = ignore_stop
        self.alive = alive
        self.join_calls = []

    def is_alive(self):
        return self.thread.is_alive() if self.thread is not None else self.alive

    def join(self, timeout):
        self.join_calls.append(timeout)
        if self.thread is not None:
            self.thread.join(timeout)
        elif self.event.stopped and not self.ignore_stop:
            self.alive = False


class FakeProcessAdapter:
    def __init__(self, *, start_alive=True, ready=True, stop_responsive=True):
        self.start_alive = start_alive
        self.ready = ready
        self.stop_responsive = stop_responsive
        self.handles = []
        self.ready_events = []

    def create_stop_event(self):
        return FakeStopEvent()

    def create_ready_event(self):
        event = Event()
        self.ready_events.append(event)
        return event

    def start(self, target, *, stop_event, ready_event, worker_id):
        if not self.start_alive:
            handle = FakeHandle(stop_event, alive=False)
        elif self.ready:
            # Readiness must come from the supervisor's real on_health callback.
            thread = Thread(target=target, daemon=True)
            handle = FakeHandle(stop_event, thread=thread)
            thread.start()
        else:
            # Simulate a live child that has not entered its bootstrap yet.
            handle = FakeHandle(
                stop_event, ignore_stop=not self.stop_responsive, alive=True,
            )
        handle.worker_id = worker_id
        self.handles.append(handle)
        return handle


class WorkerProcessManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.catalog = AgentManifestStore(str(root / "catalog.sqlite"))
        self.registry = AgentActivationRegistry(
            str(root / "activation.sqlite"),
            self.catalog,
            {
                "research": TrustedHandlerBinding(
                    lambda value: value,
                    frozenset({"research"}),
                    frozenset(),
                )
            },
        )
        submitted = self.catalog.submit(
            owner_id="owner",
            manifest={
                "agent_id": "research",
                "name": "Research",
                "version": "1.0.0",
                "capabilities": ["research"],
                "action": "emit",
                "permissions": [],
            },
        )
        approved = self.catalog.review(
            reviewer_id="admin",
            agent_id="research",
            version="1.0.0",
            expected_digest=submitted["digest"],
            approve=True,
        )
        self.digest = approved["digest"]
        self.registry.activate(
            actor_id="admin",
            agent_id="research",
            version="1.0.0",
            expected_digest=self.digest,
            expected_active_version=None,
        )
        self.runtime = TaskRuntime(
            WorkflowRunStore(str(root / "tasks.sqlite")),
            authorize=lambda *_args: True,
        )
        self.worker = SpecialistTaskWorker(
            self.runtime,
            worker_id="research-worker",
            service_actor_id="worker",
            handlers={"research": lambda value: value},
            activation_registry=self.registry,
            owner_id_provider=lambda: "owner",
        )
        self.supervisor = WorkerSupervisor(
            self.runtime,
            self.worker,
            agent_health_store=AgentHealthStore(str(root / "health.sqlite")),
        )
        self.adapter = FakeProcessAdapter()
        self.manager = WorkerProcessManager(self.registry, self.adapter)

    def test_start_requires_exact_registry_and_active_trusted_handler(self):
        state = self.manager.start(
            worker_id="research-worker", supervisor=self.supervisor
        )
        self.addCleanup(self.manager.request_stop, worker_id="research-worker")
        self.assertEqual(state["status"], "running")
        self.assertEqual(len(self.adapter.handles), 1)
        self.assertIs(self.worker.activation_registry, self.registry)

    def test_rejects_worker_without_activation_registry_before_process_creation(self):
        legacy = SpecialistTaskWorker(
            self.runtime,
            worker_id="legacy-worker",
            service_actor_id="worker",
            handlers={"research": lambda value: value},
        )
        supervisor = WorkerSupervisor(self.runtime, legacy)
        with self.assertRaisesRegex(ValueError, "worker_activation_registry_mismatch"):
            self.manager.start(worker_id="legacy-worker", supervisor=supervisor)
        self.assertEqual(self.adapter.handles, [])

    def test_rejects_inactive_agent_before_process_creation(self):
        self.registry.deactivate(
            actor_id="admin",
            agent_id="research",
            expected_version="1.0.0",
            expected_digest=self.digest,
        )
        with self.assertRaisesRegex(ValueError, "worker_agent_not_activatable"):
            self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        self.assertEqual(self.adapter.handles, [])

    def test_rechecks_activation_after_host_event_creation(self):
        manager = self.manager
        original_create_stop_event = self.adapter.create_stop_event

        class RevokingAdapter(FakeProcessAdapter):
            def create_stop_event(inner_self):
                event = original_create_stop_event()
                self.registry.deactivate(
                    actor_id="admin",
                    agent_id="research",
                    expected_version="1.0.0",
                    expected_digest=self.digest,
                )
                return event

        adapter = RevokingAdapter()
        manager.process_adapter = adapter
        with self.assertRaisesRegex(ValueError, "worker_agent_not_activatable"):
            manager.start(worker_id="research-worker", supervisor=self.supervisor)
        self.assertEqual(adapter.handles, [])
        self.assertEqual(manager.snapshot(worker_id="research-worker")["status"], "not_managed")

    def test_duplicate_start_and_cooperative_stop(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        with self.assertRaisesRegex(ValueError, "worker_already_managed"):
            self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        stopped = self.manager.request_stop(worker_id="research-worker")
        self.assertEqual(stopped["status"], "stopped")
        self.assertTrue(self.adapter.handles[0].event.stopped)
        self.assertEqual(
            self.manager.snapshot(worker_id="research-worker")["status"],
            "not_managed",
        )

    def test_shutdown_join_does_not_block_other_health_snapshots(self):
        manager = self.manager
        manager.start(worker_id="research-worker", supervisor=self.supervisor)
        original_handle, stop_event = manager._handles["research-worker"]
        join_entered = Event()
        allow_join = Event()

        class BlockingJoinHandle:
            def is_alive(self):
                return original_handle.is_alive()

            def join(self, timeout):
                join_entered.set()
                allow_join.wait(1.0)
                original_handle.join(timeout)

        manager._handles["research-worker"] = (BlockingJoinHandle(), stop_event)
        stop_thread = Thread(
            target=lambda: manager.request_stop(worker_id="research-worker")
        )
        stop_thread.start()
        try:
            self.assertTrue(join_entered.wait(1.0))
            snapshot_done = Event()
            def take_snapshot():
                manager.snapshot()
                snapshot_done.set()
            snapshot_thread = Thread(target=take_snapshot)
            snapshot_thread.start()
            self.assertTrue(
                snapshot_done.wait(0.5),
                "health snapshot blocked behind worker shutdown join",
            )
            snapshot_thread.join(1.0)
        finally:
            allow_join.set()
            stop_thread.join(1.0)
        self.assertFalse(stop_thread.is_alive())
    def test_immediate_process_exit_fails_startup(self):
        manager = WorkerProcessManager(self.registry, FakeProcessAdapter(start_alive=False))
        with self.assertRaisesRegex(RuntimeError, "worker_process_failed_to_start"):
            manager.start(worker_id="research-worker", supervisor=self.supervisor)
        self.assertEqual(manager.snapshot(), ())

    def test_readiness_timeout_requests_stop_and_tracks_unresponsive_process(self):
        adapter = FakeProcessAdapter(ready=False, stop_responsive=False)
        manager = WorkerProcessManager(
            self.registry, adapter, readiness_timeout_seconds=0.1,
            readiness_poll_seconds=0.02, join_timeout_seconds=0.1,
        )
        with self.assertRaisesRegex(TimeoutError, "worker_readiness_timeout"):
            manager.start(worker_id="research-worker", supervisor=self.supervisor)
        self.assertTrue(adapter.handles[0].event.stopped)
        self.assertEqual(
            manager.snapshot(worker_id="research-worker")["status"],
            "starting_failed_stopping",
        )
        adapter.handles[0].alive = False
        stopped = manager.request_stop(worker_id="research-worker")
        self.assertEqual(stopped["status"], "stopped")

    def test_rejects_non_finite_readiness_timeouts(self):
        for value in (True, float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    WorkerProcessManager(
                        self.registry, self.adapter,
                        readiness_timeout_seconds=value,
                    )

    def test_startup_wait_does_not_block_health_snapshot(self):
        adapter = FakeProcessAdapter(ready=False)
        manager = WorkerProcessManager(
            self.registry, adapter, readiness_timeout_seconds=2.0,
            readiness_poll_seconds=0.02,
        )
        errors = []

        def start_worker():
            try:
                manager.start(worker_id="research-worker", supervisor=self.supervisor)
            except Exception as exc:
                errors.append(exc)

        thread = Thread(target=start_worker)
        thread.start()
        try:
            for _ in range(100):
                if adapter.ready_events:
                    break
                Event().wait(0.01)
            self.assertTrue(adapter.ready_events)
            self.assertEqual(
                manager.snapshot(worker_id="research-worker")["status"],
                "starting",
            )
            adapter.ready_events[0].set()
            thread.join(1.0)
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, [])
            self.assertEqual(
                manager.snapshot(worker_id="research-worker")["status"],
                "running",
            )
        finally:
            if thread.is_alive():
                adapter.ready_events[0].set()
                thread.join(1.0)

    def test_ready_startup_health_probe_does_not_hold_manager_lock(self):
        manager = WorkerProcessManager(
            self.registry, FakeProcessAdapter(ready=True),
            readiness_timeout_seconds=2.0,
        )
        probe_count = {"value": 0}
        snapshot_completed = Event()
        probe_result = {}

        class ObservingHandle:
            def __init__(self, thread):
                self.thread = thread

            def is_alive(self):
                probe_count["value"] += 1
                if probe_count["value"] == 3:
                    observer = Thread(
                        target=lambda: (
                            manager.snapshot(worker_id="unmanaged-worker"),
                            snapshot_completed.set(),
                        )
                    )
                    observer.start()
                    probe_result["responsive"] = snapshot_completed.wait(0.5)
                    observer.join(1.0)
                return self.thread.is_alive()

            def join(self, timeout):
                self.thread.join(timeout)

        class ObservingAdapter(FakeProcessAdapter):
            def start(self, target, *, stop_event, ready_event, worker_id):
                thread = Thread(target=target, daemon=True)
                handle = ObservingHandle(thread)
                thread.start()
                return handle

        manager.process_adapter = ObservingAdapter(ready=True)
        result = manager.start(
            worker_id="research-worker", supervisor=self.supervisor,
        )
        self.assertEqual(result["status"], "running")
        self.assertTrue(
            probe_result.get("responsive"),
            "ready-startup health probe held the manager lock",
        )
        manager.request_stop(worker_id="research-worker")

    def test_blocking_stop_event_does_not_hold_manager_lock(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        original_handle, original_stop_event = self.manager._handles["research-worker"]
        entered = Event()
        release = Event()

        class BlockingStopEvent(FakeStopEvent):
            def set(self):
                entered.set()
                release.wait(5.0)
                super().set()

        class ImmediateHandle:
            def is_alive(self):
                return False

            def join(self, timeout):
                return None

        stop_event = BlockingStopEvent()
        self.manager._handles["research-worker"] = (ImmediateHandle(), stop_event)
        stop_done = Event()
        stop_thread = Thread(
            target=lambda: (self.manager.request_stop(worker_id="research-worker"), stop_done.set())
        )
        stop_thread.start()
        try:
            self.assertTrue(entered.wait(1.0))
            snapshot_done = Event()
            snapshot_thread = Thread(
                target=lambda: (
                    self.manager.snapshot(worker_id="unmanaged-worker"),
                    snapshot_done.set(),
                )
            )
            snapshot_thread.start()
            self.assertTrue(
                snapshot_done.wait(0.5),
                "blocking stop-event IPC held the manager-wide lock",
            )
            snapshot_thread.join(1.0)
        finally:
            release.set()
            stop_thread.join(2.0)
            # The original fake worker is separate from the stop-event stub.
            original_stop_event.set()
            original_handle.join(1.0)
        self.assertTrue(stop_done.is_set())
        self.assertFalse(stop_thread.is_alive())

    def test_slow_process_health_probe_does_not_block_other_snapshots(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        original_handle, stop_event = self.manager._handles["research-worker"]
        self.addCleanup(original_handle.join, 1.0)
        self.addCleanup(stop_event.set)
        probe_entered = Event()
        allow_probe = Event()

        class BlockingHealthHandle:
            def is_alive(self):
                probe_entered.set()
                allow_probe.wait(1.0)
                return original_handle.is_alive()

            def join(self, timeout):
                original_handle.join(timeout)

        self.manager._handles["research-worker"] = (BlockingHealthHandle(), stop_event)
        first_done = Event()
        first = Thread(target=lambda: (self.manager.snapshot(worker_id="research-worker"), first_done.set()))
        first.start()
        try:
            self.assertTrue(probe_entered.wait(1.0))
            second_done = Event()
            second = Thread(target=lambda: (self.manager.snapshot(worker_id="unmanaged-worker"), second_done.set()))
            second.start()
            self.assertTrue(
                second_done.wait(0.5),
                "a slow process health probe blocked an unrelated snapshot",
            )
            second.join(1.0)
        finally:
            allow_probe.set()
            first.join(1.0)
        self.assertTrue(first_done.is_set())
        self.assertFalse(first.is_alive())

    def test_prune_process_health_probe_does_not_hold_manager_lock(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        original_handle, stop_event = self.manager._handles["research-worker"]
        probe_entered = Event()
        allow_probe = Event()

        class BlockingHealthHandle:
            def is_alive(self):
                probe_entered.set()
                allow_probe.wait(1.0)
                return False

            def join(self, timeout):
                original_handle.join(timeout)

        self.manager._handles["research-worker"] = (BlockingHealthHandle(), stop_event)
        prune_done = Event()
        prune = Thread(target=lambda: (self.manager.prune_exited(), prune_done.set()))
        prune.start()
        try:
            self.assertTrue(probe_entered.wait(1.0))
            snapshot_done = Event()
            snapshot = Thread(target=lambda: (self.manager.snapshot(worker_id="unmanaged-worker"), snapshot_done.set()))
            snapshot.start()
            self.assertTrue(
                snapshot_done.wait(0.5),
                "process pruning held the manager lock during a health probe",
            )
            snapshot.join(1.0)
        finally:
            allow_probe.set()
            prune.join(1.0)
            # The fake health handle reports exit but does not stop the real
            # worker thread created by FakeProcessAdapter.
            stop_event.set()
            original_handle.join(1.0)
        self.assertTrue(prune_done.is_set())
        self.assertFalse(prune.is_alive())

    def test_request_stop_does_not_compare_replaced_host_handle_under_lock(self):
        join_entered = Event()
        release_join = Event()

        class BlockingHandle:
            def is_alive(self):
                return False

            def join(self, timeout):
                join_entered.set()
                release_join.wait(2)

        class HostileEqualityHandle:
            def is_alive(self):
                return True

            def join(self, timeout):
                return None

            def __eq__(self, other):
                raise AssertionError("host handle equality must not run under manager lock")

        original = BlockingHandle()
        stop_event = FakeStopEvent()
        self.manager._handles["research-worker"] = (original, stop_event)
        result = {}
        errors = []

        def stop():
            try:
                result["value"] = self.manager.request_stop(worker_id="research-worker")
            except Exception as exc:
                errors.append(exc)

        thread = Thread(target=stop)
        thread.start()
        self.assertTrue(join_entered.wait(1))
        replacement = (HostileEqualityHandle(), FakeStopEvent())
        self.manager._handles["research-worker"] = replacement
        release_join.set()
        thread.join(2)

        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(result["value"]["status"], "stopped")
        self.assertIs(self.manager._handles["research-worker"], replacement)

    def test_request_stop_retains_worker_when_post_join_health_probe_fails(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        original_handle, stop_event = self.manager._handles["research-worker"]

        class FailingPostJoinHandle:
            def __init__(self):
                self.probes = 0

            def is_alive(self):
                self.probes += 1
                raise OSError("temporary process query failure")

            def join(self, timeout):
                original_handle.join(timeout)

        self.manager._handles["research-worker"] = (
            FailingPostJoinHandle(), stop_event,
        )
        result = self.manager.request_stop(worker_id="research-worker")
        self.assertEqual(result["status"], "health_check_failed")
        self.assertFalse(result["graceful"])
        self.assertIn("research-worker", self.manager._handles)

    def test_snapshot_reports_uncertain_health_probe_without_losing_worker(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        original_handle, stop_event = self.manager._handles["research-worker"]
        self.addCleanup(original_handle.join, 1.0)
        self.addCleanup(stop_event.set)

        class FailingHealthHandle:
            def is_alive(self):
                raise OSError("temporary process query failure")

            def join(self, timeout):
                original_handle.join(timeout)

        self.manager._handles["research-worker"] = (FailingHealthHandle(), stop_event)
        self.assertEqual(
            self.manager.snapshot(worker_id="research-worker"),
            {"worker_id": "research-worker", "status": "health_check_failed"},
        )
        self.assertEqual(
            self.manager.snapshot(),
            ({"worker_id": "research-worker", "status": "health_check_failed"},),
        )
        self.assertIn("research-worker", self.manager._handles)

    def test_prune_retains_worker_when_health_probe_fails(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        original_handle, stop_event = self.manager._handles["research-worker"]
        # The adapter starts a real daemon thread; stop it even though the
        # health probe under test deliberately fails.
        self.addCleanup(original_handle.join, 1.0)
        self.addCleanup(stop_event.set)

        class FailingHealthHandle:
            def is_alive(self):
                raise OSError("temporary process query failure")

            def join(self, timeout):
                original_handle.join(timeout)

        self.manager._handles["research-worker"] = (FailingHealthHandle(), stop_event)
        self.assertEqual(self.manager.prune_exited(), ())
        self.assertIn("research-worker", self.manager._handles)

    def test_exited_handles_are_pruned_without_restart(self):
        self.manager.start(worker_id="research-worker", supervisor=self.supervisor)
        handle = self.adapter.handles[0]
        handle.event.set()
        handle.join(1.0)
        self.assertEqual(self.manager.prune_exited(), ("research-worker",))
        self.assertEqual(len(self.adapter.handles), 1)
        self.assertEqual(self.manager.snapshot(), ())


if __name__ == "__main__":
    unittest.main()

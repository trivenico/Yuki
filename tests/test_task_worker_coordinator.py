import tempfile
import time
import unittest
from pathlib import Path

from core.task_worker_coordinator import RetryableTaskError, TaskWorkerCoordinator
from yuki_agent_runtime import TaskStore


class TaskWorkerCoordinatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = TaskStore(Path(self.temp.name) / "tasks.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def _task(self, task_type="read_only"):
        return self.store.submit(
            task_type, {"value": "payload"}, approval_required=False
        )


    def test_task_plan_recovery_preserves_only_sanitized_error_type(self):
        task = self.store.submit(
            "agent", {"task_plan": {"schema_version": 1, "steps": []}},
            approval_required=False,
        )

        def handler(_claimed, *, cancel_check, on_event):
            return {
                "status": "recovery_required",
                "reason": "dispatch_preparation_failed_after_intent",
                "error_type": "OSError",
                "message": "must never be exposed",
            }

        worker = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-plan-recovery",
            handlers={"agent": handler},
        )
        result = worker.run_once()
        self.assertEqual(result["status"], "recovery_required")
        self.assertEqual(result["error_type"], "OSError")
        self.assertNotIn("message", result)
        self.assertNotIn("must never be exposed", repr(result))
        self.assertEqual(self.store.get(task["id"])["status"], "running")

    def test_task_plan_recovery_rejects_unbounded_error_type(self):
        task = self.store.submit(
            "agent", {"task_plan": {"schema_version": 1, "steps": []}},
            approval_required=False,
        )
        worker = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-plan-recovery-invalid",
            handlers={"agent": lambda *_args, **_kwargs: {
                "status": "recovery_required", "error_type": "OSError\nsecret",
            }},
        )
        result = worker.run_once()
        self.assertEqual(result["status"], "recovery_required")
        self.assertNotIn("error_type", result)
        self.assertEqual(self.store.get(task["id"])["status"], "running")

    def test_runs_only_registered_handler_and_persists_result(self):
        task = self._task()
        invoked = []

        def handler(claimed, *, cancel_check, on_event):
            invoked.append(claimed["payload"]["value"])
            self.assertFalse(cancel_check())
            on_event("agent.started", {"user_chars": 5, "tool_count": 0})
            return {"processed": True}

        worker = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-a",
            handlers={"read_only": handler},
        )
        result = worker.run_once()
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(invoked, ["payload"])
        self.assertEqual(self.store.get(task["id"])["result"], {"processed": True})
        self.assertIn("agent.started", [e["event"] for e in self.store.events(task["id"])])

    def test_stale_worker_cannot_complete_after_same_label_reclaims_lease(self):
        task = self._task()
        stale_worker_ids = []
        replacement_results = []

        def replacement_handler(claimed, *, cancel_check, on_event):
            replacement_results.append(claimed["worker_id"])
            return {"owner": "replacement"}

        replacement = TaskWorkerCoordinator(
            task_store=self.store, worker_id="shared-worker",
            handlers={"read_only": replacement_handler},
        )

        def original_handler(claimed, *, cancel_check, on_event):
            stale_worker_ids.append(claimed["worker_id"])
            with self.store._session() as db:
                db.execute(
                    "UPDATE agent_tasks SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE id=?",
                    (claimed["id"],),
                )
            replacement_result = replacement.run_once()
            self.assertEqual(replacement_result["status"], "succeeded")
            with self.assertRaisesRegex(ValueError, "not owned"):
                self.store.complete(claimed["id"], claimed["worker_id"], {"owner": "stale"})
            return {"owner": "stale"}

        original = TaskWorkerCoordinator(
            task_store=self.store, worker_id="shared-worker",
            handlers={"read_only": original_handler},
        )
        result = original.run_once()
        self.assertEqual(result["status"], "succeeded")
        self.assertNotEqual(stale_worker_ids[0], replacement_results[0])
        stored = self.store.get(task["id"])
        self.assertEqual(stored["status"], "succeeded")
        self.assertEqual(stored["result"], {"owner": "replacement"})

    def test_unknown_task_type_fails_without_executing_payload(self):
        task = self._task("untrusted_task_type")
        invoked = []
        worker = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-a",
            handlers={"read_only": lambda *_args, **_kwargs: invoked.append(True)},
        )
        result = worker.run_once()
        self.assertEqual(result["reason"], "unregistered_task_type")
        self.assertEqual(invoked, [])
        self.assertEqual(self.store.get(task["id"])["status"], "failed")

    def test_cancellation_committed_before_terminal_completion_wins_race(self):
        task = self._task()
        original_complete = self.store.complete

        def cancel_then_complete(task_id, worker_id, result):
            # Simulate cancellation arriving after the coordinator's final
            # cancellation poll but before TaskStore's terminal transaction.
            self.store.cancel(task_id, requested_by="owner")
            return original_complete(task_id, worker_id, result)

        self.store.complete = cancel_then_complete
        try:
            worker = TaskWorkerCoordinator(
                task_store=self.store, worker_id="worker-cancel-before-commit",
                handlers={"read_only": lambda *_args, **_kwargs: {"should_not_persist": True}},
            )
            outcome = worker.run_once()
        finally:
            self.store.complete = original_complete

        stored = self.store.get(task["id"])
        self.assertEqual(outcome["status"], "cancelled")
        self.assertEqual(stored["status"], "cancelled")
        self.assertIsNone(stored["result"])
        events = [event["event"] for event in self.store.events(task["id"])]
        self.assertLess(events.index("cancellation_requested"),
                        events.index("cancellation_acknowledged"))

    def test_terminal_completion_committed_before_cancellation_wins_race(self):
        task = self._task()
        original_complete = self.store.complete

        def complete_then_cancel(task_id, worker_id, result):
            # The terminal transaction is the linearization point: a later
            # cancellation request must not rewrite an already committed result.
            completed = original_complete(task_id, worker_id, result)
            self.store.cancel(task_id, requested_by="owner")
            return completed

        self.store.complete = complete_then_cancel
        try:
            worker = TaskWorkerCoordinator(
                task_store=self.store, worker_id="worker-complete-before-cancel",
                handlers={"read_only": lambda *_args, **_kwargs: {"committed": True}},
            )
            outcome = worker.run_once()
        finally:
            self.store.complete = original_complete

        stored = self.store.get(task["id"])
        self.assertEqual(outcome["status"], "succeeded")
        self.assertEqual(stored["status"], "succeeded")
        self.assertEqual(stored["result"], {"committed": True})
        self.assertFalse(stored["cancel_requested"])

    def test_cooperative_cancellation_is_acknowledged(self):
        task = self._task()

        def handler(claimed, *, cancel_check, on_event):
            self.store.cancel(claimed["id"], requested_by="owner")
            self.assertTrue(cancel_check())
            return {"must_not_persist": True}

        worker = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-a",
            handlers={"read_only": handler},
        )
        result = worker.run_once()
        self.assertEqual(result["status"], "cancelled")
        self.assertIsNone(self.store.get(task["id"])["result"])

    def test_handler_exception_is_not_automatically_retried(self):
        task = self._task()

        def handler(_claimed, *, cancel_check, on_event):
            raise RuntimeError("do not persist exception message")

        worker = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-a",
            handlers={"read_only": handler},
        )
        result = worker.run_once()
        stored = self.store.get(task["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(stored["attempts"], 1)
        self.assertNotIn("do not persist", stored["error"])


    def test_background_heartbeat_keeps_long_handler_lease_alive(self):
        task = self._task()

        def handler(claimed, *, cancel_check, on_event):
            time.sleep(1.2)
            self.assertFalse(cancel_check())
            return {"alive": True}

        worker = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-a",
            handlers={"read_only": handler}, lease_seconds=1,
        )
        result = worker.run_once()
        self.assertEqual(result["status"], "succeeded")
        names = [event["event"] for event in self.store.events(task["id"])]
        self.assertIn("heartbeat", names)

    def test_heartbeat_thread_is_joined_through_store_busy_window(self):
        import threading
        from unittest.mock import patch

        task = self._task()
        heartbeat_entered = threading.Event()
        heartbeat_threads = []
        original_heartbeat = self.store.heartbeat
        original_start = threading.Thread.start

        def delayed_heartbeat(*args, **kwargs):
            heartbeat_entered.set()
            # Model a store operation blocked longer than the old one-second
            # cleanup join, but shorter than the configured SQLite busy window.
            time.sleep(1.5)
            return original_heartbeat(*args, **kwargs)

        def capture_start(thread, *args, **kwargs):
            if thread.name.startswith("yuki-task-lease-"):
                heartbeat_threads.append(thread)
            return original_start(thread, *args, **kwargs)

        self.store.heartbeat = delayed_heartbeat
        try:
            worker = TaskWorkerCoordinator(
                task_store=self.store, worker_id="worker-heartbeat-cleanup",
                handlers={"read_only": lambda *_args, **_kwargs: (
                    time.sleep(0.45) or {"finished": True}
                )},
                lease_seconds=1,
            )
            with patch.object(threading.Thread, "start", new=capture_start):
                result = worker.run_once()
        finally:
            self.store.heartbeat = original_heartbeat

        self.assertEqual(result["status"], "succeeded")
        self.assertTrue(heartbeat_entered.is_set())
        self.assertEqual(len(heartbeat_threads), 1)
        self.assertFalse(heartbeat_threads[0].is_alive())

    def test_run_once_waits_for_inflight_heartbeat_before_returning(self):
        import threading

        task = self._task()
        heartbeat_entered = threading.Event()
        release_heartbeat = threading.Event()
        run_finished = threading.Event()
        outcomes = []
        original_heartbeat = self.store.heartbeat
        self.store.busy_timeout_ms = 1

        def blocked_heartbeat(*args, **kwargs):
            heartbeat_entered.set()
            if not release_heartbeat.wait(timeout=3):
                raise TimeoutError("test_heartbeat_release_timeout")
            return original_heartbeat(*args, **kwargs)

        self.store.heartbeat = blocked_heartbeat
        worker = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-heartbeat-lifecycle",
            handlers={"read_only": lambda *_args, **_kwargs: (
                heartbeat_entered.wait(timeout=2) or {"finished": True}
            )},
            lease_seconds=1,
        )

        def run():
            try:
                outcomes.append(worker.run_once())
            finally:
                run_finished.set()

        thread = threading.Thread(target=run)
        try:
            thread.start()
            self.assertTrue(heartbeat_entered.wait(timeout=2))
            self.assertFalse(run_finished.wait(timeout=0.05))
        finally:
            release_heartbeat.set()
            thread.join(timeout=3)
            self.store.heartbeat = original_heartbeat

        self.assertFalse(thread.is_alive())
        self.assertTrue(run_finished.is_set())
        self.assertEqual(outcomes[0]["status"], "succeeded")

    def test_typed_agent_result_preserves_durable_approval_handoff(self):
        from types import SimpleNamespace

        task = self.store.submit(
            "read_only", {"value": "payload"}, approval_required=False,
            owner_id="owner-a", session_id="session-a",
        )

        def handler(claimed, *, cancel_check, on_event):
            self.store.request_tool_approval(
                claimed["id"], claimed["worker_id"],
                {
                    "kind": "structured_tool_call",
                    "tool_name": "read_only_tool",
                    "call_id": "call_1",
                    "arguments": {"item": "value"},
                },
            )
            return SimpleNamespace(status="approval_pending")

        worker = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-a",
            handlers={"read_only": handler},
        )
        result = worker.run_once()
        stored = self.store.get(task["id"])
        self.assertEqual(result["status"], "approval_pending")
        self.assertEqual(stored["status"], "queued")
        self.assertTrue(stored["awaiting_tool_approval"])
        self.assertIsNone(stored["worker_id"])

    def test_cancellation_after_approval_persistence_is_reported_as_cancelled(self):
        task = self.store.submit(
            "read_only", {"value": "payload"}, approval_required=False,
            owner_id="owner-a", session_id="session-a",
        )

        def handler(claimed, *, cancel_check, on_event):
            self.store.request_tool_approval(
                claimed["id"], claimed["worker_id"],
                {"kind": "structured_tool_call", "tool_name": "read_only_tool",
                 "call_id": "call_cancel_race", "arguments": {"item": "value"}},
            )
            self.store.cancel(claimed["id"], requested_by="owner-a")
            return {"status": "approval_pending"}

        worker = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-a", handlers={"read_only": handler},
        )
        result = worker.run_once()
        stored = self.store.get(task["id"])
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(stored["status"], "cancelled")
        self.assertFalse(stored["awaiting_tool_approval"])

    def test_heartbeat_failure_prevents_retryable_handler_requeue(self):
        task = self._task()
        original_heartbeat = self.store.heartbeat

        def failed_heartbeat(*_args, **_kwargs):
            raise RuntimeError("simulated transient heartbeat failure")

        self.store.heartbeat = failed_heartbeat

        def handler(_claimed, *, cancel_check, on_event):
            time.sleep(0.45)
            self.assertTrue(cancel_check())
            raise RetryableTaskError("handler outcome may be ambiguous")

        worker = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-a",
            handlers={"read_only": handler}, lease_seconds=1,
        )
        try:
            result = worker.run_once()
        finally:
            self.store.heartbeat = original_heartbeat

        stored = self.store.get(task["id"])
        self.assertEqual(result["status"], "recovery_required")
        self.assertEqual(result["reason"], "worker_lost_lease")
        self.assertEqual(stored["status"], "running")
        self.assertEqual(stored["attempts"], 1)

    def test_state_transition_storage_failure_returns_recovery_required(self):
        original_fail = self.store.fail
        try:
            for error, worker_id in (
                (RetryableTaskError("retry decision"), "worker-retry"),
                (RuntimeError("handler failed"), "worker-failure"),
            ):
                task = self._task()
                def failed_transition(*_args, **_kwargs):
                    raise RuntimeError("simulated SQLite write failure")
                self.store.fail = failed_transition

                def handler(_claimed, *, cancel_check, on_event):
                    raise error

                worker = TaskWorkerCoordinator(
                    task_store=self.store, worker_id=worker_id,
                    handlers={"read_only": handler},
                )
                result = worker.run_once()
                stored = self.store.get(task["id"])
                self.assertEqual(result["status"], "recovery_required")
                self.assertEqual(result["reason"], "worker_state_transition_failed")
                self.assertEqual(stored["status"], "running")
                self.assertEqual(stored["attempts"], 1)
                self.store.fail = original_fail
        finally:
            self.store.fail = original_fail

    def test_explicit_retryable_failure_requeues_with_bounded_attempts(self):
        task = self.store.submit(
            "read_only", {"value": "payload"}, approval_required=False,
            max_attempts=2,
        )

        def transient_handler(_claimed, *, cancel_check, on_event):
            raise RetryableTaskError("temporary upstream outage")

        first_worker = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-a",
            handlers={"read_only": transient_handler},
        )
        first = first_worker.run_once()
        queued = self.store.get(task["id"])
        self.assertEqual(first["status"], "queued")
        self.assertEqual(first["reason"], "retryable_handler_failure")
        self.assertEqual(queued["attempts"], 1)
        self.assertIsNone(queued["error"])

        second_worker = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-b",
            handlers={"read_only": lambda *_args, **_kwargs: {"recovered": True}},
        )
        second = second_worker.run_once()
        self.assertEqual(second["status"], "succeeded")
        stored = self.store.get(task["id"])
        self.assertEqual(stored["attempts"], 2)
        self.assertEqual(stored["result"], {"recovered": True})

    def test_explicit_retryable_failure_stops_at_attempt_budget(self):
        task = self.store.submit(
            "read_only", {"value": "payload"}, approval_required=False,
            max_attempts=1,
        )
        worker = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-a",
            handlers={"read_only": lambda *_args, **_kwargs: (_ for _ in ()).throw(
                RetryableTaskError("safe to retry")
            )},
        )
        result = worker.run_once()
        stored = self.store.get(task["id"])
        self.assertEqual(result["status"], "failed")
        self.assertEqual(stored["status"], "failed")
        self.assertEqual(stored["attempts"], 1)

    def test_empty_queue_returns_none(self):
        worker = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-a",
            handlers={"read_only": lambda *_args, **_kwargs: {}},
        )
        self.assertIsNone(worker.run_once())


if __name__ == "__main__":
    unittest.main()

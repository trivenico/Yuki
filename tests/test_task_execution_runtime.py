import tempfile
import unittest
from pathlib import Path

from core.agent_execution_loop import AgentExecutionLoop
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol
from core.task_execution_runtime import TaskExecutionRuntime
from core.task_plan_recovery import TaskPlanRecoveryService
from core.task_tool_audit import SQLiteTaskToolAuditLog
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from yuki_agent_runtime import TaskStore


class _NoApprovals:
    def authorize_tool(self, name):
        return False


def _loop():
    protocol = StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals()))

    def model(**kwargs):
        return {"text": "Task completed", "tool_calls": {"tool_calls": []}}

    return AgentExecutionLoop(model, protocol), protocol


class TaskExecutionRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.store = TaskStore(root / "tasks.sqlite")
        self.ledger = SQLiteToolExecutionLedger(str(root / "ledger.sqlite"))
        self.audit = SQLiteTaskToolAuditLog(str(root / "audit.sqlite"))
        self.loop, self.protocol = _loop()

    def tearDown(self):
        self.temp.cleanup()

    def _runtime(self):
        return TaskExecutionRuntime(
            task_store=self.store,
            execution_ledger=self.ledger,
            audit_log=self.audit,
            tool_protocol=self.protocol,
            agent_loop=self.loop,
            tool_definitions=[],
            worker_id="task-worker-test",
        )

    def test_composes_every_component_around_the_same_authorities(self):
        runtime = self._runtime()
        self.assertIs(runtime.worker._store, self.store)
        self.assertIs(runtime.dispatcher._tasks, self.store)
        self.assertIs(runtime.dispatcher._ledger, self.ledger)
        self.assertIs(runtime.dispatcher._audit, self.audit)
        self.assertIs(runtime.recovery._tasks, self.store)
        self.assertIs(runtime.recovery._ledger, self.ledger)
        self.assertIs(runtime.recovery._audit, self.audit)
        self.assertIs(runtime.agent_handler._dispatcher, runtime.dispatcher)

    def test_construction_is_inert_and_host_runs_one_task_explicitly(self):
        task = self.store.submit(
            "agent", {"user_text": "hello"}, approval_required=False
        )
        runtime = self._runtime()
        self.assertEqual(self.store.get(task["id"])["status"], "queued")
        self.assertEqual(runtime.health["worker_mode"], "host_supervised_run_once")
        result = runtime.run_once()
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(self.store.get(task["id"])["result"]["text"], "Task completed")

    def test_runtime_composes_and_executes_trusted_task_plan_handlers(self):
        calls = []
        runtime = TaskExecutionRuntime(
            task_store=self.store,
            execution_ledger=self.ledger,
            audit_log=self.audit,
            tool_protocol=self.protocol,
            agent_loop=self.loop,
            tool_definitions=[],
            worker_id="task-worker-plan",
            task_plan_handlers={
                "prepare": lambda **kwargs: calls.append(kwargs["idempotency_key"]) or {
                    "status": "completed", "artifact": "prepared"
                }
            },
        )
        self.assertIsNotNone(runtime.task_orchestrator)
        task = self.store.submit(
            "agent",
            {"task_plan": {"schema_version": 1, "steps": [
                {"id": "prepare", "title": "Prepare", "depends_on": []}
            ]}},
            approval_required=False,
        )
        result = runtime.run_once()
        self.assertEqual(result["status"], "succeeded", msg=f"runtime result: {result!r}")
        self.assertEqual(calls, [task["id"] + ":prepare"], msg=f"runtime result: {result!r}")
        durable_result = self.store.get(task["id"])["result"]
        step_record = durable_result["task_plan_step_results"]["prepare"]
        self.assertEqual(step_record["provenance"]["origin"], "handler_execution")
        self.assertEqual(step_record["provenance"]["trust"], "untrusted_data")
        self.assertEqual(step_record["result"]["artifact"], "prepared")
        events = self.store.events(task["id"])
        self.assertTrue(any(event["event"] == "task_plan_step_completed" for event in events))

    def test_composed_runtime_resumes_plan_after_worker_process_restart(self):
        calls = []
        plan = {"schema_version": 1, "steps": [
            {"id": "prepare", "title": "Prepare", "depends_on": []},
            {"id": "publish", "title": "Publish", "depends_on": ["prepare"]},
        ]}
        task = self.store.submit("agent", {"task_plan": plan}, approval_required=False)

        def prepare(**kwargs):
            calls.append("prepare")
            return {"status": "completed", "artifact": "ready"}
        def interrupted_publish(**kwargs):
            calls.append("publish-before-restart")
            raise RuntimeError("simulated worker process interruption")
        first_runtime = TaskExecutionRuntime(
            task_store=self.store, execution_ledger=self.ledger, audit_log=self.audit,
            tool_protocol=self.protocol, agent_loop=self.loop, tool_definitions=[],
            worker_id="brain-worker-a", task_plan_handlers={
                "prepare": prepare, "publish": interrupted_publish,
            },
        )
        first_result = first_runtime.run_once()
        self.assertEqual(first_result["status"], "recovery_required", msg=f"runtime result: {first_result!r}")
        self.assertEqual(self.store.get(task["id"])["status"], "running")
        checkpoint = self.store.get_checkpoint(
            task["id"], self.store.get(task["id"])["worker_id"]
        )
        self.assertEqual(checkpoint["checkpoint"]["completed_step_ids"], ["prepare"])
        self.assertEqual(checkpoint["checkpoint"]["pending_step_id"], "publish")
        first_runtime.close()

        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", task["id"]),
            )
        second_runtime = TaskExecutionRuntime(
            task_store=self.store, execution_ledger=self.ledger, audit_log=self.audit,
            tool_protocol=self.protocol, agent_loop=self.loop, tool_definitions=[],
            worker_id="brain-worker-b", task_plan_handlers={
                "prepare": lambda **_: calls.append("prepare-replayed") or {"status": "completed"},
                "publish": lambda **kwargs: calls.append("publish-after-recovery") or {
                    "status": "completed", "external_id": "published",
                },
            },
        )
        claimed = second_runtime.claim_task_plan_recovery(
            task["id"], "brain-recovery", expected_version=checkpoint["version"],
            step_id="publish", actor_id="operator-runtime-test",
        )
        recovery = TaskPlanRecoveryService(
            task_store=self.store, authorize=lambda **_: True,
            verify_outcome=lambda **_: {
                "verified": True, "resolution": "confirmed_not_executed",
            },
        )
        recovery.resolve(
            task["id"], claimed["worker_id"], plan, "publish",
            actor_id="operator-runtime-test", expected_version=checkpoint["version"],
            resolution="confirmed_not_executed", resolution_reference="runtime-restart-test",
        )
        resumed = second_runtime.run_once()
        self.assertEqual(resumed["status"], "succeeded")
        self.assertEqual(calls, ["prepare", "publish-before-restart", "publish-after-recovery"])
        durable = self.store.get(task["id"])["result"]
        self.assertEqual(durable["task_plan_completed_step_ids"], ["prepare", "publish"])
        self.assertEqual(
            durable["task_plan_step_results"]["prepare"]["result"]["artifact"], "ready",
        )
        self.assertEqual(
            durable["task_plan_step_results"]["publish"]["result"]["external_id"], "published",
        )
        second_runtime.close()

    def test_composed_runtime_recovers_after_final_checkpoint_before_terminal_commit(self):
        calls = []
        task = self.store.submit(
            "agent",
            {"task_plan": {"schema_version": 1, "steps": [
                {"id": "finalize", "title": "Finalize", "depends_on": []}
            ]}},
            approval_required=False,
        )
        first_runtime = TaskExecutionRuntime(
            task_store=self.store,
            execution_ledger=self.ledger,
            audit_log=self.audit,
            tool_protocol=self.protocol,
            agent_loop=self.loop,
            tool_definitions=[],
            worker_id="brain-final-checkpoint-a",
            task_plan_handlers={
                "finalize": lambda **_: calls.append("executed") or {
                    "status": "completed", "artifact": "durable",
                },
            },
        )
        original_complete = self.store.complete
        original_fail = self.store.fail

        def fail_terminal_commit(*_args, **_kwargs):
            raise RuntimeError("simulated crash before terminal commit")

        def preserve_running_state(*_args, **_kwargs):
            raise RuntimeError("simulated process unavailable during failure transition")

        self.store.complete = fail_terminal_commit
        self.store.fail = preserve_running_state
        try:
            interrupted = first_runtime.run_once()
        finally:
            self.store.complete = original_complete
            self.store.fail = original_fail

        self.assertEqual(interrupted["status"], "recovery_required", msg=f"runtime result: {interrupted!r}")
        self.assertEqual(calls, ["executed"])
        self.assertEqual(self.store.get(task["id"])["status"], "running")
        checkpoint = self.store.get_checkpoint(task["id"], self.store.get(task["id"])["worker_id"])
        self.assertEqual(checkpoint["checkpoint"]["completed_step_ids"], ["finalize"])
        self.assertIsNone(checkpoint["checkpoint"]["pending_step_id"])
        first_runtime.close()

        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", task["id"]),
            )

        second_runtime = TaskExecutionRuntime(
            task_store=self.store,
            execution_ledger=self.ledger,
            audit_log=self.audit,
            tool_protocol=self.protocol,
            agent_loop=self.loop,
            tool_definitions=[],
            worker_id="brain-final-checkpoint-b",
            task_plan_handlers={
                "finalize": lambda **_: calls.append("replayed") or {
                    "status": "completed", "artifact": "wrong",
                },
            },
        )
        try:
            resumed = second_runtime.run_once()
            self.assertEqual(resumed["status"], "succeeded")
            self.assertEqual(calls, ["executed"])
            durable = self.store.get(task["id"])["result"]
            self.assertEqual(durable["task_plan_completed_step_ids"], ["finalize"])
            self.assertEqual(
                durable["task_plan_step_results"]["finalize"]["result"]["artifact"],
                "durable",
            )
        finally:
            second_runtime.close()

    def test_runtime_rejects_agent_loop_with_a_different_tool_protocol(self):
        other_loop, _ = _loop()
        with self.assertRaisesRegex(ValueError, "configured tool_protocol"):
            TaskExecutionRuntime(
                task_store=self.store,
                execution_ledger=self.ledger,
                audit_log=self.audit,
                tool_protocol=self.protocol,
                agent_loop=other_loop,
                tool_definitions=[],
                worker_id="task-worker-test",
            )

    def test_recovery_refresh_verifies_audit_and_reports_clear_state(self):
        runtime = self._runtime()
        self.assertEqual(runtime.health["recovery"]["status"], "not_checked")
        self.assertEqual(runtime.refresh_recovery(), 0)
        self.assertEqual(runtime.health["recovery"], {
            "status": "clear", "candidate_count": 0,
            "task_plan_candidate_count": 0, "integrity_review_count": 0,
        })
        self.assertEqual(runtime.get_task_plan_recovery_candidates(), [])

    def test_failed_recovery_refresh_invalidates_previous_inventory(self):
        from unittest.mock import patch

        runtime = self._runtime()
        self.assertEqual(runtime.refresh_recovery(), 0)
        with patch.object(
            self.store, "list_task_plan_recovery_candidates",
            side_effect=OSError("task_plan_recovery_store_unavailable"),
        ):
            with self.assertRaisesRegex(OSError, "store_unavailable"):
                runtime.refresh_recovery()
        self.assertEqual(runtime.health["recovery"], {
            "status": "not_checked", "candidate_count": None,
            "task_plan_candidate_count": None, "integrity_review_count": None,
        })
        with self.assertRaisesRegex(
            RuntimeError, "inventory_not_refreshed",
        ):
            runtime.get_task_plan_recovery_candidates()

    def test_recovery_readers_wait_for_complete_refresh_snapshot(self):
        import threading
        from unittest.mock import patch

        runtime = self._runtime()
        self.assertEqual(runtime.refresh_recovery(), 0)
        scan_entered = threading.Event()
        release_scan = threading.Event()
        reader_finished = threading.Event()
        original_scan = runtime.recovery.scan

        def blocked_scan(*args, **kwargs):
            scan_entered.set()
            if not release_scan.wait(timeout=2):
                raise TimeoutError("test_scan_release_timeout")
            return original_scan(*args, **kwargs)

        with patch.object(runtime.recovery, "scan", side_effect=blocked_scan):
            refresh_thread = threading.Thread(target=runtime.refresh_recovery)
            refresh_thread.start()
            self.assertTrue(scan_entered.wait(timeout=2))

            observed = {}
            def read_health():
                observed.update(runtime.health["recovery"])
                reader_finished.set()

            reader_thread = threading.Thread(target=read_health)
            reader_thread.start()
            try:
                self.assertFalse(reader_finished.wait(timeout=0.05))
            finally:
                release_scan.set()
                refresh_thread.join(timeout=2)
                reader_thread.join(timeout=2)

        self.assertFalse(refresh_thread.is_alive())
        self.assertFalse(reader_thread.is_alive())
        self.assertEqual(observed["status"], "clear")
        self.assertEqual(observed["candidate_count"], 0)
        self.assertEqual(observed["task_plan_candidate_count"], 0)

    def test_recovery_health_counts_invalid_checkpoints_without_exposing_payload(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "publish", "title": "Publish", "depends_on": []},
        ]}
        task = self.store.submit(
            "agent", {"task_plan": plan}, approval_required=False
        )
        claimed = self.store.claim_next("checkpoint-worker")
        checkpoint = self.store.initialize_task_plan(
            task["id"], claimed["worker_id"], plan
        )
        pending = dict(checkpoint["checkpoint"])
        pending["pending_step_id"] = "publish"
        self.store.save_checkpoint(
            task["id"], claimed["worker_id"], pending,
            expected_version=checkpoint["version"],
        )
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_task_checkpoints SET digest=? WHERE task_id=?",
                ("0" * 64, task["id"]),
            )
        runtime = self._runtime()
        self.assertEqual(runtime.refresh_recovery(), 1)
        self.assertEqual(runtime.health["recovery"]["status"], "review_required")
        self.assertEqual(runtime.health["recovery"]["integrity_review_count"], 1)
        candidates = runtime.get_task_plan_recovery_candidates()
        self.assertEqual(candidates[0]["integrity_status"], "invalid")
        self.assertNotIn("checkpoint_json", candidates[0])

    def test_close_prevents_further_task_claims(self):
        task = self.store.submit(
            "agent", {"user_text": "hello"}, approval_required=False
        )
        runtime = self._runtime()
        runtime.close()
        self.assertEqual(runtime.health["status"], "closed")
        with self.assertRaisesRegex(RuntimeError, "closed"):
            runtime.run_once()
        self.assertEqual(self.store.get(task["id"])["status"], "queued")


if __name__ == "__main__":
    unittest.main()

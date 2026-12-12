import tempfile
import unittest
from pathlib import Path
from core.task_orchestrator import TaskOrchestrator, _validate_resumed_plan_state
from yuki_agent_runtime import TaskStore

class TaskOrchestratorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = TaskStore(Path(self.temp.name) / "tasks.sqlite3")
        self.task = self.store.submit("agent", {}, approval_required=False)
        self.calls = []
    def tearDown(self):
        self.temp.cleanup()
    def claim(self, worker):
        return self.store.claim_next(worker)
    def test_dependency_order_and_results_are_persisted(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "research", "title": "Research", "depends_on": []},
            {"id": "draft", "title": "Draft", "depends_on": ["research"]}]}
        def research(**kwargs):
            self.calls.append("research")
            self.assertEqual(kwargs["idempotency_key"], self.task["id"] + ":research")
            return {"status": "completed", "evidence": "source-1"}
        def draft(**kwargs):
            self.calls.append("draft")
            self.assertEqual(kwargs["prior_results"]["research"]["result"]["evidence"], "source-1")
            return {"status": "completed", "artifact": "draft-1"}
        runner = TaskOrchestrator(task_store=self.store,
                                  handlers={"research": research, "draft": draft})
        self.claim("worker-a")
        result = runner.run(self.task["id"], "worker-a", plan)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(self.calls, ["research", "draft"])
        saved = self.store.get_checkpoint(self.task["id"], "worker-a")
        self.assertEqual(saved["checkpoint"]["working_state"]["task_plan_completed_step_ids"],
                         ["research", "draft"])
        self.assertEqual(
            saved["checkpoint"]["working_state"]["task_plan_step_results"]["research"]["result"]["evidence"],
            "source-1",
        )

    def test_dependent_step_receives_only_declared_dependency_results_with_provenance(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "source", "title": "Source", "depends_on": []},
            {"id": "unrelated", "title": "Unrelated", "depends_on": []},
            {"id": "consumer", "title": "Consumer", "depends_on": ["source"]},
        ]}
        observed = {}
        def consumer(**kwargs):
            observed.update(kwargs["prior_results"])
            return {"status": "completed"}
        self.claim("worker-a")
        runner = TaskOrchestrator(task_store=self.store, handlers={
            "source": lambda **_: {"status": "completed", "value": "trusted-source"},
            "unrelated": lambda **_: {"status": "completed", "value": "private-unrelated"},
            "consumer": consumer,
        })
        result = runner.run(self.task["id"], "worker-a", plan)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(set(observed), {"source"})
        self.assertEqual(observed["source"]["provenance"], {
            "origin": "handler_execution", "trust": "untrusted_data",
        })
        self.assertEqual(observed["source"]["result"]["value"], "trusted-source")

    def test_corrupt_dependency_result_digest_fails_before_dependent_handler(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "source", "title": "Source", "depends_on": []},
            {"id": "consumer", "title": "Consumer", "depends_on": ["source"]},
        ]}
        self.claim("worker-a")
        runner = TaskOrchestrator(task_store=self.store, handlers={
            "source": lambda **_: {"status": "completed", "value": "original"},
            "consumer": lambda **_: self.calls.append("consumer") or {"status": "completed"},
        }, max_steps_per_run=1)
        first = runner.run(self.task["id"], "worker-a", plan)
        self.assertEqual(first["status"], "yielded")
        checkpoint = self.store.get_checkpoint(self.task["id"], "worker-a")
        state = dict(checkpoint["checkpoint"]["working_state"])
        results = dict(state["task_plan_step_results"])
        record = dict(results["source"])
        record["result"] = {"status": "completed", "value": "tampered"}
        results["source"] = record
        state["task_plan_step_results"] = results
        tampered = dict(checkpoint["checkpoint"])
        tampered["working_state"] = state
        self.store.save_checkpoint(
            self.task["id"], "worker-a", tampered,
            expected_version=checkpoint["version"],
        )
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            runner.run(self.task["id"], "worker-a", plan)
        self.assertEqual(self.calls, [])


    def test_progress_event_failure_after_checkpoint_does_not_fail_or_replay_step(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "publish", "title": "Publish", "depends_on": []},
        ]}
        def handler(**_):
            self.calls.append("publish")
            return {"status": "completed", "external_id": "published-1"}
        def event_callback(event, details):
            if event == "step_completed":
                raise OSError("progress event storage unavailable")
        self.claim("worker-a")
        runner = TaskOrchestrator(task_store=self.store, handlers={"publish": handler})
        outcome = runner.run(
            self.task["id"], "worker-a", plan, on_step_event=event_callback,
        )
        self.assertEqual(outcome["status"], "completed")
        self.assertEqual(outcome["completed_step_ids"], ["publish"])
        self.assertEqual(self.calls, ["publish"])
        resumed = runner.run(self.task["id"], "worker-a", plan)
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(resumed["executed_this_run"], 0)
        self.assertEqual(self.calls, ["publish"])

    def test_progress_event_failure_after_checkpoint_does_not_fail_or_replay_step(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "publish", "title": "Publish", "depends_on": []},
        ]}
        def handler(**_):
            self.calls.append("publish")
            return {"status": "completed", "external_id": "published-1"}
        def event_callback(event, details):
            if event == "step_completed":
                raise OSError("progress event storage unavailable")
        self.claim("worker-a")
        runner = TaskOrchestrator(task_store=self.store, handlers={"publish": handler})
        outcome = runner.run(
            self.task["id"], "worker-a", plan, on_step_event=event_callback,
        )
        self.assertEqual(outcome["status"], "completed")
        self.assertEqual(outcome["completed_step_ids"], ["publish"])
        self.assertEqual(self.calls, ["publish"])
        resumed = runner.run(self.task["id"], "worker-a", plan)
        self.assertEqual(resumed["status"], "completed")
        self.assertEqual(resumed["executed_this_run"], 0)
        self.assertEqual(self.calls, ["publish"])

    def test_exact_step_budget_still_reports_completed_plan(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "only", "title": "Only", "depends_on": []},
        ]}
        self.claim("worker-a")
        runner = TaskOrchestrator(
            task_store=self.store,
            handlers={"only": lambda **_: {"status": "completed", "value": "done"}},
            max_steps_per_run=1,
        )
        result = runner.run(self.task["id"], "worker-a", plan)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["completed_step_ids"], ["only"])
        self.assertIn("only", result["step_result_records"])

    def test_resume_after_step_budget_yield(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "a", "title": "A", "depends_on": []},
            {"id": "b", "title": "B", "depends_on": ["a"]}]}
        handlers = {
            "a": lambda **_: self.calls.append("a") or {"status": "completed"},
            "b": lambda **_: self.calls.append("b") or {"status": "completed"}}
        runner = TaskOrchestrator(task_store=self.store, handlers=handlers,
                                  max_steps_per_run=1)
        self.claim("worker-a")
        first = runner.run(self.task["id"], "worker-a", plan)
        self.assertEqual(first["status"], "yielded")
        self.store.fail(self.task["id"], "worker-a", "restart", retryable=True)
        self.claim("worker-b")
        second = runner.run(self.task["id"], "worker-b", plan)
        self.assertEqual(second["status"], "completed")
        self.assertEqual(self.calls, ["a", "b"])
    def test_changed_plan_is_rejected_before_any_resumed_handler_dispatch(self):
        original = {"schema_version": 1, "steps": [
            {"id": "a", "title": "A", "depends_on": []},
            {"id": "b", "title": "B", "depends_on": ["a"]},
        ]}
        changed = {"schema_version": 1, "steps": [
            {"id": "a", "title": "A", "depends_on": []},
            {"id": "b", "title": "Changed B", "depends_on": ["a"]},
        ]}
        runner = TaskOrchestrator(
            task_store=self.store,
            handlers={
                "a": lambda **_: self.calls.append("a") or {"status": "completed"},
                "b": lambda **_: self.calls.append("b") or {"status": "completed"},
            },
            max_steps_per_run=1,
        )
        self.claim("worker-a")
        first = runner.run(self.task["id"], "worker-a", original)
        self.assertEqual(first["status"], "yielded")
        self.assertEqual(self.calls, ["a"])
        self.store.fail(self.task["id"], "worker-a", "worker restart", retryable=True)
        self.claim("worker-b")
        with self.assertRaisesRegex(ValueError, "task plan changed"):
            runner.run(self.task["id"], "worker-b", changed)
        self.assertEqual(self.calls, ["a"])

    def test_expired_lease_cannot_commit_step_or_be_renewed(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "a", "title": "A", "depends_on": []},
        ]}
        self.claim("worker-a")

        def expire_lease(**_):
            with self.store._session() as db:
                db.execute(
                    "UPDATE agent_tasks SET lease_expires_at=? WHERE id=?",
                    ("2000-01-01T00:00:00+00:00", self.task["id"]),
                )
            return {"status": "completed", "result": "must-not-commit"}

        runner = TaskOrchestrator(task_store=self.store, handlers={"a": expire_lease})
        with self.assertRaisesRegex(ValueError, "lease has expired"):
            runner.run(self.task["id"], "worker-a", plan)
        with self.store._session() as db:
            count = db.execute(
                "SELECT COUNT(*) FROM agent_task_checkpoints WHERE task_id=?",
                (self.task["id"],),
            ).fetchone()[0]
        self.assertEqual(count, 0)
        with self.assertRaisesRegex(ValueError, "lease has expired"):
            self.store.heartbeat(self.task["id"], "worker-a")

    def test_handler_mutations_cannot_change_plan_context_or_prior_results(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "a", "title": "A", "depends_on": []},
            {"id": "b", "title": "B", "depends_on": ["a"]},
        ]}
        context = {"nested": {"value": "original"}}

        def first(**kwargs):
            kwargs["step"]["depends_on"].append("injected")
            kwargs["context"]["nested"]["value"] = "mutated"
            return {"status": "completed", "nested": {"value": "committed"}}

        def second(**kwargs):
            self.assertEqual(kwargs["step"]["depends_on"], ["a"])
            self.assertEqual(kwargs["context"]["nested"]["value"], "original")
            self.assertEqual(kwargs["prior_results"]["a"]["result"]["nested"]["value"], "committed")
            kwargs["prior_results"]["a"]["nested"]["value"] = "tampered"
            return {"status": "completed"}

        self.claim("worker-a")
        runner = TaskOrchestrator(task_store=self.store, handlers={"a": first, "b": second})
        result = runner.run(self.task["id"], "worker-a", plan, context=context)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(context["nested"]["value"], "original")
        saved = self.store.get_checkpoint(self.task["id"], "worker-a")
        self.assertEqual(
            saved["checkpoint"]["working_state"]["task_plan_step_results"]["a"]["result"]["nested"]["value"],
            "committed",
        )

    def test_task_context_rejects_non_json_and_oversized_values_before_dispatch(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "a", "title": "A", "depends_on": []},
        ]}
        self.claim("worker-a")
        runner = TaskOrchestrator(
            task_store=self.store,
            handlers={"a": lambda **_: self.calls.append("a") or {"status": "completed"}},
        )
        with self.assertRaisesRegex(ValueError, "bounded finite JSON"):
            runner.run(self.task["id"], "worker-a", plan, context={"bad": object()})
        with self.assertRaisesRegex(ValueError, "65536 bytes"):
            runner.run(self.task["id"], "worker-a", plan, context={"large": "x" * 70000})
        self.assertEqual(self.calls, [])


    def test_pending_dispatch_nonce_digest_must_be_lowercase_sha256_hex(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "a", "title": "A", "depends_on": []},
        ]}
        import hashlib
        import json
        canonical = json.dumps(
            plan, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        plan_digest = hashlib.sha256(canonical).hexdigest()
        checkpoint = {
            "pending_step_id": "a",
            "working_state": {
                "task_plan_dispatch_nonce_sha256": "z" * 64,
            },
        }
        with self.assertRaisesRegex(ValueError, "invalid capability digest"):
            _validate_resumed_plan_state(
                plan, checkpoint, task_id=self.task["id"],
                plan_digest=plan_digest, max_result_bytes=16384,
            )

    def test_interrupted_pending_step_requires_recovery_without_replay(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "side_effect", "title": "Side effect", "depends_on": []}]}
        runner = TaskOrchestrator(
            task_store=self.store,
            handlers={"side_effect": lambda **_: self.calls.append("replayed") or
                      {"status": "completed"}},
        )
        self.claim("worker-a")
        initialized = self.store.initialize_task_plan(self.task["id"], "worker-a", plan)
        checkpoint = dict(initialized["checkpoint"])
        checkpoint["pending_step_id"] = "side_effect"
        self.store.save_checkpoint(self.task["id"], "worker-a", checkpoint,
                                   expected_version=initialized["version"])
        self.store.fail(self.task["id"], "worker-a", "worker crashed", retryable=True)
        self.claim("worker-b")
        resumed = runner.run(self.task["id"], "worker-b", plan)
        self.assertEqual(resumed["status"], "recovery_required")
        self.assertEqual(resumed["reason"], "interrupted_step_outcome_unknown")
        self.assertEqual(self.calls, [])

    def test_ordinary_checkpoint_write_cannot_clear_pending_step(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "a", "title": "A", "depends_on": []}]}
        self.claim("worker-a")
        initialized = self.store.initialize_task_plan(self.task["id"], "worker-a", plan)
        pending = dict(initialized["checkpoint"])
        pending["pending_step_id"] = "a"
        record = self.store.save_checkpoint(
            self.task["id"], "worker-a", pending, expected_version=initialized["version"]
        )
        cleared = dict(record["checkpoint"])
        cleared["pending_step_id"] = None
        with self.assertRaisesRegex(ValueError, "only be resolved through the recovery service"):
            self.store.save_checkpoint(
                self.task["id"], "worker-a", cleared, expected_version=record["version"]
            )
        tampered = dict(record["checkpoint"])
        tampered["working_state"] = dict(tampered["working_state"])
        tampered["working_state"]["injected"] = True
        with self.assertRaisesRegex(ValueError, "only be resolved through the recovery service"):
            self.store.save_checkpoint(
                self.task["id"], "worker-a", tampered, expected_version=record["version"]
            )

    def test_cancellation_after_intent_requires_recovery(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "a", "title": "A", "depends_on": []}]}
        self.claim("worker-a")
        checks = iter([False, True])
        runner = TaskOrchestrator(
            task_store=self.store,
            handlers={"a": lambda **_: self.calls.append("a") or {"status": "completed"}},
        )
        result = runner.run(
            self.task["id"], "worker-a", plan,
            cancel_check=lambda: next(checks),
        )
        self.assertEqual(result["status"], "recovery_required")
        self.assertEqual(
            result["reason"], "cancelled_after_dispatch_intent_before_handler"
        )
        saved = self.store.get_checkpoint(self.task["id"], "worker-a")
        self.assertEqual(saved["checkpoint"]["pending_step_id"], "a")
        self.assertEqual(self.calls, [])


    def test_started_event_failure_never_invokes_step_handler(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "publish", "title": "Publish", "depends_on": []},
        ]}
        self.claim("worker-a")
        calls = []

        def fail_event(event, details):
            raise OSError("event ledger unavailable")

        runner = TaskOrchestrator(
            task_store=self.store,
            handlers={"publish": lambda **_: calls.append("called") or {"status": "completed"}},
        )
        result = runner.run(
            self.task["id"], "worker-a", plan, on_step_event=fail_event,
        )
        self.assertEqual(result["status"], "recovery_required")
        self.assertEqual(result["reason"], "step_started_event_failed_after_intent")
        self.assertEqual(result["error_type"], "OSError")
        self.assertEqual(calls, [])
        saved = self.store.get_checkpoint(self.task["id"], "worker-a")
        self.assertEqual(saved["checkpoint"]["pending_step_id"], "publish")

    def test_handler_exception_preserves_pending_step_for_reconciliation(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "side_effect", "title": "Side effect", "depends_on": []}]}
        def uncertain(**_):
            self.calls.append("invoked")
            raise RuntimeError("simulated interruption after external effect")
        runner = TaskOrchestrator(task_store=self.store, handlers={"side_effect": uncertain})
        self.claim("worker-a")
        result = runner.run(self.task["id"], "worker-a", plan)
        self.assertEqual(result["status"], "recovery_required")
        self.assertEqual(result["reason"], "step_handler_outcome_unknown")
        saved = self.store.get_checkpoint(self.task["id"], "worker-a")
        self.assertEqual(saved["checkpoint"]["pending_step_id"], "side_effect")
        self.assertEqual(self.calls, ["invoked"])

    def test_recovery_can_commit_verified_completion_with_current_lease(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "publish", "title": "Publish", "depends_on": []}]}
        self.claim("worker-a")
        initialized = self.store.initialize_task_plan(self.task["id"], "worker-a", plan)
        pending = dict(initialized["checkpoint"])
        pending["pending_step_id"] = "publish"
        record = self.store.save_checkpoint(self.task["id"], "worker-a", pending,
                                            expected_version=initialized["version"])
        resolved = self.store.resolve_task_plan_step_recovery(
            self.task["id"], "worker-a", plan, "publish",
            expected_version=record["version"], resolution="confirmed_completed",
            resolution_reference="incident-42",
            step_result={"status": "completed", "external_id": "obj-9"},
        )
        self.assertEqual(resolved["checkpoint"]["pending_step_id"], None)
        self.assertEqual(
            resolved["checkpoint"]["working_state"]["task_plan_completed_step_ids"],
            ["publish"],
        )
        self.assertEqual(
            self.store.events(self.task["id"])[-1]["event"],
            "task_plan_step_recovery_completed",
        )

    def test_recovery_confirmed_not_executed_clears_pending_without_completing(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "publish", "title": "Publish", "depends_on": []}]}
        self.claim("worker-a")
        initialized = self.store.initialize_task_plan(self.task["id"], "worker-a", plan)
        pending = dict(initialized["checkpoint"])
        pending["pending_step_id"] = "publish"
        record = self.store.save_checkpoint(self.task["id"], "worker-a", pending,
                                            expected_version=initialized["version"])
        resolved = self.store.resolve_task_plan_step_recovery(
            self.task["id"], "worker-a", plan, "publish",
            expected_version=record["version"], resolution="confirmed_not_executed",
            resolution_reference="incident-43",
        )
        self.assertIsNone(resolved["checkpoint"]["pending_step_id"])
        self.assertEqual(
            resolved["checkpoint"]["working_state"].get("task_plan_completed_step_ids", []),
            [],
        )

    def test_recovery_rejects_stale_version_wrong_worker_and_changed_plan(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "publish", "title": "Publish", "depends_on": []}]}
        self.claim("worker-a")
        initialized = self.store.initialize_task_plan(self.task["id"], "worker-a", plan)
        pending = dict(initialized["checkpoint"])
        pending["pending_step_id"] = "publish"
        record = self.store.save_checkpoint(self.task["id"], "worker-a", pending,
                                            expected_version=initialized["version"])
        with self.assertRaisesRegex(ValueError, "version conflict"):
            self.store.resolve_task_plan_step_recovery(
                self.task["id"], "worker-a", plan, "publish",
                expected_version=record["version"] - 1,
                resolution="confirmed_not_executed", resolution_reference="incident-44",
            )
        with self.assertRaisesRegex(ValueError, "not owned"):
            self.store.resolve_task_plan_step_recovery(
                self.task["id"], "worker-b", plan, "publish",
                expected_version=record["version"],
                resolution="confirmed_not_executed", resolution_reference="incident-45",
            )
        changed = {"schema_version": 1, "steps": [
            {"id": "publish", "title": "Different", "depends_on": []}]}
        with self.assertRaisesRegex(ValueError, "plan identity mismatch"):
            self.store.resolve_task_plan_step_recovery(
                self.task["id"], "worker-a", changed, "publish",
                expected_version=record["version"],
                resolution="confirmed_not_executed", resolution_reference="incident-46",
            )

    def test_unknown_step_handler_fails_closed(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "unknown", "title": "Unknown", "depends_on": []}]}
        self.claim("worker-a")
        runner = TaskOrchestrator(task_store=self.store, handlers={"other": lambda **_: {}})
        result = runner.run(self.task["id"], "worker-a", plan)
        self.assertEqual(result["status"], "handler_unavailable")
        self.assertEqual(self.calls, [])
    def test_cancellation_prevents_dispatch(self):
        plan = {"schema_version": 1, "steps": [
            {"id": "a", "title": "A", "depends_on": []}]}
        self.claim("worker-a")
        runner = TaskOrchestrator(task_store=self.store,
            handlers={"a": lambda **_: self.calls.append("a") or {"status": "completed"}})
        result = runner.run(self.task["id"], "worker-a", plan, cancel_check=lambda: True)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(self.calls, [])

if __name__ == "__main__":
    unittest.main()

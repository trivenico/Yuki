import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from core.agent_execution_loop import AgentExecutionLoop
from core.agent_task_handler import AgentTaskHandler
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol
from core.task_tool_approval_dispatcher import TaskToolApprovalDispatcher
from core.task_orchestrator import TaskOrchestrator
from core.task_worker_coordinator import TaskWorkerCoordinator
from core.task_tool_audit import SQLiteTaskToolAuditLog
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from yuki_agent_runtime import TaskStore


class _AllowPolicy:
    def authorize_tool(self, name):
        return True


class AgentTaskHandlerIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.store = TaskStore(root / "tasks.sqlite3")
        self.ledger = SQLiteToolExecutionLedger(str(root / "ledger.sqlite3"))
        self.tool_calls = []
        runtime = GuardedToolRuntime(
            {"echo": lambda raw: self.tool_calls.append(raw) or "ok"},
            _AllowPolicy(),
        )
        self.protocol = StructuredToolProtocol(runtime)
        self.model_calls = 0

        def model(**_kwargs):
            self.model_calls += 1
            return {
                "text": "",
                "tool_calls": {"tool_calls": [{
                    "id": "call-1",
                    "name": "echo",
                    "arguments": {"value": "approved"},
                }]},
            }

        self.loop = AgentExecutionLoop(model, self.protocol)
        self.audit = SQLiteTaskToolAuditLog(str(root / "task-audit.sqlite3"))
        self.dispatcher = TaskToolApprovalDispatcher(
            task_store=self.store,
            tool_protocol=self.protocol,
            execution_ledger=self.ledger,
            audit=self.audit,
        )
        self.handler = AgentTaskHandler(
            task_store=self.store,
            agent_loop=self.loop,
            tool_definitions=[{"type": "function", "function": {"name": "echo"}}],
            dispatcher=self.dispatcher,
        )
        self.worker = TaskWorkerCoordinator(
            task_store=self.store,
            worker_id="worker-agent",
            handlers={"agent": self.handler},
        )

    def tearDown(self):
        self.temp.cleanup()

    def _submit(self):
        return self.store.submit(
            "agent", {"user_text": "Please run the approved operation."},
            approval_required=False, owner_id="owner-a", session_id="session-a",
        )

    def test_agent_proposal_pauses_task_and_owner_approval_resumes_dispatch(self):
        task = self._submit()

        first = self.worker.run_once()
        self.assertEqual(first["status"], "approval_pending")
        paused = self.store.get(task["id"])
        self.assertEqual(paused["status"], "queued")
        self.assertTrue(paused["awaiting_tool_approval"])
        self.assertEqual(self.tool_calls, [])

        requested = next(
            event for event in self.store.events(task["id"])
            if event["event"] == "tool_approval_requested"
        )
        digest = requested["details"]["action_digest"]
        approved = self.store.approve_tool_action(
            task["id"], owner_id="owner-a", session_id="session-a",
            action_digest=digest, approved_by="owner-a",
        )
        self.assertEqual(approved["status"], "approved")

        second = self.worker.run_once()
        self.assertEqual(second["status"], "succeeded")
        self.assertEqual(len(self.tool_calls), 1)
        self.assertEqual(self.store.get(task["id"])["status"], "succeeded")
        self.assertEqual(self.model_calls, 1)
        audit_events = self.audit.list_events(task_id=task["id"])
        self.assertEqual(
            [item["event_type"] for item in reversed(audit_events)],
            ["task_tool_execution_started", "task_tool_execution_completed"],
        )
        self.assertTrue(self.audit.verify_chain())
        self.assertTrue(all("arguments" not in item and "result" not in item for item in audit_events))

    def test_completed_agent_turn_is_restored_without_repeating_model_execution(self):
        calls = {"count": 0}

        def text_model(**_kwargs):
            calls["count"] += 1
            return {"text": "The durable answer.", "tool_calls": {"tool_calls": []}}

        loop = AgentExecutionLoop(text_model, self.protocol)
        handler = AgentTaskHandler(
            task_store=self.store,
            agent_loop=loop,
            tool_definitions=[],
        )
        task = self.store.submit(
            "agent", {"user_text": "Explain the result."},
            approval_required=False, owner_id="owner-a", session_id="session-a",
        )
        first_claim = self.store.claim_next("worker-a")
        first = handler(first_claim, cancel_check=lambda: False, on_event=lambda *_: None)
        self.assertEqual(first["status"], "completed")
        self.assertEqual(first["text"], "The durable answer.")
        self.assertEqual(calls["count"], 1)
        checkpoint = self.store.get_checkpoint(task["id"], "worker-a")
        self.assertEqual(checkpoint["checkpoint"]["completed_step_ids"], ["agent_response"])

        self.store.fail(task["id"], "worker-a", "worker stopped before task acknowledgement", retryable=True)
        second_claim = self.store.claim_next("worker-b")
        resumed = handler(second_claim, cancel_check=lambda: False, on_event=lambda *_: None)
        self.assertEqual(resumed["status"], "completed")
        self.assertTrue(resumed["resumed_from_checkpoint"])
        self.assertEqual(resumed["text"], "The durable answer.")
        self.assertEqual(calls["count"], 1)

    def test_task_deadline_caps_agent_provider_timeout(self):
        observed = []

        def model(**kwargs):
            observed.append(kwargs.get("timeout_seconds"))
            return {"text": "within task deadline", "tool_calls": {"tool_calls": []}}

        loop = AgentExecutionLoop(model, self.protocol, max_duration_seconds=120)
        handler = AgentTaskHandler(
            task_store=self.store, agent_loop=loop, tool_definitions=[],
        )
        task = self.store.submit(
            "agent", {"user_text": "Finish within the deadline."},
            approval_required=False, owner_id="owner-a", session_id="session-a",
            deadline_seconds=30,
        )
        claimed = self.store.claim_next("worker-deadline")
        result = handler(claimed, cancel_check=lambda: False, on_event=lambda *_: None)
        self.assertEqual(result["status"], "completed", result)
        self.assertEqual(len(observed), 1)
        self.assertGreater(observed[0], 0)
        self.assertLessEqual(observed[0], 30)

    def test_expired_task_deadline_prevents_model_dispatch(self):
        model_calls = []

        def model(**kwargs):
            model_calls.append(True)
            return {"text": "must not run", "tool_calls": {"tool_calls": []}}

        handler = AgentTaskHandler(
            task_store=self.store,
            agent_loop=AgentExecutionLoop(model, self.protocol),
            tool_definitions=[],
        )
        task = self.store.submit(
            "agent", {"user_text": "Too late."}, approval_required=False,
            owner_id="owner-a", session_id="session-a",
        )
        claimed = self.store.claim_next("worker-expired")
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET deadline_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", task["id"]),
            )
        claimed["deadline_at"] = "2000-01-01T00:00:00+00:00"
        with self.assertRaisesRegex(RuntimeError, "deadline expired before handler dispatch"):
            handler(claimed, cancel_check=lambda: False, on_event=lambda *_: None)
        self.assertEqual(model_calls, [])

    def test_expired_task_deadline_expires_approved_action_before_claim(self):
        task = self.store.submit(
            "agent", {"user_text": "Run only before the deadline."},
            approval_required=False, owner_id="owner-a", session_id="session-a",
        )
        first_claim = self.store.claim_next("worker-deadline")
        approval = self.store.request_tool_approval(
            task["id"], "worker-deadline",
            {
                "kind": "structured_tool_call", "tool_name": "echo",
                "call_id": "deadline-action", "arguments": {"value": "must-not-run"},
            },
        )
        self.store.approve_tool_action(
            task["id"], owner_id="owner-a", session_id="session-a",
            action_digest=approval["action_digest"], approved_by="owner-a",
        )
        claimed = self.store.claim_next("worker-deadline")
        self.assertEqual(claimed["status"], "running")
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET deadline_at=? WHERE id=?",
                ("2000-01-01T00:00:00+00:00", task["id"]),
            )

        self.assertIsNone(self.store.get_approved_tool_action(task["id"], "worker-deadline"))
        stored = self.store.get(task["id"])
        self.assertEqual(stored["status"], "failed")
        metadata = self.store.tool_action_recovery_metadata(task["id"])
        self.assertEqual(metadata["status"], "expired")
        self.assertEqual(self.tool_calls, [])

    def test_handler_executes_validated_plan_through_trusted_orchestrator(self):
        calls = []
        def research(**kwargs):
            calls.append("research")
            return {"status": "completed", "evidence": "source-a"}
        def draft(**kwargs):
            calls.append("draft")
            self.assertEqual(kwargs["prior_results"]["research"]["result"]["evidence"], "source-a")
            return {"status": "completed", "artifact_id": "draft-a"}
        orchestrator = TaskOrchestrator(
            task_store=self.store,
            handlers={"research": research, "draft": draft},
        )
        handler = AgentTaskHandler(
            task_store=self.store,
            agent_loop=self.loop,
            tool_definitions=[],
            task_orchestrator=orchestrator,
        )
        task = self.store.submit(
            "agent",
            {
                "task_plan": {
                    "schema_version": 1,
                    "steps": [
                        {"id": "research", "title": "Gather evidence", "depends_on": []},
                        {"id": "draft", "title": "Prepare a draft", "depends_on": ["research"]},
                    ],
                },
                "task_context": {"request": "Prepare a grounded draft"},
            },
            approval_required=False, owner_id="owner-a", session_id="session-a",
        )
        claimed = self.store.claim_next("worker-plan")
        result = handler(claimed, cancel_check=lambda: False, on_event=lambda *_: None)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(calls, ["research", "draft"])
        self.assertEqual(self.model_calls, 0)
        saved = self.store.get_checkpoint(task["id"], "worker-plan")
        self.assertEqual(
            saved["checkpoint"]["working_state"]["task_plan_completed_step_ids"],
            ["research", "draft"],
        )

    def test_task_plan_resumes_committed_steps_after_explicit_retryable_failure(self):
        from core.task_worker_coordinator import RetryableTaskError

        calls = []
        attempts = {"draft": 0}

        def research(**kwargs):
            calls.append("research")
            return {"status": "completed", "evidence": "persisted"}

        def draft(**kwargs):
            attempts["draft"] += 1
            calls.append("draft")
            self.assertEqual(kwargs["prior_results"]["research"]["result"]["evidence"], "persisted")
            if attempts["draft"] == 1:
                raise RetryableTaskError("transient provider failure")
            return {"status": "completed", "artifact_id": "draft-1"}

        plan = {"schema_version": 1, "steps": [
            {"id": "research", "title": "Research", "depends_on": []},
            {"id": "draft", "title": "Draft", "depends_on": ["research"]},
        ]}
        orchestrator = TaskOrchestrator(
            task_store=self.store, handlers={"research": research, "draft": draft},
        )
        handler = AgentTaskHandler(
            task_store=self.store, agent_loop=self.loop, tool_definitions=[],
            task_orchestrator=orchestrator,
        )
        task = self.store.submit(
            "agent", {"task_plan": plan}, approval_required=False,
            owner_id="owner-a", session_id="session-a", max_attempts=3,
        )
        first = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-plan-a",
            handlers={"agent": handler},
        ).run_once()
        self.assertEqual(first["status"], "queued", first)
        self.assertEqual(calls, ["research", "draft"])
        queued = self.store.get(task["id"])
        self.assertEqual(queued["attempts"], 1)

        second = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-plan-b",
            handlers={"agent": handler},
        ).run_once()
        self.assertEqual(second["status"], "succeeded")
        self.assertEqual(calls, ["research", "draft", "draft"])
        final = self.store.get(task["id"])
        self.assertEqual(final["status"], "succeeded")
        self.assertEqual(
            final["result"]["task_plan_completed_step_ids"],
            ["research", "draft"],
        )

    def test_task_plan_cooperative_cancellation_is_finalized_by_coordinator(self):
        calls = []

        def research(**kwargs):
            calls.append("research")
            self.store.cancel(kwargs["task_id"], requested_by="owner-a")
            self.assertTrue(kwargs["cancel_check"]())
            return {"status": "completed", "evidence": "not-committed"}

        orchestrator = TaskOrchestrator(
            task_store=self.store, handlers={"research": research},
        )
        handler = AgentTaskHandler(
            task_store=self.store, agent_loop=self.loop, tool_definitions=[],
            task_orchestrator=orchestrator,
        )
        task = self.store.submit(
            "agent",
            {"task_plan": {"schema_version": 1, "steps": [
                {"id": "research", "title": "Research", "depends_on": []},
            ]}},
            approval_required=False, owner_id="owner-a", session_id="session-a",
        )
        result = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-plan-cancel",
            handlers={"agent": handler},
        ).run_once()
        self.assertEqual(result["status"], "recovery_required", result)
        self.assertEqual(result["reason"], "cancelled_after_step_dispatch")
        stored = self.store.get(task["id"])
        # The handler returned after cancellation, so its external outcome may
        # have occurred. Keep the task non-terminal for explicit reconciliation.
        self.assertEqual(stored["status"], "running")
        self.assertTrue(stored["cancel_requested"])
        self.assertIsNone(stored["result"])
        self.assertEqual(calls, ["research"])

    def test_plan_identity_is_pinned_before_first_handler_dispatch(self):
        from core.task_worker_coordinator import RetryableTaskError

        calls = []
        def research(**kwargs):
            calls.append("research")
            raise RetryableTaskError("simulated interruption after plan identity pinning")

        plan = {"schema_version": 1, "steps": [
            {"id": "research", "title": "Research", "depends_on": []},
        ]}
        orchestrator = TaskOrchestrator(task_store=self.store, handlers={"research": research})
        handler = AgentTaskHandler(
            task_store=self.store, agent_loop=self.loop, tool_definitions=[],
            task_orchestrator=orchestrator,
        )
        task = self.store.submit(
            "agent", {"task_plan": plan}, approval_required=False,
            owner_id="owner-a", session_id="session-a", max_attempts=2,
        )
        first = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-pin-a", handlers={"agent": handler},
        ).run_once()
        self.assertEqual(first["status"], "queued")
        self.assertEqual(calls, ["research"])

        changed = {"schema_version": 1, "steps": [
            {"id": "research", "title": "Changed research instructions", "depends_on": []},
        ]}
        with self.store._session() as db:
            db.execute(
                "UPDATE agent_tasks SET payload_json=? WHERE id=?",
                (json.dumps({"task_plan": changed}, sort_keys=True), task["id"]),
            )
        replacement = TaskOrchestrator(
            task_store=self.store,
            handlers={"research": lambda **kwargs: calls.append("changed") or {"status": "completed"}},
        )
        replacement_handler = AgentTaskHandler(
            task_store=self.store, agent_loop=self.loop, tool_definitions=[],
            task_orchestrator=replacement,
        )
        second = TaskWorkerCoordinator(
            task_store=self.store, worker_id="worker-pin-b", handlers={"agent": replacement_handler},
        ).run_once()
        self.assertEqual(second["status"], "failed")
        self.assertEqual(calls, ["research"])

    def test_task_plan_fails_closed_without_trusted_orchestrator(self):
        handler = AgentTaskHandler(
            task_store=self.store, agent_loop=self.loop, tool_definitions=[],
        )
        task = self.store.submit(
            "agent",
            {"task_plan": {"schema_version": 1, "steps": [
                {"id": "research", "title": "Research", "depends_on": []}]}},
            approval_required=False, owner_id="owner-a", session_id="session-a",
        )
        claimed = self.store.claim_next("worker-plan")
        with self.assertRaisesRegex(RuntimeError, "no trusted orchestrator"):
            handler(claimed, cancel_check=lambda: False, on_event=lambda *_: None)
        self.assertEqual(self.model_calls, 0)

    def test_worker_rejects_task_without_authenticated_owner_binding(self):
        task = self.store.submit(
            "agent", {"user_text": "Do something"}, approval_required=False,
        )
        result = self.worker.run_once()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(self.store.get(task["id"])["status"], "failed")


    def test_capability_bound_task_plan_requires_integrity_binding_before_handler(self):
        calls = []
        orchestrator = TaskOrchestrator(
            task_store=self.store,
            handlers={"prepare": lambda **kwargs: calls.append(True) or {
                "status": "completed"
            }},
        )
        handler = AgentTaskHandler(
            task_store=self.store,
            agent_loop=self.loop,
            tool_definitions=[],
            task_orchestrator=orchestrator,
            task_plan_capabilities={"prepare": ("research",)},
        )
        task = self.store.submit(
            "agent",
            {"task_plan": {"schema_version": 1, "steps": [
                {"id": "prepare", "title": "Prepare", "depends_on": []}
            ]}},
            approval_required=False, owner_id="owner-a", session_id="session-a",
        )
        claimed = self.store.claim_next("worker-bound-plan")
        with self.assertRaisesRegex(PermissionError, "require an executive proposal binding"):
            handler(claimed, cancel_check=lambda: False, on_event=lambda *_: None)
        self.assertEqual(calls, [])
        self.store.fail(task["id"], "worker-bound-plan", "test cleanup", retryable=False)

    def test_capability_bound_task_plan_rejects_mismatched_compiled_digest(self):
        calls = []
        orchestrator = TaskOrchestrator(
            task_store=self.store,
            handlers={"prepare": lambda **kwargs: calls.append(True) or {
                "status": "completed"
            }},
        )
        handler = AgentTaskHandler(
            task_store=self.store,
            agent_loop=self.loop,
            tool_definitions=[],
            task_orchestrator=orchestrator,
            task_plan_capabilities={"prepare": ("research",)},
        )
        from core.executive import ExecutivePlanner
        proposal = ExecutivePlanner().propose("Research a topic")
        plan = {"schema_version": 1, "steps": [
            {"id": "prepare", "title": "Prepare", "depends_on": []}
        ]}
        proposal_tasks = [{
            "task_id": item.task.task_id,
            "description": item.task.description,
            "required_capabilities": list(item.task.required_capabilities),
            "depends_on": list(item.task.depends_on),
            "requires_approval": item.task.requires_approval,
        } for item in proposal.tasks]
        task = self.store.submit(
            "agent",
            {"task_plan": plan, "executive_proposal_binding": {
                "schema_version": 1,
                "goal": proposal.goal,
                "request_digest": proposal.request_digest,
                "proposal_digest": proposal.proposal_digest,
                "task_plan_digest": "2" * 64,
                "proposal_tasks": proposal_tasks,
            }},
            approval_required=False, owner_id="owner-a", session_id="session-a",
        )
        claimed = self.store.claim_next("worker-bound-digest")
        with self.assertRaisesRegex(ValueError, "task-plan digest mismatch"):
            handler(claimed, cancel_check=lambda: False, on_event=lambda *_: None)
        self.assertEqual(calls, [])
        self.store.fail(task["id"], "worker-bound-digest", "test cleanup", retryable=False)


    def test_worker_rejects_tampered_proposal_graph_even_when_plan_digest_matches(self):
        from core.executive import ExecutivePlanner

        calls = []
        orchestrator = TaskOrchestrator(
            task_store=self.store,
            handlers={"research": lambda **kwargs: calls.append(True) or {
                "status": "completed"
            }},
        )
        handler = AgentTaskHandler(
            task_store=self.store,
            agent_loop=self.loop,
            tool_definitions=[],
            task_orchestrator=orchestrator,
            task_plan_capabilities={"research": ("research",)},
        )
        proposal = ExecutivePlanner().propose("Help me think through this")
        item = proposal.tasks[0].task
        plan = {"schema_version": 1, "steps": [{
            "id": item.task_id, "title": item.description,
            "depends_on": list(item.depends_on),
        }]}
        plan_digest = hashlib.sha256(json.dumps(
            plan, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")).hexdigest()
        proposal_tasks = [{
            "task_id": item.task_id,
            "description": "tampered proposal description",
            "required_capabilities": list(item.required_capabilities),
            "depends_on": list(item.depends_on),
            "requires_approval": item.requires_approval,
        }]
        task = self.store.submit(
            "agent",
            {"task_plan": plan, "executive_proposal_binding": {
                "schema_version": 1,
                "goal": proposal.goal,
                "request_digest": proposal.request_digest,
                "proposal_digest": proposal.proposal_digest,
                "task_plan_digest": plan_digest,
                "proposal_tasks": proposal_tasks,
            }},
            approval_required=False, owner_id="owner-a", session_id="session-a",
        )
        claimed = self.store.claim_next("worker-tampered-proposal")
        with self.assertRaisesRegex(ValueError, "task-graph digest mismatch"):
            handler(claimed, cancel_check=lambda: False, on_event=lambda *_: None)
        self.assertEqual(calls, [])
        self.store.fail(task["id"], "worker-tampered-proposal", "test cleanup", retryable=False)


if __name__ == "__main__":
    unittest.main()

import hashlib
import unittest

from core.executive import ExecutivePlanner
from core.planner import Planner


class ExecutivePlannerTests(unittest.TestCase):
    def test_proposal_combines_bounded_dag_with_catalog_discovery(self):
        result = ExecutivePlanner().propose(
            "Research and build a secure app, then test and report results"
        )
        self.assertEqual(result.activation_state, "proposal_only")
        self.assertFalse(result.dispatchable)
        self.assertEqual(
            result.request_digest,
            hashlib.sha256(result.goal.encode("utf-8")).hexdigest(),
        )
        by_id = {item.task.task_id: item for item in result.tasks}
        self.assertEqual(
            by_id["implementation"].task.depends_on,
            ("research",),
        )
        self.assertTrue(by_id["research"].candidate_capabilities)
        self.assertTrue(all(
            candidate["dispatchable"] is False
            for item in result.tasks
            for candidate in item.candidate_capabilities
        ))

    def test_catalog_candidates_are_not_promoted_to_runtime_agents(self):
        result = ExecutivePlanner().propose("Research the best local-first AI memory systems")
        candidates = [
            candidate
            for item in result.tasks
            for candidate in item.candidate_capabilities
        ]
        self.assertTrue(all(candidate["execution_mode"] == "not_implemented" for candidate in candidates))
        self.assertTrue(all(candidate["dispatchable"] is False for candidate in candidates))

    def test_planner_is_injected_and_limits_proposals(self):
        result = ExecutivePlanner(planner=Planner(max_steps=1)).propose("Help me reason about a design")
        self.assertEqual(len(result.tasks), 1)

    def test_invalid_goal_and_candidate_limit_are_rejected(self):
        for value in (0, 6, True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ExecutivePlanner(max_candidates=value)
        for goal in ("", "  ", "x" * 2001, None):
            with self.subTest(goal=goal), self.assertRaises(ValueError):
                ExecutivePlanner().propose(goal)


    def test_submission_routes_through_authorized_coordinator_without_dispatch(self):
        import tempfile
        from pathlib import Path
        from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
        from automation.task_runtime import TaskRuntime
        from automation.workflow_store import WorkflowRunStore

        with tempfile.TemporaryDirectory() as tmp:
            database = str(Path(tmp) / "yuki.sqlite3")
            store = WorkflowRunStore(database)
            runtime = TaskRuntime(
                store,
                authorize=lambda actor, action, task: actor == "owner" and action in {
                    "task:create", "task:read", "task:cancel"
                },
            )
            coordinator = SpecialistAgentCoordinator(
                runtime,
                database,
                [
                    SpecialistAgent("researcher", "Researcher", frozenset({"research"}), "emit"),
                    SpecialistAgent("builder", "Builder", frozenset({"coding"}), "emit"),
                    SpecialistAgent("tester", "Tester", frozenset({"testing"}), "emit"),
                    SpecialistAgent("reporter", "Reporter", frozenset({"reporting"}), "emit"),
                ],
                authorize=lambda actor, action, resource: actor == "owner" and action in {
                    "agent:plan", "agent:dispatch", "agent:read"
                },
            )
            proposal = ExecutivePlanner().propose(
                "Research and build a secure app, then test and report results"
            )
            plan = ExecutivePlanner().submit_proposal(
                proposal,
                coordinator=coordinator,
                actor_id="owner",
                idempotency_key="executive-proposal-1",
            )
            self.assertTrue(all(item.task_id is None for item in plan.subtasks))
            self.assertTrue(all(item.requires_approval for item in plan.subtasks if item.subtask_id != "summary"))
            self.assertFalse(any(item.status not in {"pending"} for item in plan.subtasks))

    def test_submission_does_not_bypass_coordinator_authorization(self):
        import tempfile
        from pathlib import Path
        from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
        from automation.task_runtime import TaskRuntime
        from automation.workflow_store import WorkflowRunStore

        with tempfile.TemporaryDirectory() as tmp:
            database = str(Path(tmp) / "yuki.sqlite3")
            runtime = TaskRuntime(
                WorkflowRunStore(database),
                authorize=lambda *_: True,
            )
            coordinator = SpecialistAgentCoordinator(
                runtime, database,
                [SpecialistAgent("researcher", "Researcher", frozenset({"research"}), "emit")],
                authorize=lambda *_: False,
            )
            proposal = ExecutivePlanner().propose("Research an unfamiliar topic")
            with self.assertRaises(PermissionError):
                ExecutivePlanner().submit_proposal(
                    proposal, coordinator=coordinator, actor_id="owner",
                    idempotency_key="denied-proposal",
                )

    def test_submission_rejects_task_graph_tampering_even_when_goal_digest_is_unchanged(self):
        from dataclasses import replace
        import tempfile
        from pathlib import Path
        from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
        from automation.task_runtime import TaskRuntime
        from automation.workflow_store import WorkflowRunStore

        with tempfile.TemporaryDirectory() as tmp:
            database = str(Path(tmp) / "yuki.sqlite3")
            runtime = TaskRuntime(WorkflowRunStore(database), authorize=lambda *_: True)
            coordinator = SpecialistAgentCoordinator(
                runtime, database,
                [SpecialistAgent("researcher", "Researcher", frozenset({"research"}), "emit")],
                authorize=lambda *_: True,
            )
            planner = ExecutivePlanner()
            proposal = planner.propose("Research a topic")
            changed_task = replace(
                proposal.tasks[0].task,
                description="Perform an unrelated privileged action",
            )
            changed_item = replace(proposal.tasks[0], task=changed_task)
            forged = replace(proposal, tasks=(changed_item, *proposal.tasks[1:]))
            self.assertEqual(forged.request_digest, proposal.request_digest)
            with self.assertRaisesRegex(ValueError, "task digest mismatch"):
                planner.submit_proposal(
                    forged, coordinator=coordinator, actor_id="owner",
                    idempotency_key="tampered-task-graph",
                )

    def test_submission_rejects_tampered_proposal_and_candidate_metadata_is_not_authority(self):
        from dataclasses import replace
        import tempfile
        from pathlib import Path
        from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
        from automation.task_runtime import TaskRuntime
        from automation.workflow_store import WorkflowRunStore

        with tempfile.TemporaryDirectory() as tmp:
            database = str(Path(tmp) / "yuki.sqlite3")
            runtime = TaskRuntime(WorkflowRunStore(database), authorize=lambda *_: True)
            coordinator = SpecialistAgentCoordinator(
                runtime, database,
                [SpecialistAgent("researcher", "Researcher", frozenset({"research"}), "emit")],
                authorize=lambda *_: True,
            )
            planner = ExecutivePlanner()
            proposal = planner.propose("Research a topic")
            forged = replace(proposal, dispatchable=True)
            with self.assertRaises(ValueError):
                planner.submit_proposal(
                    forged, coordinator=coordinator, actor_id="owner",
                    idempotency_key="forged-proposal",
                )

            forged_hint = replace(
                proposal,
                tasks=(replace(
                    proposal.tasks[0],
                    candidate_capabilities=({
                        "capability_id": "unregistered-privileged-capability",
                        "dispatchable": True,
                    },),
                ), *proposal.tasks[1:]),
            )
            accepted = planner.submit_proposal(
                forged_hint, coordinator=coordinator, actor_id="owner",
                idempotency_key="candidate-hint-is-not-authority",
            )
            self.assertTrue(all(item.status == "pending" for item in accepted.subtasks))


    def _task_runtime(self, root, capabilities=None):
        from core.agent_execution_loop import AgentExecutionLoop
        from core.guarded_tool_runtime import GuardedToolRuntime
        from core.structured_tool_protocol import StructuredToolProtocol
        from core.task_execution_runtime import TaskExecutionRuntime
        from core.task_tool_audit import SQLiteTaskToolAuditLog
        from core.tool_execution_ledger import SQLiteToolExecutionLedger
        from yuki_agent_runtime import TaskStore

        class NoApprovals:
            def authorize_tool(self, name):
                return False

        protocol = StructuredToolProtocol(GuardedToolRuntime({}, NoApprovals()))
        loop = AgentExecutionLoop(
            lambda **kwargs: {"text": "unused", "tool_calls": {"tool_calls": []}},
            protocol,
        )
        handlers = {
            "research": lambda **kwargs: {"status": "completed", "result": "research done"},
            "summary": lambda **kwargs: {"status": "completed", "result": "summary done"},
        }
        return TaskExecutionRuntime(
            task_store=TaskStore(root / "tasks.sqlite"),
            execution_ledger=SQLiteToolExecutionLedger(str(root / "ledger.sqlite")),
            audit_log=SQLiteTaskToolAuditLog(str(root / "audit.sqlite")),
            tool_protocol=protocol,
            agent_loop=loop,
            tool_definitions=[],
            worker_id="executive-worker",
            task_plan_handlers=handlers,
            task_plan_capabilities=capabilities or {
                "research": ("research",),
                "summary": ("reporting",),
            },
        )

    def test_compiler_requires_registered_handlers_and_trusted_capability_manifest(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            runtime = self._task_runtime(Path(tmp))
            proposal = ExecutivePlanner().propose("Research an unfamiliar topic")
            plan = ExecutivePlanner().compile_task_plan(
                proposal, task_execution_runtime=runtime,
            )
            self.assertEqual(
                [step["id"] for step in plan["steps"]],
                ["research", "summary"],
            )
            self.assertEqual(plan["steps"][1]["depends_on"], ["research"])

    def test_submission_is_owner_bound_and_remains_pending_explicit_task_approval(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            runtime = self._task_runtime(Path(tmp))
            planner = ExecutivePlanner()
            proposal = planner.propose("Research an unfamiliar topic")
            calls = []
            task = planner.submit_proposal_for_approval(
                proposal,
                task_execution_runtime=runtime,
                actor_id="owner-a",
                session_id="session-a",
                idempotency_key="executive-task-1",
                authorize=lambda actor, action, resource: (
                    calls.append((actor, action, resource)) or
                    actor == "owner-a" and action == "agent:plan"
                ),
            )
            self.assertEqual(task["status"], "queued")
            self.assertFalse(task["approved"])
            with self.assertRaises(KeyError):
                runtime.task_store.approve_owner_task(
                    task["id"], owner_id="owner-b", session_id="session-a",
                )
            with self.assertRaises(KeyError):
                runtime.task_store.approve_owner_task(
                    task["id"], owner_id="owner-a", session_id="session-b",
                )
            self.assertEqual(calls, [("owner-a", "agent:plan", proposal.proposal_digest)])
            self.assertEqual(
                task["payload"]["executive_proposal_binding"]["proposal_digest"],
                proposal.proposal_digest,
            )
            self.assertEqual(runtime.run_once(), None)
            approved = runtime.task_store.approve_owner_task(
                task["id"], owner_id="owner-a", session_id="session-a",
            )
            self.assertTrue(approved["approved"])
            result = runtime.run_once()
            self.assertEqual(result["status"], "succeeded")
            durable = runtime.task_store.get(task["id"])["result"]
            self.assertEqual(
                set(durable["task_plan_step_results"]),
                {"research", "summary"},
            )

    def test_compiler_rejects_unregistered_capability_or_handler(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            runtime = self._task_runtime(Path(tmp), capabilities={
                "research": ("research",),
                "summary": ("analytics",),
            })
            proposal = ExecutivePlanner().propose("Research an unfamiliar topic")
            with self.assertRaisesRegex(PermissionError, "does not declare"):
                ExecutivePlanner().compile_task_plan(
                    proposal, task_execution_runtime=runtime,
                )

    def test_submission_fails_closed_when_host_authorization_denies(self):
        import tempfile
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            runtime = self._task_runtime(Path(tmp))
            proposal = ExecutivePlanner().propose("Research an unfamiliar topic")
            with self.assertRaises(PermissionError):
                ExecutivePlanner().submit_proposal_for_approval(
                    proposal,
                    task_execution_runtime=runtime,
                    actor_id="owner-a",
                    session_id="session-a",
                    idempotency_key="denied-executive-task",
                    authorize=lambda *_: False,
                )



if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator, SubtaskSpec
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.authorization import AuthorizationDecision, Principal
from core.authorization_gateway import AuthorizationGateway
from core.delegation_authority import DelegationAuthority


class AllowPolicy:
    def __init__(self):
        self.requests = []

    def authorize(self, request):
        self.requests.append(request)
        return AuthorizationDecision(True, "decision-" + str(len(self.requests)),
                                     request.expected_policy_revision or "revision-1", "allowed")


class SpecialistCoordinatorAuthorizationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.database = str(Path(self.tmp.name) / "shared.sqlite3")
        self.store = WorkflowRunStore(self.database)
        self.policy = AllowPolicy()
        self.events = []
        self.gateway = AuthorizationGateway(
            self.policy, audit=lambda request, decision: self.events.append((request, decision)),
        )
        self.actor = Principal("alice", "human", tenant_id="tenant-a")
        self.agent = SpecialistAgent(
            "research", "Research specialist", frozenset({"research"}),
            "emit", frozenset({"task:progress"}),
        )

    def coordinator(self, runtime, *, workload_resolver=None, actor_resolver=None):
        return SpecialistAgentCoordinator(
            runtime, self.database, [self.agent],
            authorization_gateway=self.gateway,
            principal_for_actor=actor_resolver or (lambda actor: self.actor),
            workload_principal_for_agent=workload_resolver,
            policy_revision="revision-1",
        )

    def test_plan_and_read_use_shared_central_gateway(self):
        runtime = TaskRuntime(self.store, authorize=lambda *_: True)
        coordinator = self.coordinator(runtime)
        plan = coordinator.submit(
            actor_id="alice", idempotency_key="central-plan",
            subtasks=[SubtaskSpec("research-1", "Research", ("research",))],
        )
        self.assertEqual(plan.subtasks[0].agent_id, "research")
        self.assertEqual(self.policy.requests[0].action, "agent:plan")
        self.assertEqual(self.policy.requests[0].principal.principal_id, "alice")
        self.assertEqual(self.policy.requests[1].action, "agent:read")
        self.assertEqual(len(self.events), 2)

    def test_actor_resolver_mismatch_fails_closed(self):
        runtime = TaskRuntime(self.store, authorize=lambda *_: True)
        coordinator = self.coordinator(
            runtime, actor_resolver=lambda actor: Principal("mallory", "human"),
        )
        with self.assertRaises(PermissionError):
            coordinator.submit(
                actor_id="alice", idempotency_key="bad-principal",
                subtasks=[SubtaskSpec("research-1", "Research", ("research",))],
            )

    def test_issues_lease_and_scope_bound_workload_delegation(self):
        authority = DelegationAuthority(self.database)
        runtime = TaskRuntime(
            self.store, authorize=lambda actor, action, task: actor == "alice" and action == "task:create",
            delegation_authority=authority,
        )
        coordinator = self.coordinator(
            runtime,
            workload_resolver=lambda agent_id: Principal(
                "worker-1", "workload", tenant_id="tenant-a", agent_id=agent_id,
                permissions=frozenset({"task:progress"}),
            ),
        )
        plan = coordinator.submit(
            actor_id="alice", idempotency_key="delegated-plan",
            subtasks=[SubtaskSpec("research-1", "Research", ("research",))],
        )
        task = runtime.enqueue(
            actor_id="alice", idempotency_key="delegated-task", name="research",
            steps=[{"name": "run", "action": "emit", "argument": "work",
                    "requires_approval": False}],
        )
        claimed = self.store.claim_next(worker_id="worker-1")
        with coordinator._connect() as db:
            db.execute(
                "UPDATE agent_plan_subtasks SET task_id=?, status='running' "
                "WHERE plan_id=? AND subtask_id=?",
                (task.task_id, plan.plan_id, "research-1"),
            )
        grant = coordinator.issue_workload_delegation(
            actor_id="alice", plan_id=plan.plan_id, subtask_id="research-1",
            scopes={"task:progress"}, expires_at=int(time.time()) + 60,
        )
        verified = authority.verify(
            grant.delegation_id, grantee_id="worker-1", tenant_id="tenant-a",
            agent_id="research", task_id=task.task_id,
            lease_generation=claimed.lease_generation, scopes={"task:progress"},
        )
        self.assertEqual(verified.delegation_id, grant.delegation_id)

    def test_rejects_scope_outside_worker_grant(self):
        authority = DelegationAuthority(self.database)
        runtime = TaskRuntime(self.store, authorize=lambda *_: True, delegation_authority=authority)
        coordinator = self.coordinator(
            runtime,
            workload_resolver=lambda agent_id: Principal(
                "worker-1", "workload", tenant_id="tenant-a", agent_id=agent_id,
                permissions=frozenset({"task:progress"}),
            ),
        )
        plan = coordinator.submit(
            actor_id="alice", idempotency_key="scope-plan",
            subtasks=[SubtaskSpec("research-1", "Research", ("research",))],
        )
        with coordinator._connect() as db:
            db.execute(
                "UPDATE agent_plan_subtasks SET task_id='task-1' WHERE plan_id=? AND subtask_id=?",
                (plan.plan_id, "research-1"),
            )
        with self.assertRaises(ValueError):
            coordinator.issue_workload_delegation(
                actor_id="alice", plan_id=plan.plan_id, subtask_id="research-1",
                scopes={"task:admin"}, expires_at=int(time.time()) + 60,
            )


if __name__ == "__main__":
    unittest.main()

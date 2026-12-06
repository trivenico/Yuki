import unittest

from automation.agent_coordinator import SpecialistAgent, SpecialistAgentCoordinator
from automation.agent_execution_spec import AgentExecutionSpec
from automation.mission_execution_coordinator import MissionCoordinationError, MissionExecutionCoordinator
from automation.mission_orchestration import MissionOrchestrationService
from test_mission_review_store import MissionReviewStoreFixture


class MissionExecutionCoordinatorTests(MissionReviewStoreFixture, unittest.TestCase):
    def _coordinator(self, *, policy=None, authorize=None):
        orchestration = MissionOrchestrationService(self.missions, self.runtime)
        return MissionExecutionCoordinator(
            self.missions, self.runtime, orchestration,
            resolve_task_definition=lambda specialist, criteria: {
                "name": "agent-" + specialist + "-prepared",
                "steps": [{
                    "name": "work", "action": "emit", "requires_approval": True,
                    "argument": "; ".join(criteria),
                }],
            },
            authorize_coordination=authorize or (
                lambda actor, mission, action: actor == "alice"
                and mission == "review-mission" and action == "mission:coordinate"
            ),
            policy_check=policy or (
                lambda actor, mission, subtask, specialist: actor == "alice"
                and mission == "review-mission" and specialist == "researcher"
            ),
        )

    def test_prepares_only_ready_task_and_leaves_it_unapproved(self):
        coordinator = self._coordinator()
        result = coordinator.prepare_ready(
            actor_id="alice", mission_id="review-mission", limit=5,
        )
        self.assertEqual(result["tasks_created"], 0)
        # Existing fixture subtask is already succeeded; completed work is never re-enqueued.
        self.assertEqual(result["tasks_approved"], 0)
        self.assertEqual(result["tasks_executed"], 0)
        self.assertFalse(result["execution_started"])

    def test_ready_subtask_becomes_queued_task_and_link(self):
        self.missions.create(
            mission_id="coordination-mission", plan_id="coordination-plan", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["produce a source-backed summary"],
            }]},
        )
        coordinator = MissionExecutionCoordinator(
            self.missions, self.runtime,
            MissionOrchestrationService(self.missions, self.runtime),
            resolve_task_definition=lambda specialist, criteria: {
                "name": "agent-researcher-research-task",
                "steps": [{"name": "work", "action": "emit",
                           "argument": criteria[0], "requires_approval": True}],
            },
            authorize_coordination=lambda actor, mission, action: True,
            policy_check=lambda actor, mission, subtask, specialist: True,
        )
        result = coordinator.prepare_ready(
            actor_id="alice", mission_id="coordination-mission", limit=1,
        )
        self.assertEqual(result["tasks_created"], 1)
        self.assertEqual(result["tasks_approved"], 0)
        self.assertEqual(result["tasks_executed"], 0)
        task_id = result["prepared"][0]["task_id"]
        task = self.runtime.get(actor_id="alice", task_id=task_id)
        self.assertEqual(task.state, "queued")
        self.assertIsNone(self.workflow.get(task_id).approved_by)
        subtask = self.missions.list_subtasks(
            mission_id="coordination-mission", owner_id="alice"
        )[0]
        self.assertEqual(subtask["state"], "running")
        self.assertEqual(subtask["source_task_id"], task_id)
        projection = MissionOrchestrationService(self.missions, self.runtime).report(
            actor_id="alice", mission_id="coordination-mission"
        )
        self.assertEqual(projection["subtasks"][0]["orchestration_status"], "awaiting_approval")

    def test_capability_gap_blocks_task_materialization_before_enqueue(self):
        self.missions.create(
            mission_id="capability-gate-mission", plan_id="capability-gate-plan",
            owner_id="alice", plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["produce research"],
                "required_capabilities": ["research", "citation-management"],
            }]},
        )
        registry = SpecialistAgentCoordinator(
            self.runtime, str(self.tmp.name) + "/specialists.sqlite3",
            [SpecialistAgent(
                agent_id="researcher", name="Researcher",
                capabilities=frozenset({"research"}), action="emit",
            )],
            authorize=lambda actor, action, resource: (
                actor == "alice" and action == "agent:read"
            ),
        )
        coordinator = MissionExecutionCoordinator(
            self.missions, self.runtime,
            MissionOrchestrationService(self.missions, self.runtime),
            resolve_task_definition=lambda *args: self.fail(
                "task definition must not be resolved when capability requirements are unmet"
            ),
            authorize_coordination=lambda *args: True,
            policy_check=lambda *args: True,
            specialist_coordinator=registry,
        )
        result = coordinator.prepare_ready(
            actor_id="alice", mission_id="capability-gate-mission", limit=1,
        )
        self.assertEqual(result["tasks_created"], 0)
        self.assertEqual(result["skipped"], [{
            "subtask_id": "research",
            "reason": "capability_requirements_not_met",
            "missing_capabilities": ["citation-management"],
            "registry_revision": registry.registry_revision(actor_id="alice"),
        }])
        self.assertEqual(
            MissionOrchestrationService(self.missions, self.runtime).report(
                actor_id="alice", mission_id="capability-gate-mission",
            )["ready_subtasks"],
            ["research"],
        )

    def test_required_capabilities_must_be_bound_to_trusted_execution_spec(self):
        self.missions.create(
            mission_id="spec-capability-mission", plan_id="spec-capability-plan",
            owner_id="alice", plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["research"],
                "required_capabilities": ["research", "citation-management"],
            }]},
        )
        registry = SpecialistAgentCoordinator(
            self.runtime, str(self.tmp.name) + "/spec-capability-registry.sqlite3",
            [SpecialistAgent(
                agent_id="researcher", name="Researcher",
                capabilities=frozenset({"research", "citation-management"}),
                action="emit",
            )],
            authorize=lambda actor, action, resource: actor == "alice" and action == "agent:read",
        )
        spec = AgentExecutionSpec(
            spec_id="research-spec", role="researcher",
            instructions="Produce a source-backed research artifact.",
            capabilities=("research",),
        )
        self.runtime.execution_spec_resolver = lambda spec_id: spec if spec_id == spec.spec_id else None
        coordinator = MissionExecutionCoordinator(
            self.missions, self.runtime,
            MissionOrchestrationService(self.missions, self.runtime),
            resolve_task_definition=lambda specialist, criteria: {
                "name": "agent-researcher-spec-bound",
                "steps": [{"name": "work", "action": "emit",
                           "argument": criteria[0], "requires_approval": True}],
                "agent_execution_spec_id": "research-spec",
            },
            authorize_coordination=lambda *args: True,
            policy_check=lambda *args: True,
            specialist_coordinator=registry,
        )
        with self.assertRaisesRegex(MissionCoordinationError, "does not declare every required capability"):
            coordinator.prepare_ready(
                actor_id="alice", mission_id="spec-capability-mission", limit=1,
            )
        self.assertEqual(
            MissionOrchestrationService(self.missions, self.runtime).report(
                actor_id="alice", mission_id="spec-capability-mission",
            )["ready_subtasks"],
            ["research"],
        )

    def test_registry_revision_change_during_preparation_prevents_enqueue(self):
        self.missions.create(
            mission_id="capability-revision-mission",
            plan_id="capability-revision-plan", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["research"],
                "required_capabilities": ["research"],
            }]},
        )
        registry = SpecialistAgentCoordinator(
            self.runtime, str(self.tmp.name) + "/revision-registry.sqlite3",
            [SpecialistAgent(
                agent_id="researcher", name="Researcher",
                capabilities=frozenset({"research"}), action="emit",
            )],
            authorize=lambda actor, action, resource: (
                actor == "alice" and action in {"agent:read", "agent:manage"}
            ),
        )
        revision_spec = AgentExecutionSpec(
            spec_id="revision-research-spec", role="researcher",
            instructions="Produce a bounded research artifact.",
            capabilities=("research",),
        )
        self.runtime.execution_spec_resolver = (
            lambda spec_id: revision_spec if spec_id == revision_spec.spec_id else None
        )
        def resolve(specialist, criteria):
            registry.set_agent_enabled(
                actor_id="alice", agent_id="researcher", enabled=False,
            )
            return {
                "name": "agent-researcher-revision-check",
                "steps": [{"name": "work", "action": "emit",
                           "argument": criteria[0], "requires_approval": True}],
                "agent_execution_spec_id": "revision-research-spec",
            }
        coordinator = MissionExecutionCoordinator(
            self.missions, self.runtime,
            MissionOrchestrationService(self.missions, self.runtime),
            resolve_task_definition=resolve,
            authorize_coordination=lambda *args: True,
            policy_check=lambda *args: True,
            specialist_coordinator=registry,
        )
        result = coordinator.prepare_ready(
            actor_id="alice", mission_id="capability-revision-mission", limit=1,
        )
        self.assertEqual(result["tasks_created"], 0)
        self.assertEqual(result["skipped"][0]["reason"], "specialist_registry_changed_during_preparation")
        self.assertEqual(
            MissionOrchestrationService(self.missions, self.runtime).report(
                actor_id="alice", mission_id="capability-revision-mission",
            )["ready_subtasks"],
            ["research"],
        )

    def test_explicit_capability_requirements_fail_closed_without_registry(self):
        self.missions.create(
            mission_id="unconfigured-capability-mission",
            plan_id="unconfigured-capability-plan", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["research"],
                "required_capabilities": ["research"],
            }]},
        )
        coordinator = MissionExecutionCoordinator(
            self.missions, self.runtime,
            MissionOrchestrationService(self.missions, self.runtime),
            resolve_task_definition=lambda *args: self.fail("resolver must not run"),
            authorize_coordination=lambda *args: True,
            policy_check=lambda *args: True,
        )
        with self.assertRaises(MissionCoordinationError):
            coordinator.prepare_ready(
                actor_id="alice", mission_id="unconfigured-capability-mission",
            )
        self.assertEqual(
            MissionOrchestrationService(self.missions, self.runtime).report(
                actor_id="alice", mission_id="unconfigured-capability-mission",
            )["ready_subtasks"],
            ["research"],
        )

    def test_policy_denial_creates_no_task(self):
        self.missions.create(
            mission_id="denied-mission", plan_id="denied-plan", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["research"],
            }]},
        )
        coordinator = MissionExecutionCoordinator(
            self.missions, self.runtime,
            MissionOrchestrationService(self.missions, self.runtime),
            resolve_task_definition=lambda *args: self.fail("resolver must not run"),
            authorize_coordination=lambda *args: True,
            policy_check=lambda *args: False,
        )
        with self.assertRaises(PermissionError):
            coordinator.prepare_ready(actor_id="alice", mission_id="denied-mission")
        report = MissionOrchestrationService(self.missions, self.runtime).report(
            actor_id="alice", mission_id="denied-mission"
        )
        self.assertEqual(report["ready_subtasks"], ["research"])

    def test_resolver_failure_fails_closed_without_link(self):
        self.missions.create(
            mission_id="resolver-mission", plan_id="resolver-plan", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["research"],
            }]},
        )
        coordinator = MissionExecutionCoordinator(
            self.missions, self.runtime,
            MissionOrchestrationService(self.missions, self.runtime),
            resolve_task_definition=lambda *args: {"name": "unsafe", "steps": [], "path": "/tmp"},
            authorize_coordination=lambda *args: True,
            policy_check=lambda *args: True,
        )
        with self.assertRaises(RuntimeError):
            coordinator.prepare_ready(actor_id="alice", mission_id="resolver-mission")
        report = MissionOrchestrationService(self.missions, self.runtime).report(
            actor_id="alice", mission_id="resolver-mission"
        )
        self.assertEqual(report["ready_subtasks"], ["research"])


    def test_rejects_definition_not_bound_to_assigned_specialist(self):
        self.missions.create(
            mission_id="binding-mission", plan_id="binding-plan", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["research"],
            }]},
        )
        for name, approval in (
            ("agent-other-specialist-task", True),
            ("agent-researcher-task", False),
        ):
            coordinator = MissionExecutionCoordinator(
                self.missions, self.runtime,
                MissionOrchestrationService(self.missions, self.runtime),
                resolve_task_definition=lambda *args, task_name=name, requires=approval: {
                    "name": task_name,
                    "steps": [{"name": "work", "action": "emit",
                               "argument": "research", "requires_approval": requires}],
                },
                authorize_coordination=lambda *args: True,
                policy_check=lambda *args: True,
            )
            with self.assertRaises(RuntimeError):
                coordinator.prepare_ready(actor_id="alice", mission_id="binding-mission")
            self.assertEqual(
                MissionOrchestrationService(self.missions, self.runtime).report(
                    actor_id="alice", mission_id="binding-mission"
                )["ready_subtasks"],
                ["research"],
            )

    def test_batch_is_bounded(self):
        with self.assertRaises(ValueError):
            self._coordinator().prepare_ready(
                actor_id="alice", mission_id="review-mission", limit=21,
            )

    def test_retries_task_creation_after_crash_before_mission_link(self):
        self.missions.create(
            mission_id="crash-mission", plan_id="crash-plan", owner_id="alice",
            plan={"subtasks": [{
                "subtask_id": "research", "executor_agent_id": "researcher",
                "dependencies": [], "acceptance_criteria": ["research"],
            }]},
        )
        coordinator = MissionExecutionCoordinator(
            self.missions, self.runtime,
            MissionOrchestrationService(self.missions, self.runtime),
            resolve_task_definition=lambda specialist, criteria: {
                "name": "agent-researcher-crash-safe-research",
                "steps": [{"name": "work", "action": "emit",
                           "argument": criteria[0], "requires_approval": True}],
            },
            authorize_coordination=lambda *args: True,
            policy_check=lambda *args: True,
        )
        original_link = self.missions.link_task
        calls = {"count": 0}
        def fail_once(**kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("simulated process interruption")
            return original_link(**kwargs)
        self.missions.link_task = fail_once
        with self.assertRaises(RuntimeError):
            coordinator.prepare_ready(
                actor_id="alice", mission_id="crash-mission", limit=1,
            )
        self.missions.link_task = original_link
        result = coordinator.prepare_ready(
            actor_id="alice", mission_id="crash-mission", limit=1,
        )
        self.assertEqual(result["tasks_created"], 1)
        self.assertEqual(len(self.workflow.list_runs(limit=100)), 2)
        linked = self.missions.list_task_links(
            mission_id="crash-mission", owner_id="alice"
        )
        self.assertEqual(len(linked), 1)
        self.assertEqual(linked[0]["task_id"], result["prepared"][0]["task_id"])


if __name__ == "__main__":
    unittest.main()

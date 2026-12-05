import tempfile
import unittest
from pathlib import Path
from dataclasses import replace

from core.auth import BuiltInAuthService, SingleOwnerAuthService
from core.mission_authorization import SingleOwnerMissionAuthorizer
from automation.agent_coordinator import SpecialistAgent
from automation.mission_runtime import build_single_owner_mission_runtime
from automation.workflow_store import WorkflowRunStore


class SingleOwnerMissionAuthorizerTests(unittest.TestCase):
    def test_allows_known_actions_only_for_authenticated_owner_id(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = SingleOwnerAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000
            )
            owner = auth.bootstrap_owner("owner@example.com", "a-long-test-password")
            authorize = SingleOwnerMissionAuthorizer(auth)
            self.assertEqual(authorize.owner_id, owner.user_id)
            self.assertTrue(authorize(owner.user_id, "mission:propose", ""))
            self.assertTrue(authorize(owner.user_id, "task:approve", "task-1"))
            self.assertFalse(authorize("another-user", "mission:propose", ""))
            self.assertFalse(authorize(owner.user_id, "arbitrary:admin", ""))

    def test_rejects_malformed_actor_and_resource(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = SingleOwnerAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000
            )
            owner = auth.bootstrap_owner("owner@example.com", "a-long-test-password")
            authorize = SingleOwnerMissionAuthorizer(auth)
            self.assertFalse(authorize(owner.user_id + "\x00", "mission:read", ""))
            self.assertFalse(authorize(owner.user_id, "mission:read", "\x00"))
            self.assertFalse(authorize(None, "mission:read", ""))

    def test_requires_single_owner_auth_service_and_bootstrapped_admin(self):
        with tempfile.TemporaryDirectory() as directory:
            multi = BuiltInAuthService(
                str(Path(directory) / "multi.sqlite"), password_iterations=100_000
            )
            with self.assertRaisesRegex(TypeError, "SingleOwnerAuthService"):
                SingleOwnerMissionAuthorizer(multi)
            auth = SingleOwnerAuthService(
                str(Path(directory) / "empty.sqlite"), password_iterations=100_000
            )
            with self.assertRaisesRegex(RuntimeError, "one_admin"):
                SingleOwnerMissionAuthorizer(auth)


class SingleOwnerMissionRuntimeCompositionTests(unittest.TestCase):
    def test_composition_shares_one_runtime_and_keeps_execution_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = SingleOwnerAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000
            )
            owner = auth.bootstrap_owner("owner@example.com", "a-long-test-password")
            services = build_single_owner_mission_runtime(
                auth_service=auth,
                database_path=str(Path(directory) / "yuki.sqlite"),
                agents=(
                    SpecialistAgent(
                        "researcher", "Research specialist",
                        frozenset({"research"}), "emit",
                    ),
                ),
            )
            self.assertIs(services.coordinator.runtime, services.task_runtime)
            self.assertIs(services.task_runtime.store, services.workflow_store)
            self.assertIs(services.materializer.coordinator, services.coordinator)
            self.assertIs(services.materializer.proposals, services.proposals)
            self.assertIsNone(services.worker)
            self.assertIsNone(services.delegation_loop)
            self.assertTrue(services.authorizer.authorize(
                owner.user_id, "mission:propose", ""
            ))
            self.assertTrue(services.authorizer.authorize_task_runtime(
                "yuki-specialist-worker", "task:complete", "task-123"
            ))
            self.assertFalse(services.authorizer.authorize_task_runtime(
                "yuki-specialist-worker", "task:create", ""
            ))
            self.assertFalse(services.authorizer.authorize_task_runtime(
                "untrusted-model", "task:complete", "task-123"
            ))

    def test_composition_rejects_mismatched_shared_store(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = SingleOwnerAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000
            )
            auth.bootstrap_owner("owner@example.com", "a-long-test-password")
            services = build_single_owner_mission_runtime(
                auth_service=auth,
                database_path=str(Path(directory) / "yuki.sqlite"),
                agents=(SpecialistAgent(
                    "researcher", "Research specialist",
                    frozenset({"research"}), "emit",
                ),),
            )
            other_store = WorkflowRunStore(str(Path(directory) / "other.sqlite"))
            with self.assertRaisesRegex(ValueError, "share the composed workflow_store"):
                replace(services, workflow_store=other_store)

    def test_composition_requires_reviewed_agent_definitions(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = SingleOwnerAuthService(
                str(Path(directory) / "auth.sqlite"), password_iterations=100_000
            )
            auth.bootstrap_owner("owner@example.com", "a-long-test-password")
            with self.assertRaisesRegex(ValueError, "reviewed specialist agent"):
                build_single_owner_mission_runtime(
                    auth_service=auth,
                    database_path=str(Path(directory) / "yuki.sqlite"),
                    agents=(),
                )

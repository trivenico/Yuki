import tempfile
import unittest
from pathlib import Path

from automation.single_owner_mission_authorizer import SingleOwnerMissionAuthorizer
from core.auth import BuiltInAuthService, SingleOwnerAuthService


class SingleOwnerMissionAuthorizerTests(unittest.TestCase):
    def _owner(self, root):
        auth = SingleOwnerAuthService(str(Path(root) / "auth.sqlite"), password_iterations=100_000)
        auth.bootstrap_owner("owner", "a-long-test-password")
        return auth

    def test_authorizes_only_allowlisted_actions_for_sole_owner(self):
        with tempfile.TemporaryDirectory() as root:
            auth = self._owner(root)
            policy = SingleOwnerMissionAuthorizer(auth)
            self.assertTrue(policy.authorize(policy.owner_id, "mission:propose"))
            self.assertTrue(policy.authorize(policy.owner_id, "task:approve", "task-123"))
            self.assertTrue(policy.authorize(policy.owner_id, "agent:dispatch", "plan-456"))
            self.assertFalse(policy.authorize(policy.owner_id, "unknown:action"))
            self.assertFalse(policy.authorize("another-owner", "mission:propose"))
            self.assertFalse(policy.authorize("specialist-agent", "mission:approve", "proposal-123"))
            self.assertFalse(policy.authorize(policy.owner_id, "task:approve", "bad\\x00resource"))

    def test_worker_identity_has_only_bounded_task_execution_permissions(self):
        with tempfile.TemporaryDirectory() as root:
            auth = self._owner(root)
            policy = SingleOwnerMissionAuthorizer(auth)
            worker = policy.WORKER_PRINCIPAL_ID
            self.assertTrue(policy.authorize_task_runtime(worker, "task:read", "task-1"))
            self.assertTrue(policy.authorize_task_runtime(worker, "task:complete", "task-1"))
            self.assertTrue(policy.authorize_task_runtime(worker, "task:fail", "task-1"))
            self.assertFalse(policy.authorize_task_runtime(worker, "task:approve", "task-1"))
            self.assertFalse(policy.authorize_task_runtime(worker, "task:create", ""))
            self.assertFalse(policy.authorize_task_runtime(worker, "task:retry", "task-1"))
            self.assertFalse(policy.authorize_task_runtime(worker, "agent:dispatch", "plan-1"))
            self.assertFalse(policy.authorize_task_runtime(worker, ["task:complete"], "task-1"))
            self.assertTrue(policy.authorize_task_runtime(policy.owner_id, "task:approve", "task-1"))

    def test_recovery_authority_is_separate_from_worker_execution(self):
        with tempfile.TemporaryDirectory() as root:
            policy = SingleOwnerMissionAuthorizer(self._owner(root))
            worker = policy.WORKER_PRINCIPAL_ID
            supervisor = policy.SUPERVISOR_PRINCIPAL_ID
            self.assertFalse(policy.authorize_task_runtime(worker, "task:recover", ""))
            self.assertTrue(policy.authorize_task_runtime(supervisor, "task:recover", ""))
            self.assertFalse(policy.authorize_task_runtime(supervisor, "task:complete", "task-1"))
            self.assertFalse(policy.authorize_task_runtime(supervisor, "task:create", ""))
            self.assertFalse(policy.authorize_task_runtime(supervisor, "task:recover", "\\x00"))

    def test_rejects_multi_user_auth_service_type(self):
        with tempfile.TemporaryDirectory() as root:
            auth = BuiltInAuthService(str(Path(root) / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaises(TypeError):
                SingleOwnerMissionAuthorizer(auth)

    def test_rejects_unbootstrapped_owner(self):
        with tempfile.TemporaryDirectory() as root:
            auth = SingleOwnerAuthService(str(Path(root) / "auth.sqlite"), password_iterations=100_000)
            with self.assertRaises(PermissionError):
                SingleOwnerMissionAuthorizer(auth)

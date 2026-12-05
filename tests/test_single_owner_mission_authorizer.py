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
            self.assertTrue(policy.authorize(policy.owner_id, "task:approve", policy.owner_id))
            self.assertFalse(policy.authorize(policy.owner_id, "unknown:action"))
            self.assertFalse(policy.authorize("another-owner", "mission:propose"))
            self.assertFalse(policy.authorize(policy.owner_id, "mission:approve", "specialist-agent"))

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

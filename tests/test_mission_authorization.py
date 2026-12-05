import tempfile
import unittest
from pathlib import Path

from core.auth import BuiltInAuthService, SingleOwnerAuthService
from core.mission_authorization import SingleOwnerMissionAuthorizer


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

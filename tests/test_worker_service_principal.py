import unittest

from automation.worker_service_principal import (
    WORKER_SERVICE_GRANTS,
    WorkerServicePrincipal,
    compose_task_authorizer,
)


class WorkerServicePrincipalTests(unittest.TestCase):
    def setUp(self):
        self.principal = WorkerServicePrincipal("svc:yuki-specialist-worker")

    def test_identity_has_exact_fixed_worker_grants(self):
        self.assertEqual(self.principal.grants, WORKER_SERVICE_GRANTS)
        self.assertEqual(len(self.principal.grants), 5)
        for action in WORKER_SERVICE_GRANTS:
            with self.subTest(action=action):
                self.assertTrue(self.principal.authorize(self.principal.actor_id, action, "task-1"))

    def test_worker_cannot_read_artifacts_cancel_or_manage_users(self):
        denied = {
            "task:read:any",
            "task:artifact:any",
            "task:cancel:any",
            "task:approve:any",
            "users:manage",
            "agents:manage",
            "task:complete",
        }
        for action in denied:
            with self.subTest(action=action):
                self.assertFalse(self.principal.authorize(self.principal.actor_id, action, "task-1"))

    def test_other_actor_cannot_use_service_grants(self):
        for action in WORKER_SERVICE_GRANTS:
            with self.subTest(action=action):
                self.assertFalse(self.principal.authorize("alice", action, "task-1"))

    def test_composed_authorizer_reserves_service_identity(self):
        user_grants = {"task:read", "task:cancel", "agents:manage"}
        calls = []
        def user_authorize(actor, action, task_id):
            calls.append((actor, action, task_id))
            return actor == "alice" and action in user_grants

        authorize = compose_task_authorizer(self.principal, user_authorize=user_authorize)
        self.assertTrue(authorize("alice", "task:read", "task-1"))
        self.assertTrue(authorize(self.principal.actor_id, "task:complete:any", "task-1"))
        self.assertFalse(authorize(self.principal.actor_id, "agents:manage", "task-1"))
        self.assertFalse(authorize("bob", "task:read", "task-1"))
        self.assertEqual(calls, [("alice", "task:read", "task-1"), ("bob", "task:read", "task-1")])

    def test_user_policy_errors_fail_closed(self):
        authorize = compose_task_authorizer(
            self.principal,
            user_authorize=lambda *_: (_ for _ in ()).throw(RuntimeError("private")),
        )
        self.assertFalse(authorize("alice", "task:read", "task-1"))
        self.assertTrue(authorize(self.principal.actor_id, "task:recover", ""))

    def test_rejects_invalid_identity_and_policy(self):
        for actor_id in ("", "  ", "x" * 201, "bad\x00actor", None):
            with self.subTest(actor_id=actor_id), self.assertRaises(ValueError):
                WorkerServicePrincipal(actor_id)
        with self.assertRaises(TypeError):
            compose_task_authorizer(object())
        with self.assertRaises(TypeError):
            compose_task_authorizer(self.principal, user_authorize=object())


if __name__ == "__main__":
    unittest.main()

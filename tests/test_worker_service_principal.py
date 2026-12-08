import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.auth import BuiltInAuthService

from automation.worker_service_principal import (
    WORKER_SERVICE_GRANTS,
    WorkerServicePrincipal,
    compose_task_authorizer,
    validate_worker_service_identity,
    build_worker_task_runtime,
)


class WorkerServicePrincipalTests(unittest.TestCase):
    def setUp(self):
        self.principal = WorkerServicePrincipal("svc:yuki-specialist-worker")

    def test_identity_has_exact_fixed_worker_grants(self):
        self.assertEqual(self.principal.grants, WORKER_SERVICE_GRANTS)
        self.assertEqual(len(self.principal.grants), 5)
        self.assertTrue(self.principal.authorize(self.principal.actor_id, "task:recover", ""))
        for action in WORKER_SERVICE_GRANTS - {"task:recover"}:
            with self.subTest(action=action):
                self.assertTrue(self.principal.authorize(self.principal.actor_id, action, "task-1"))

    def test_worker_cannot_read_artifacts_cancel_or_manage_users(self):
        denied = {
            "task:read:any", "task:artifact:any", "task:cancel:any",
            "task:approve:any", "users:manage", "agents:manage",
            "task:complete", "task:recover:any",
        }
        for action in denied:
            with self.subTest(action=action):
                self.assertFalse(self.principal.authorize(self.principal.actor_id, action, "task-1"))

    def test_task_scoped_grants_require_a_valid_task_id(self):
        for task_id in ("", " ", "x" * 201, "bad\x00task", None):
            with self.subTest(task_id=task_id):
                self.assertFalse(self.principal.authorize(
                    self.principal.actor_id, "task:complete:any", task_id,
                ))
        self.assertFalse(self.principal.authorize(
            self.principal.actor_id, "task:recover", "unexpected-task",
        ))
        self.assertFalse(self.principal.authorize(
            self.principal.actor_id, "task:complete:any", "bad\x00task",
        ))
        self.assertFalse(self.principal.authorize(
            self.principal.actor_id, [], "task-1",
        ))
        self.assertFalse(self.principal.authorize(
            self.principal.actor_id, "task:complete:any", [],
        ))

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

    def test_identity_validation_rejects_human_account_collision(self):
        auth = SimpleNamespace(list_users=lambda: [
            SimpleNamespace(user_id="human-user"),
        ])
        self.assertIs(validate_worker_service_identity(self.principal, auth_service=auth), self.principal)
        colliding = WorkerServicePrincipal("human-user")
        with self.assertRaisesRegex(ValueError, "conflicts_with_user"):
            validate_worker_service_identity(colliding, auth_service=auth)

    def test_identity_validation_fails_closed_on_inventory_error(self):
        auth = SimpleNamespace(list_users=lambda: (_ for _ in ()).throw(RuntimeError("private")))
        with self.assertRaisesRegex(RuntimeError, "validation_failed"):
            validate_worker_service_identity(self.principal, auth_service=auth)
        with self.assertRaises(TypeError):
            validate_worker_service_identity(self.principal, auth_service=object())

    def test_identity_validation_uses_real_builtin_auth_account_inventory(self):
        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite3"))
            human = auth.bootstrap_admin("owner-admin", "a-secure-test-password")
            validated = validate_worker_service_identity(self.principal, auth_service=auth)
            self.assertIs(validated, self.principal)

            colliding = WorkerServicePrincipal(human.user_id)
            with self.assertRaisesRegex(ValueError, "conflicts_with_user"):
                validate_worker_service_identity(colliding, auth_service=auth)

    def test_worker_task_runtime_uses_injected_shared_store_and_validated_identity(self):
        from automation.workflow_store import WorkflowRunStore

        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite3"))
            auth.bootstrap_admin("owner-admin", "a-secure-test-password")
            store = WorkflowRunStore(str(Path(directory) / "workflow.sqlite3"))
            calls = []

            def user_authorize(actor, action, task_id):
                calls.append((actor, action, task_id))
                return actor == "owner-admin" and action == "task:create"

            runtime = build_worker_task_runtime(
                store=store, service_principal=self.principal,
                auth_service=auth, user_authorize=user_authorize,
            )
            self.assertIs(runtime.store, store)
            self.assertTrue(runtime._allowed(self.principal.actor_id, "task:recover", ""))
            self.assertFalse(runtime._allowed(self.principal.actor_id, "users:manage", ""))
            self.assertTrue(runtime._allowed("owner-admin", "task:create", ""))
            self.assertEqual(calls, [("owner-admin", "task:create", "")])

    def test_worker_task_runtime_rejects_human_identity_collision(self):
        from automation.workflow_store import WorkflowRunStore

        with tempfile.TemporaryDirectory() as directory:
            auth = BuiltInAuthService(str(Path(directory) / "auth.sqlite3"))
            human = auth.bootstrap_admin("owner-admin", "a-secure-test-password")
            store = WorkflowRunStore(str(Path(directory) / "workflow.sqlite3"))
            with self.assertRaisesRegex(ValueError, "conflicts_with_user"):
                build_worker_task_runtime(
                    store=store,
                    service_principal=WorkerServicePrincipal(human.user_id),
                    auth_service=auth,
                    user_authorize=lambda *_: True,
                )

    def test_rejects_invalid_identity_and_policy(self):
        for actor_id in ("", "  ", " x ", "x" * 201, "bad\x00actor", None):
            with self.subTest(actor_id=actor_id), self.assertRaises(ValueError):
                WorkerServicePrincipal(actor_id)
        with self.assertRaises(TypeError):
            compose_task_authorizer(object())
        with self.assertRaises(TypeError):
            compose_task_authorizer(self.principal, user_authorize=object())


if __name__ == "__main__":
    unittest.main()

import asyncio
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from api.tasks import AuthenticatedTaskAPI
from automation.task_runtime import TaskRuntime
from automation.workflow_store import WorkflowRunStore
from core.auth import BuiltInAuthService


class AuthenticatedTaskAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite3"), password_iterations=100_000)
        self.admin = self.auth.bootstrap_admin("owner.admin", "correct horse battery staple")
        self.admin_session = self.auth.authenticate("owner.admin", "correct horse battery staple")
        self.user_a = self.auth.create_account("owner.alpha", "correct horse battery staple")
        self.user_b = self.auth.create_account("owner.bravo", "correct horse battery staple")
        self.session_a = self.auth.authenticate("owner.alpha", "correct horse battery staple")
        self.session_b = self.auth.authenticate("owner.bravo", "correct horse battery staple")
        self.store = WorkflowRunStore(str(root / "tasks.sqlite3"))
        self.tasks = TaskRuntime(self.store, authorize=self.auth.task_runtime_authorizer())
        self.app = AuthenticatedTaskAPI(self._downstream, self.auth, self.tasks)
        self.task_a = self.store.create(
            idempotency_key="owner-a-task", workflow_name="Owner A task",
            definition=[{"name": "inspect", "action": "emit"}], owner_id=self.user_a.user_id,
        )
        self.store.append_task_event(
            self.task_a.run_id, kind="task.created", actor_id=self.user_a.user_id,
            payload={"name": "Owner A task", "step_count": 1},
            expected_version=self.task_a.version,
        )
        self.task_b = self.store.create(
            idempotency_key="owner-b-task", workflow_name="Owner B task",
            definition=[{"name": "private", "action": "emit"}], owner_id=self.user_b.user_id,
        )

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    async def _downstream(scope, receive, send):
        body = b'{"downstream":true}'
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    def request(self, path, token=None, method="GET", query=b"", body=b"", extra_headers=None):
        sent = []
        headers = [] if token is None else [(b"authorization", ("Bearer " + token).encode("ascii"))]
        headers.extend(extra_headers or [])
        scope = {
            "type": "http", "method": method, "path": path,
            "query_string": query, "headers": headers,
        }
        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}
        async def send(message):
            sent.append(message)
        asyncio.run(self.app(scope, receive, send))
        status = next(item["status"] for item in sent if item["type"] == "http.response.start")
        body = next(item["body"] for item in sent if item["type"] == "http.response.body")
        return status, json.loads(body)

    def test_list_returns_only_authenticated_owners_tasks(self):
        status, body = self.request("/v1/tasks", self.session_a.token)
        self.assertEqual(status, 200)
        self.assertEqual([item["task_id"] for item in body["tasks"]], [self.task_a.run_id])

    def test_list_accepts_empty_query_string_and_rejects_malformed_nonempty_query(self):
        status, body = self.request("/v1/tasks", self.session_a.token, query=b"")
        self.assertEqual(status, 200)
        self.assertEqual([item["task_id"] for item in body["tasks"]], [self.task_a.run_id])

        status, body = self.request("/v1/tasks", self.session_a.token, query=b"limit")
        self.assertEqual((status, body["error"]), (400, "invalid_request"))

    def test_detail_and_events_are_owner_scoped(self):
        status, body = self.request("/v1/tasks/" + self.task_a.run_id, self.session_a.token)
        self.assertEqual(status, 200)
        self.assertEqual(body["task_id"], self.task_a.run_id)
        status, body = self.request("/v1/tasks/" + self.task_b.run_id, self.session_a.token)
        self.assertEqual(status, 404)
        status, body = self.request("/v1/tasks/" + self.task_a.run_id + "/events", self.session_a.token)
        self.assertEqual(status, 200)
        self.assertEqual([event["kind"] for event in body["events"]], ["task.created"])

    def test_revoked_session_is_rejected(self):
        self.assertTrue(self.auth.revoke_session(self.session_a.token))
        status, body = self.request("/v1/tasks", self.session_a.token)
        self.assertEqual((status, body["error"]), (401, "authentication_required"))

    def test_bounds_and_methods_are_enforced(self):
        status, _ = self.request("/v1/tasks", self.session_a.token, query=b"limit=101")
        self.assertEqual(status, 400)
        status, _ = self.request("/v1/tasks/" + self.task_a.run_id + "/events", self.session_a.token, method="POST")
        self.assertEqual(status, 405)
        status, _ = self.request("/v1/tasks", self.session_a.token, query=b"limit=2&limit=3")
        self.assertEqual(status, 400)

    def test_missing_authentication_is_rejected(self):
        status, body = self.request("/v1/tasks")
        self.assertEqual((status, body["error"]), (401, "authentication_required"))


    def test_query_parser_rejects_oversized_and_malformed_queries(self):
        status, body = self.request(
            "/v1/tasks", self.session_a.token, query=b"x=" + b"a" * 2048,
        )
        self.assertEqual((status, body["error"]), (400, "invalid_query"))
        status, body = self.request(
            "/v1/tasks", self.session_a.token, query=b"limit",
        )
        self.assertEqual((status, body["error"]), (400, "invalid_request"))
        status, body = self.request(
            "/v1/tasks", self.session_a.token,
            query=b"&".join([b"limit=1"] * 9),
        )
        self.assertEqual((status, body["error"]), (400, "invalid_request"))

    def test_authenticated_owner_can_create_queued_task_idempotently(self):
        body = json.dumps({
            "name": "Summarize a local document",
            "steps": [{"name": "inspect", "action": "emit", "argument": "summary",
                       "requires_approval": False}],
        }).encode("utf-8")
        headers = [
            (b"content-type", b"application/json"),
            (b"idempotency-key", b"create-task-001"),
        ]
        status, created = self.request(
            "/v1/tasks", self.session_a.token, method="POST",
            body=body, extra_headers=headers,
        )
        self.assertEqual(status, 201)
        self.assertEqual(created["state"], "queued")
        self.assertEqual(created["name"], "Summarize a local document")
        self.assertIsNone(created["lease_owner"])
        persisted = self.store.get(created["task_id"])
        self.assertIsNone(persisted.approved_by)
        self.assertTrue(self.store._requires_approval(persisted.definition))
        self.assertTrue(persisted.definition[0]["requires_approval"])
        status, repeated = self.request(
            "/v1/tasks", self.session_a.token, method="POST",
            body=body, extra_headers=headers,
        )
        self.assertEqual(status, 201)
        self.assertEqual(repeated["task_id"], created["task_id"])
        direct = self.tasks.list_task_summaries(actor_id=self.user_a.user_id)
        self.assertIn(created["task_id"], [item.task_id for item in direct])
        status, listed = self.request("/v1/tasks", self.session_a.token)
        self.assertEqual(status, 200, listed)
        self.assertIn(created["task_id"], [item["task_id"] for item in listed["tasks"]])

    def test_task_creation_requires_idempotency_key_and_strict_json(self):
        headers = [(b"content-type", b"application/json")]
        status, body = self.request(
            "/v1/tasks", self.session_a.token, method="POST",
            body=b'{"name":"x","steps":[{"name":"s","action":"emit","argument":"x"}]}',
            extra_headers=headers,
        )
        self.assertEqual((status, body["error"]), (400, "invalid_request"))
        headers.append((b"idempotency-key", b"bad-key"))
        status, body = self.request(
            "/v1/tasks", self.session_a.token, method="POST",
            body=b'{"name":"x","name":"y","steps":[]}',
            extra_headers=headers,
        )
        self.assertEqual((status, body["error"]), (400, "invalid_request"))

    def test_task_creation_rejects_cross_owner_payload_fields(self):
        body = json.dumps({
            "name": "attempted owner override",
            "steps": [{"name": "inspect", "action": "emit", "argument": "x"}],
            "owner_id": self.user_b.user_id,
        }).encode("utf-8")
        headers = [
            (b"content-type", b"application/json"),
            (b"idempotency-key", b"owner-override"),
        ]
        status, response = self.request(
            "/v1/tasks", self.session_a.token, method="POST",
            body=body, extra_headers=headers,
        )
        self.assertEqual((status, response["error"]), (400, "invalid_task_definition"))

    def test_task_approval_requires_privileged_owner_and_exact_version(self):
        task = self.store.create(
            idempotency_key="admin-approval-task",
            workflow_name="Approval-gated admin task",
            definition=[{"name": "inspect", "action": "emit", "argument": "x"}],
            owner_id=self.admin.user_id,
        )
        body = json.dumps({"expected_version": task.version}).encode("utf-8")
        headers = [(b"content-type", b"application/json")]
        status, denied = self.request(
            "/v1/tasks/" + self.task_a.run_id + "/approve",
            self.session_a.token, method="POST", body=body,
            extra_headers=headers,
        )
        self.assertEqual((status, denied["error"]), (403, "task_access_denied"))
        status, cross_owner = self.request(
            "/v1/tasks/" + self.task_a.run_id + "/approve",
            self.admin_session.token, method="POST", body=body,
            extra_headers=headers,
        )
        self.assertEqual((status, cross_owner["error"]), (404, "task_not_found"))
        status, approved = self.request(
            "/v1/tasks/" + task.run_id + "/approve",
            self.admin_session.token, method="POST", body=body,
            extra_headers=headers,
        )
        self.assertEqual(status, 200)
        self.assertEqual(approved["approval"]["approved_by"], self.admin.user_id)
        self.assertTrue(approved["approval"]["approved"])
        self.assertEqual(approved["task"]["state"], "queued")
        persisted = self.store.get(task.run_id)
        self.assertEqual(persisted.approved_by, self.admin.user_id)
        self.assertEqual(
            persisted.approved_session_hash,
            hashlib.sha256(self.admin_session.token.encode()).hexdigest(),
        )
        with self.store._connect() as db:
            row = db.execute(
                "SELECT request_digest, approval_digest FROM workflow_runs WHERE run_id=?",
                (task.run_id,),
            ).fetchone()
        self.assertEqual(row["approval_digest"], row["request_digest"])
        status, stale = self.request(
            "/v1/tasks/" + task.run_id + "/approve",
            self.admin_session.token, method="POST", body=body,
            extra_headers=headers,
        )
        self.assertEqual((status, stale["error"]), (409, "task_version_conflict"))

    def test_task_approval_rejects_boolean_and_extra_fields(self):
        task = self.store.create(
            idempotency_key="admin-approval-invalid",
            workflow_name="Approval task",
            definition=[{"name": "inspect", "action": "emit"}],
            owner_id=self.admin.user_id,
        )
        headers = [(b"content-type", b"application/json")]
        for payload in (
            {"expected_version": True},
            {"expected_version": task.version, "actor_id": self.user_a.user_id},
        ):
            status, response = self.request(
                "/v1/tasks/" + task.run_id + "/approve",
                self.admin_session.token, method="POST",
                body=json.dumps(payload).encode(), extra_headers=headers,
            )
            self.assertEqual((status, response["error"]), (400, "invalid_approval_request"))

    def test_task_route_length_is_bounded(self):
        status, body = self.request(
            "/v1/tasks/" + ("a" * 513), self.session_a.token,
        )
        self.assertEqual((status, body["error"]), (404, "task_not_found"))


if __name__ == "__main__":
    unittest.main()

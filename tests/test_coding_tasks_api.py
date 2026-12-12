import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.coding_tasks import AuthenticatedCodingTaskAPI
from core.coding_tasks import CodingTaskStore


class FakeAuth:
    def resolve_session(self, token):
        return {"alice": SimpleNamespace(user_id="alice"), "bob": SimpleNamespace(user_id="bob")}.get(token)


class CodingTaskAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = CodingTaskStore(str(Path(self.tmp.name) / "tasks.sqlite"))
        self.app = AuthenticatedCodingTaskAPI(None, FakeAuth(), self.store)

    def request(self, method, path, *, token="alice", body=None, headers=(), query=b""):
        messages = [{"type": "http.request", "body": json.dumps(body).encode() if body is not None else b"", "more_body": False}]
        sent = []
        async def receive():
            return messages.pop(0)
        async def send(message):
            sent.append(message)
        scope = {
            "type": "http", "method": method, "path": path, "query_string": query,
            "headers": [(b"authorization", f"Bearer {token}".encode()), *headers],
        }
        asyncio.run(self.app(scope, receive, send))
        start = sent[0]
        payload = json.loads(sent[1].get("body", b"{}") or b"{}")
        return start["status"], payload

    def test_create_list_and_detail_are_owner_scoped(self):
        status, result = self.request(
            "POST", "/v1/my/coding-tasks", body={"goal": "Fix parser", "workspace": "/workspace"},
            headers=[(b"idempotency-key", b"alice-1")],
        )
        self.assertEqual(status, 201)
        task_id = result["task"]["task_id"]
        self.assertNotIn("owner_hash", result["task"])
        self.assertEqual(self.request("GET", "/v1/my/coding-tasks")[1]["tasks"][0]["task_id"], task_id)
        self.assertEqual(self.request("GET", f"/v1/my/coding-tasks/{task_id}", token="bob")[0], 404)
        self.assertEqual(self.request("GET", "/v1/my/coding-tasks", token="bob")[1]["tasks"], [])

    def test_plan_patch_and_submit_are_versioned_and_never_self_approve(self):
        task = self.store.create(
            idempotency_key="owner-task", goal="Fix parser", workspace="/workspace", owner_id="alice"
        )
        status, result = self.request(
            "PUT", f"/v1/my/coding-tasks/{task.task_id}/plan",
            body={"expected_version": 0, "plan": [{"title": "Inspect", "description": "Add regression test"}]},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["task"]["version"], 1)
        self.assertEqual(self.request(
            "PUT", f"/v1/my/coding-tasks/{task.task_id}/plan",
            body={"expected_version": 0, "plan": []},
        )[0], 409)
        patch = "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1 +1 @@\n-a\n+b\n"
        status, result = self.request(
            "PUT", f"/v1/my/coding-tasks/{task.task_id}/patch",
            body={"expected_version": 1, "patch": patch},
        )
        self.assertEqual(status, 200)
        status, result = self.request(
            "POST", f"/v1/my/coding-tasks/{task.task_id}/submit",
            body={"expected_version": 2},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["task"]["state"], "ready_for_review")
        self.assertEqual(result["task"]["artifact_assurance"], {
            "artifact": "patch_proposed",
            "execution": "not_performed",
            "review": "pending_or_recorded_separately",
            "semantic_verification": "not_performed",
            "claim": "A proposed patch is not proof that code was applied, executed, or correct.",
        })
        self.assertEqual(self.request(
            "POST", f"/v1/my/coding-tasks/{task.task_id}/approve",
            body={"expected_version": 3},
        )[0], 404)

    def test_submit_requires_a_patch(self):
        task = self.store.create(
            idempotency_key="no-patch", goal="Incomplete", workspace="/workspace", owner_id="alice"
        )
        status, _ = self.request(
            "POST", f"/v1/my/coding-tasks/{task.task_id}/submit",
            body={"expected_version": 0},
        )
        self.assertEqual(status, 409)
        self.assertEqual(self.store.get(task.task_id).state, "draft")

    def test_cross_owner_mutation_is_hidden_and_atomic_store_guarded(self):
        task = self.store.create(
            idempotency_key="alice-owned", goal="Private", workspace="/workspace", owner_id="alice"
        )
        status, _ = self.request(
            "PUT", f"/v1/my/coding-tasks/{task.task_id}/plan", token="bob",
            body={"expected_version": 0, "plan": [{"title": "Steal", "description": "No"}]},
        )
        self.assertEqual(status, 404)
        self.assertEqual(self.request(
            "DELETE", f"/v1/my/coding-tasks/{task.task_id}", token="bob",
            body={"expected_version": 0},
        )[0], 404)
        self.assertEqual(self.store.get(task.task_id).version, 0)

    def test_cancel_and_delete_require_expected_version(self):
        task = self.store.create(
            idempotency_key="cancel-me", goal="Cancel", workspace="/workspace", owner_id="alice"
        )
        status, result = self.request(
            "POST", f"/v1/my/coding-tasks/{task.task_id}/cancel",
            body={"expected_version": 0},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["task"]["state"], "cancelled")
        self.assertEqual(self.request(
            "DELETE", f"/v1/my/coding-tasks/{task.task_id}", body={"expected_version": 1}
        )[0], 409)
        self.assertEqual(self.store.get_for_owner(task.task_id, owner_id="alice").state, "cancelled")
        draft = self.store.create(
            idempotency_key="delete-draft", goal="Temporary", workspace="/workspace", owner_id="alice"
        )
        self.assertEqual(self.request(
            "DELETE", f"/v1/my/coding-tasks/{draft.task_id}", body={"expected_version": 0}
        )[0], 204)
        with self.assertRaises(KeyError):
            self.store.get_for_owner(draft.task_id, owner_id="alice")

    def test_authentication_validation_and_query_bounds(self):
        self.assertEqual(self.request("GET", "/v1/my/coding-tasks", token="invalid")[0], 401)
        self.assertEqual(self.request("GET", "/v1/my/coding-tasks", query=b"limit=999")[0], 400)
        self.assertEqual(self.request(
            "POST", "/v1/my/coding-tasks", body={"goal": "x", "workspace": "/tmp"}
        )[0], 400)


if __name__ == "__main__":
    unittest.main()

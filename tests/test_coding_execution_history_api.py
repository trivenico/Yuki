import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.coding_execution_history import AuthenticatedCodingExecutionHistoryAPI
from core.coding_task_execution import CodingTaskExecutionStore
from core.coding_tasks import CodingTaskStore


class FakeAuth:
    def __init__(self):
        self.users = {
            "alice-token": SimpleNamespace(user_id="alice"),
            "bob-token": SimpleNamespace(user_id="bob"),
        }

    def resolve_session(self, token):
        return self.users.get(token)


class CodingExecutionHistoryAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addAsyncCleanup(self._cleanup)
        self.store = CodingTaskExecutionStore(str(Path(self.tmp.name) / "attempts.sqlite3"))
        self.alice = self.store.reserve_attempt(execution_key="alice-api-0001", task_id="alice-task",
            patch_sha256="a" * 64, command_sha256="b" * 64,
            owner_hash=CodingTaskStore.owner_digest("alice"))
        self.bob = self.store.reserve_attempt(execution_key="bob-api-0001", task_id="bob-task",
            patch_sha256="c" * 64, command_sha256="d" * 64,
            owner_hash=CodingTaskStore.owner_digest("bob"))
        self.legacy = self.store.reserve_attempt(execution_key="legacy-api-01", task_id="legacy-task",
            patch_sha256="e" * 64, command_sha256="f" * 64)
        self.app = AuthenticatedCodingExecutionHistoryAPI(
            self._fallback, FakeAuth(), self.store
        )

    async def _cleanup(self):
        self.tmp.cleanup()

    async def _fallback(self, scope, receive, send):
        await self._respond(send, 404, {"error": "fallback"})

    async def _respond(self, send, status, payload):
        body = json.dumps(payload).encode()
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": body})

    async def request(self, path, token=None, method="GET", query=b""):
        sent = []
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}
        headers = [] if token is None else [(b"authorization", f"Bearer {token}".encode())]
        async def send(message):
            sent.append(message)
        await self.app({"type": "http", "path": path, "method": method,
                        "query_string": query, "headers": headers}, receive, send)
        status = sent[0]["status"]
        payload = json.loads(sent[1]["body"])
        return status, payload

    async def test_list_is_owner_scoped_and_excludes_legacy_rows(self):
        status, payload = await self.request("/v1/my/coding-executions/attempts", "alice-token")
        self.assertEqual(status, 200)
        self.assertEqual([x["attempt_id"] for x in payload["attempts"]], [self.alice])

    async def test_detail_hides_other_owner_and_legacy_attempts(self):
        status, _ = await self.request(f"/v1/my/coding-executions/attempts/{self.alice}", "bob-token")
        self.assertEqual(status, 404)
        status, _ = await self.request(f"/v1/my/coding-executions/attempts/{self.legacy}", "alice-token")
        self.assertEqual(status, 404)
        status, payload = await self.request(f"/v1/my/coding-executions/attempts/{self.alice}", "alice-token")
        self.assertEqual(status, 200)
        self.assertEqual(payload["attempt"]["task_id"], "alice-task")

    async def test_authentication_and_method_guards(self):
        status, _ = await self.request("/v1/my/coding-executions/attempts")
        self.assertEqual(status, 401)
        status, _ = await self.request("/v1/my/coding-executions/attempts", "alice-token", method="POST")
        self.assertEqual(status, 405)


if __name__ == "__main__":
    unittest.main()


    async def test_execution_receipt_is_not_presented_as_code_correctness(self):
        from types import SimpleNamespace

        evidence = SimpleNamespace(
            run_id="run-1", task_id="task-1", patch_sha256="a" * 64,
            command_sha256="b" * 64, output_sha256="c" * 64,
            output_bytes=12, returncode=0, timed_out=False,
            output_truncated=False, duration_seconds=0.5,
            created_at="2026-12-12T00:00:00+00:00",
        )
        item = SimpleNamespace(
            attempt_id="attempt-0000000001", task_id="task-1",
            patch_sha256="a" * 64, command_sha256="b" * 64,
            state="completed", created_at="now", updated_at="now",
            evidence=evidence,
        )
        result = AuthenticatedCodingExecutionHistoryAPI._attempt(item)
        self.assertEqual(result["execution_assurance"], {
            "execution": "receipt_recorded",
            "evidence_validation": "not_performed_by_this_serializer",
            "semantic_verification": "not_performed",
            "claim": "The receipt records execution metadata and hashes; it does not independently establish output integrity or code correctness.",
        })

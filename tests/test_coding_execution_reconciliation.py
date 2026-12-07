import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from core.coding_task_execution import (
    CodingTaskExecutionError, CodingTaskExecutionEvidence, CodingTaskExecutionStore,
)
from api.coding_execution import AuthenticatedCodingExecutionAPI


class CodingExecutionReconciliationStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = CodingTaskExecutionStore(str(Path(self.tmp.name) / "attempts.sqlite3"))
        self.attempt_id = self.store.reserve_attempt(
            execution_key="execution-key-0001", task_id="task-123",
            patch_sha256="a" * 64, command_sha256="b" * 64,
        )

    def test_inspection_never_exposes_execution_key_hash(self):
        attempt = self.store.get_attempt(self.attempt_id)
        self.assertEqual(attempt.state, "reserved")
        self.assertFalse(hasattr(attempt, "execution_key_hash"))
        self.assertEqual(self.store.list_attempts(state="reserved")[0].attempt_id, self.attempt_id)

    def test_operator_reconciliation_is_append_only_and_does_not_replay(self):
        record = self.store.reconcile_attempt(
            self.attempt_id, operator_id="operator-1", resolution="confirmed_not_executed",
            evidence_reference="provider-ticket-123", notes="Provider confirms no container was started.",
        )
        self.assertEqual(record.resolution, "confirmed_not_executed")
        self.assertEqual(self.store.get_attempt(self.attempt_id).state, "reserved")
        self.assertEqual(len(self.store.list_reconciliations(self.attempt_id)), 1)
        with self.assertRaisesRegex(CodingTaskExecutionError, "already used"):
            self.store.reserve_attempt(
                execution_key="execution-key-0001", task_id="task-123",
                patch_sha256="a" * 64, command_sha256="b" * 64,
            )

    def test_confirmed_completion_requires_evidence_reference_or_correlated_evidence(self):
        with self.assertRaisesRegex(ValueError, "requires correlated evidence"):
            self.store.reconcile_attempt(
                self.attempt_id, operator_id="operator-1", resolution="confirmed_completed",
            )
        record = self.store.reconcile_attempt(
            self.attempt_id, operator_id="operator-1", resolution="confirmed_completed",
            evidence_reference="external-run-456",
        )
        self.assertEqual(record.resolution, "confirmed_completed")

    def test_completed_attempt_cannot_be_reconciled(self):
        evidence = CodingTaskExecutionEvidence(
            self.attempt_id, "task-123", "a" * 64, "b" * 64, "e" * 64,
            10, 0, False, False, 0.1, datetime.now(timezone.utc).isoformat(),
        )
        self.store.record(evidence)
        self.store.finish_attempt(self.attempt_id, state="completed")
        with self.assertRaisesRegex(CodingTaskExecutionError, "only reserved or uncertain"):
            self.store.reconcile_attempt(
                self.attempt_id, operator_id="operator-1", resolution="inconclusive",
            )

    def test_evidence_must_match_reserved_attempt(self):
        bad = CodingTaskExecutionEvidence(
            self.attempt_id, "another-task", "a" * 64, "b" * 64, "e" * 64,
            10, 0, False, False, 0.1, datetime.now(timezone.utc).isoformat(),
        )
        with self.assertRaisesRegex(CodingTaskExecutionError, "does not match"):
            self.store.record(bad)
        with self.assertRaisesRegex(CodingTaskExecutionError, "require persisted"):
            self.store.finish_attempt(self.attempt_id, state="completed")

    def test_reconciliation_inputs_are_bounded(self):
        with self.assertRaises(ValueError):
            self.store.reconcile_attempt(
                self.attempt_id, operator_id="operator-1", resolution="inconclusive",
                notes="x" * 4001,
            )


class _Auth:
    def __init__(self, role):
        self.role = role

    def resolve_session(self, token):
        permissions = frozenset({"coding:attempts:read", "coding:attempts:reconcile"})
        return SimpleNamespace(user_id="operator-1", role=self.role, permissions=permissions)


class CodingExecutionReconciliationAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = CodingTaskExecutionStore(str(Path(self.tmp.name) / "api.sqlite3"))
        self.attempt_id = self.store.reserve_attempt(
            execution_key="api-execution-key-001", task_id="task-api",
            patch_sha256="c" * 64, command_sha256="d" * 64,
        )
        self.sent = []

    async def _request(self, role, method, path, body=None, query=b""):
        app = AuthenticatedCodingExecutionAPI(
            lambda scope, receive, send: None, _Auth(role), self.store,
        )
        payload = json.dumps(body or {}).encode()
        delivered = False

        async def receive():
            nonlocal delivered
            if delivered:
                return {"type": "http.request", "body": b"", "more_body": False}
            delivered = True
            return {"type": "http.request", "body": payload, "more_body": False}

        async def send(message):
            self.sent.append(message)

        await app(
            {"type": "http", "method": method, "path": path, "query_string": query,
             "headers": [(b"authorization", b"Bearer test-token")]},
            receive, send,
        )
        status = self.sent[0]["status"]
        response = json.loads(self.sent[-1].get("body", b"{}"))
        self.sent.clear()
        return status, response

    async def test_user_role_is_denied(self):
        status, _ = await self._request("user", "GET", "/v1/coding-executions/attempts")
        self.assertEqual(status, 403)

    async def test_operator_can_inspect_attempt(self):
        status, response = await self._request(
            "operator", "GET", f"/v1/coding-executions/attempts/{self.attempt_id}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(response["attempt"]["state"], "reserved")

    async def test_operator_can_append_reconciliation(self):
        status, response = await self._request(
            "operator", "POST", f"/v1/coding-executions/attempts/{self.attempt_id}/reconcile",
            {"resolution": "confirmed_not_executed", "evidence_reference": "incident-1"},
        )
        self.assertEqual(status, 201)
        self.assertEqual(response["reconciliation"]["operator_id"], "operator-1")


if __name__ == "__main__":
    unittest.main()

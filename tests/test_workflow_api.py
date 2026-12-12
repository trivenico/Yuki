import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.workflows import AuthenticatedWorkflowAPI
from automation.workflow_store import WorkflowRunStore
from automation.specialist_tool_audit import SpecialistToolAuditStore
import uuid
from core.auth import BuiltInAuthService


class _Downstream:
    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b'{"delegated":true}'})


class AuthenticatedWorkflowAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite3"), password_iterations=100_000)
        self.admin = self.auth.bootstrap_admin("admin-one", "a-secure-admin-password")
        self.one = self.auth.create_account("owner-one", "a-secure-owner-password")
        self.two = self.auth.create_account("owner-two", "another-secure-password")
        self.admin_session = self.auth.authenticate("admin-one", "a-secure-admin-password")
        self.one_session = self.auth.authenticate("owner-one", "a-secure-owner-password")
        self.two_session = self.auth.authenticate("owner-two", "another-secure-password")
        self.store = WorkflowRunStore(str(root / "workflow.sqlite3"))
        self.audit = SpecialistToolAuditStore(str(root / "audit.sqlite3"))
        self.app = AuthenticatedWorkflowAPI(_Downstream(), self.auth, self.store, self.audit)

    def request(self, method, path, payload=None, token=None, query=b""):
        async def run():
            body = json.dumps(payload).encode() if payload is not None else b""
            consumed, sent = False, []
            async def receive():
                nonlocal consumed
                if consumed:
                    return {"type": "http.disconnect"}
                consumed = True
                return {"type": "http.request", "body": body, "more_body": False}
            async def send(message):
                sent.append(message)
            headers = [(b"authorization", f"Bearer {token}".encode())] if token else []
            await self.app({"type": "http", "method": method, "path": path,
                            "headers": headers, "query_string": query}, receive, send)
            return sent[0]["status"], json.loads(sent[1]["body"])
        return asyncio.run(run())

    def create(self, owner="one", key="workflow", approval=False):
        user = self.one if owner == "one" else self.two
        return self.store.create(
            idempotency_key=key, workflow_name="private-workflow",
            definition=[{"name": "step", "action": "emit", "argument": "safe",
                         "requires_approval": approval}],
            owner_hash=self.store.owner_digest(user.user_id),
        )

    def test_auth_and_owner_scoped_list_detail(self):
        run = self.create(key="alice")
        other = self.create(owner="two", key="bob")
        self.assertEqual(self.request("GET", "/v1/workflows")[0], 401)
        status, body = self.request("GET", "/v1/workflows", token=self.one_session.token)
        self.assertEqual([x["run_id"] for x in body["workflows"]], [run.run_id])
        self.assertEqual(self.request("GET", f"/v1/workflows/{other.run_id}", token=self.one_session.token),
                         (404, {"error": "not_found"}))
        self.assertEqual(self.request("GET", f"/v1/workflows/{run.run_id}", token=self.one_session.token)[0], 200)

    def test_cross_user_cancel_and_events_are_hidden(self):
        run = self.create(key="cross")
        self.assertEqual(self.request("POST", f"/v1/workflows/{run.run_id}/cancel",
                         {"expected_version": run.version}, self.two_session.token),
                         (404, {"error": "not_found"}))
        self.assertEqual(self.request("GET", f"/v1/workflows/{run.run_id}/events",
                         token=self.two_session.token), (404, {"error": "not_found"}))
        self.assertEqual(self.store.get(run.run_id).state, "queued")

    def test_owner_can_cancel_and_events_record_actor(self):
        run = self.create(key="cancel")
        status, body = self.request("POST", f"/v1/workflows/{run.run_id}/cancel",
                                    {"expected_version": run.version}, self.one_session.token)
        self.assertEqual((status, body["workflow"]["state"]), (200, "cancelled"))
        status, body = self.request("GET", f"/v1/workflows/{run.run_id}/events",
                                    token=self.one_session.token)
        self.assertEqual(status, 200)
        self.assertEqual(body["events"][-1]["actor_id"], self.one.user_id)

    def test_approval_requires_role_permission_and_session_is_bound(self):
        run = self.create(key="approve", approval=True)
        self.assertEqual(self.request("POST", f"/v1/workflows/{run.run_id}/approve",
                         {"expected_version": run.version}, self.one_session.token),
                         (403, {"error": "forbidden"}))
        status, body = self.request("POST", f"/v1/workflows/{run.run_id}/approve",
                                    {"expected_version": run.version}, self.admin_session.token)
        self.assertEqual((status, body["workflow"]["state"]), (200, "queued"))
        stored = self.store.get(run.run_id)
        self.assertIsNotNone(stored.approved_session_hash)

    def test_stale_versions_and_invalid_payloads(self):
        run = self.create(key="stale")
        self.assertEqual(self.request("POST", f"/v1/workflows/{run.run_id}/cancel",
                         {"expected_version": run.version + 1}, self.one_session.token),
                         (409, {"error": "version_conflict"}))
        self.assertEqual(self.request("POST", f"/v1/workflows/{run.run_id}/retry",
                         {"expected_version": run.version}, self.one_session.token),
                         (409, {"error": "invalid_transition"}))
        self.assertEqual(self.request("POST", f"/v1/workflows/{run.run_id}/cancel",
                         {"expected_version": run.version, "owner_id": self.two.user_id},
                         self.one_session.token)[0], 400)

    def test_specialist_trace_is_owner_scoped_and_metadata_only(self):
        run = self.create(key="trace")
        correlation = str(uuid.uuid4())
        self.store.append_task_event(
            run.run_id, kind="task.progress", actor_id="worker",
            payload={"message": f"Specialist invocation: agent=research; correlation_id={correlation}",
                     "percent": None},
            expected_version=run.version,
        )
        self.audit.append(correlation_id=correlation, event_type="invocation_started",
                          outcome="started", payload={"agent_id":"research","actor_id":"worker"})
        self.audit.append(correlation_id=correlation, event_type="tool_execution",
                          outcome="completed", payload={"agent_id":"research","actor_id":"worker",
                                                        "tool":"workspace.read"})
        status, body = self.request("GET", f"/v1/workflows/{run.run_id}/specialist-traces",
                                    token=self.one_session.token)
        self.assertEqual(status, 200)
        self.assertEqual(len(body["traces"]), 1)
        self.assertEqual(body["traces"][0]["correlation_id"], correlation)
        self.assertEqual(len(body["traces"][0]["audit_events"]), 2)
        self.assertNotIn("definition", body)
        self.assertNotIn("result", body)
        self.assertEqual(self.request("GET", f"/v1/workflows/{run.run_id}/specialist-traces",
                         token=self.two_session.token)[0], 404)

    def test_specialist_trace_requires_matching_trusted_actor(self):
        run = self.create(key="trace-actor-binding")
        correlation = str(uuid.uuid4())
        self.store.append_task_event(
            run.run_id, kind="task.progress", actor_id="worker-one",
            payload={"message": f"Specialist invocation: agent=research; correlation_id={correlation}",
                     "percent": None},
            expected_version=run.version,
        )
        self.audit.append(correlation_id=correlation, event_type="invocation_started",
                          outcome="started", payload={"agent_id":"research","actor_id":"worker-two"})
        status, body = self.request("GET", f"/v1/workflows/{run.run_id}/specialist-traces",
                                    token=self.one_session.token)
        self.assertEqual(status, 200)
        self.assertEqual(body["traces"], [])

    def test_specialist_trace_rejects_untrusted_marker_and_bounds_page(self):
        run = self.create(key="trace-invalid")
        self.store.append_task_event(
            run.run_id, kind="task.progress", actor_id="worker",
            payload={"message": "Specialist invocation: agent=research; correlation_id=not-a-uuid",
                     "percent": None},
            expected_version=run.version,
        )
        status, body = self.request("GET", f"/v1/workflows/{run.run_id}/specialist-traces",
                                    token=self.one_session.token)
        self.assertEqual(status, 200)
        self.assertEqual(body["traces"], [])
        self.assertEqual(self.request("GET", f"/v1/workflows/{run.run_id}/specialist-traces",
                         token=self.one_session.token, query=b"limit=21")[0], 400)

    def test_specialist_trace_unavailable_without_audit_store(self):
        run = self.create(key="trace-unavailable")
        app = AuthenticatedWorkflowAPI(_Downstream(), self.auth, self.store)
        original = self.app
        self.app = app
        self.assertEqual(self.request("GET", f"/v1/workflows/{run.run_id}/specialist-traces",
                         token=self.one_session.token)[0], 503)
        self.app = original

    def test_admin_resource_authorizer_can_read_other_owner(self):
        run = self.create(owner="two", key="admin-read")
        self.assertEqual(self.request("GET", f"/v1/workflows/{run.run_id}",
                         token=self.admin_session.token)[0], 200)


if __name__ == "__main__":
    unittest.main()


def test_workflow_result_serializer_labels_execution_without_claiming_verification():
    from types import SimpleNamespace

    run = SimpleNamespace(
        run_id="run-1", workflow_name="demo", state="succeeded",
        definition=[], result={"output": "generated"}, error_code=None,
        version=2, attempts=1, created_at="now", updated_at="now",
        lease_expires_at=None,
    )
    value = AuthenticatedWorkflowAPI._run(run)
    assert value["result"] == {"output": "generated"}
    assert value["result_assurance"] == {
        "execution": "recorded",
        "evidence_validation": "not_performed",
        "semantic_verification": "not_performed",
        "claim": "Workflow completion records execution; it does not establish factual correctness.",
    }


def test_workflow_without_result_does_not_claim_result_assurance():
    from types import SimpleNamespace

    run = SimpleNamespace(
        run_id="run-2", workflow_name="demo", state="queued",
        definition=[], result=None, error_code=None, version=1,
        attempts=0, created_at="now", updated_at="now",
        lease_expires_at=None,
    )
    assert "result_assurance" not in AuthenticatedWorkflowAPI._run(run)

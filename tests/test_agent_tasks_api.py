import asyncio
import json
import tempfile
import unittest
from pathlib import Path

from api.agent_tasks import AuthenticatedAgentTaskAPI
from core.agent_execution_loop import AgentExecutionLoop
from core.auth import BuiltInAuthService
from core.executive import ExecutivePlanner
from core.guarded_tool_runtime import GuardedToolRuntime
from core.structured_tool_protocol import StructuredToolProtocol
from core.task_execution_runtime import TaskExecutionRuntime
from core.task_tool_audit import SQLiteTaskToolAuditLog
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from yuki_agent_runtime import TaskStore


class _NoApprovals:
    def authorize_tool(self, name):
        return False


class _Downstream:
    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b'{"delegated":true}'})


class AuthenticatedAgentTaskAPITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.auth = BuiltInAuthService(str(root / "auth.sqlite"), password_iterations=100_000)
        self.one = self.auth.create_account("owner-one", "a-secure-owner-password")
        self.two = self.auth.create_account("owner-two", "another-secure-password")
        self.one_session = self.auth.authenticate("owner-one", "a-secure-owner-password")
        self.two_session = self.auth.authenticate("owner-two", "another-secure-password")
        self.store = TaskStore(root / "tasks.sqlite")
        self.ledger = SQLiteToolExecutionLedger(str(root / "ledger.sqlite"))
        self.audit = SQLiteTaskToolAuditLog(str(root / "audit.sqlite"))
        protocol = StructuredToolProtocol(GuardedToolRuntime({}, _NoApprovals()))
        loop = AgentExecutionLoop(
            lambda **kwargs: {"text": "unused", "tool_calls": {"tool_calls": []}},
            protocol,
        )
        self.runtime = TaskExecutionRuntime(
            task_store=self.store, execution_ledger=self.ledger,
            audit_log=self.audit, tool_protocol=protocol, agent_loop=loop,
            tool_definitions=[], worker_id="api-task-worker",
            task_plan_handlers={
                "research": lambda **kwargs: {"status": "completed", "evidence": "checked"},
                "summary": lambda **kwargs: {"status": "completed", "summary": "verified"},
            },
            task_plan_capabilities={
                "research": ("research",), "summary": ("reporting",),
            },
        )
        self.app = AuthenticatedAgentTaskAPI(
            _Downstream(), self.auth, self.runtime, ExecutivePlanner(),
            lambda user, action, digest: user.user_id == self.one.user_id and action == "agent:plan",
        )

    def tearDown(self):
        self.runtime.close()
        self.temp.cleanup()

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
            await self.app(
                {"type": "http", "method": method, "path": path,
                 "headers": headers, "query_string": query},
                receive, send,
            )
            return sent[0]["status"], json.loads(sent[1]["body"])
        return asyncio.run(run())

    def submit(self):
        return self.request(
            "POST", "/v1/agent/tasks",
            {"goal": "Research a topic and summarize the findings",
             "idempotency_key": "research-topic-001"},
            self.one_session.token,
        )

    def test_submit_requires_auth_and_host_authorization(self):
        self.assertEqual(
            self.request("POST", "/v1/agent/tasks",
                         {"goal": "research", "idempotency_key": "x"})[0],
            401,
        )
        status, body = self.request(
            "POST", "/v1/agent/tasks",
            {"goal": "research", "idempotency_key": "denied"},
            self.two_session.token,
        )
        self.assertEqual((status, body), (403, {"error": "forbidden"}))

    def test_submit_owner_approval_execute_and_read_result(self):
        status, body = self.submit()
        self.assertEqual(status, 202)
        task_id = body["task"]["id"]
        self.assertEqual(body["task"]["status"], "queued")
        self.assertFalse(body["task"]["approved"])
        self.assertEqual(body["task"]["proposal_assurance"], {
            "state": "proposal_only",
            "execution": "not_started",
            "evidence_validation": "not_performed",
            "semantic_verification": "not_performed",
            "approval": "required",
            "claim": "This is a planner-generated proposal, not an executed or independently verified result.",
        })
        self.assertEqual(
            [item["task_id"] for item in body["task"]["proposal"]["tasks"]],
            ["research", "summary"],
        )
        status, detail = self.request(
            "GET", f"/v1/agent/tasks/{task_id}", token=self.one_session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            detail["task"]["proposal"]["proposal_digest"],
            body["task"]["proposal"]["proposal_digest"],
        )
        self.assertNotIn("payload", detail["task"])
        self.assertEqual(self.request("GET", "/v1/agent/tasks", token=self.one_session.token)[0], 200)
        self.assertEqual(
            self.request("GET", f"/v1/agent/tasks/{task_id}", token=self.two_session.token),
            (404, {"error": "not_found"}),
        )
        status, body = self.request(
            "POST", f"/v1/agent/tasks/{task_id}/approve", {},
            self.one_session.token,
        )
        self.assertEqual((status, body["task"]["approved"]), (200, True))
        self.assertEqual(body["task"]["proposal_assurance"]["approval"], "granted")
        self.assertEqual(body["task"]["proposal_assurance"]["execution"], "not_started")
        result = self.runtime.run_once()
        self.assertEqual(result["status"], "succeeded")
        status, body = self.request(
            "GET", f"/v1/agent/tasks/{task_id}", token=self.one_session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["task"]["status"], "succeeded")
        self.assertEqual(body["task"]["proposal_assurance"]["execution"], "recorded")
        self.assertEqual(body["task"]["proposal_assurance"]["approval"], "granted")
        self.assertEqual(body["task"]["result_assurance"]["semantic_verification"], "not_performed")
        self.assertEqual(
            set(body["task"]["result"]["task_plan_step_results"]),
            {"research", "summary"},
        )
        for record in body["task"]["result"]["task_plan_step_results"].values():
            self.assertEqual(record["provenance"], {
                "origin": "handler_execution", "trust": "untrusted_data",
            })
            self.assertIn("result_sha256", record)
        self.assertLessEqual(body["task"]["result_bytes"], 16_384)
        self.assertEqual(body["task"]["result_assurance"], {
            "execution": "recorded",
            "task_status": "succeeded",
            "evidence_validation": "not_performed",
            "semantic_verification": "not_performed",
            "claim": "Task output is execution data; it does not establish factual correctness.",
        })
        status, events = self.request(
            "GET", f"/v1/agent/tasks/{task_id}/events",
            token=self.one_session.token,
        )
        self.assertEqual(status, 200)
        self.assertTrue(any(item["event"] == "owner_approved" for item in events["events"]))
        approval_event = next(item for item in events["events"] if item["event"] == "owner_approved")
        self.assertEqual(approval_event["details"], {
            "approval_scope": "authenticated_owner_session",
        })
        self.assertFalse(any(
            "owner_hash" in item["details"] or "session_hash" in item["details"]
            for item in events["events"]
        ))

    def test_owner_api_rejects_tampered_durable_step_result(self):
        status, body = self.submit()
        task_id = body["task"]["id"]
        self.request("POST", f"/v1/agent/tasks/{task_id}/approve", {},
                     self.one_session.token)
        self.runtime.run_once()
        with self.store._session() as db:
            row = db.execute("SELECT result_json FROM agent_tasks WHERE id=?",
                             (task_id,)).fetchone()
            result = json.loads(row["result_json"])
            result["task_plan_step_results"]["research"]["result"]["evidence"] = "tampered"
            db.execute("UPDATE agent_tasks SET result_json=? WHERE id=?",
                       (json.dumps(result, separators=(",", ":"), sort_keys=True), task_id))
        status, response = self.request(
            "GET", f"/v1/agent/tasks/{task_id}", token=self.one_session.token,
        )
        self.assertEqual(status, 500)
        self.assertEqual(response, {"error": "internal_error"})

    def test_owner_api_rejects_tampered_persisted_proposal_binding(self):
        status, body = self.submit()
        self.assertEqual(status, 202)
        task_id = body["task"]["id"]
        with self.store._session() as db:
            row = db.execute(
                "SELECT payload_json FROM agent_tasks WHERE id=?", (task_id,),
            ).fetchone()
            payload = json.loads(row["payload_json"])
            payload["executive_proposal_binding"]["proposal_tasks"][0]["description"] = "tampered proposal"
            db.execute(
                "UPDATE agent_tasks SET payload_json=? WHERE id=?",
                (json.dumps(payload, separators=(",", ":"), sort_keys=True), task_id),
            )
        status, response = self.request(
            "GET", f"/v1/agent/tasks/{task_id}", token=self.one_session.token,
        )
        self.assertEqual(status, 500)
        self.assertEqual(response, {"error": "internal_error"})

    def test_cross_owner_approval_and_cancel_are_not_found(self):
        status, body = self.submit()
        task_id = body["task"]["id"]
        self.assertEqual(
            self.request("POST", f"/v1/agent/tasks/{task_id}/approve", {},
                         self.two_session.token),
            (404, {"error": "not_found"}),
        )
        self.assertEqual(
            self.request("POST", f"/v1/agent/tasks/{task_id}/cancel", {},
                         self.two_session.token),
            (404, {"error": "not_found"}),
        )
        self.assertEqual(self.store.get(task_id)["status"], "queued")

    def test_owner_can_cancel_pending_task_and_other_owner_cannot_read_events(self):
        status, body = self.submit()
        task_id = body["task"]["id"]
        status, body = self.request(
            "POST", f"/v1/agent/tasks/{task_id}/cancel", {},
            self.one_session.token,
        )
        self.assertEqual((status, body["task"]["status"]), (200, "cancelled"))
        self.assertEqual(
            self.request("GET", f"/v1/agent/tasks/{task_id}/events",
                         token=self.two_session.token),
            (404, {"error": "not_found"}),
        )

    def test_failed_task_output_is_not_reported_as_successful_execution(self):
        task = {
            "id": "00000000-0000-4000-8000-000000000001",
            "status": "failed",
            "result": {"partial_output": "untrusted"},
            "payload": {},
        }
        value = AuthenticatedAgentTaskAPI._task(task)
        self.assertEqual(value["result_assurance"], {
            "execution": "failed",
            "task_status": "failed",
            "evidence_validation": "not_performed",
            "semantic_verification": "not_performed",
            "claim": "Task output is execution data; it does not establish factual correctness.",
        })

    def test_rejects_extra_request_fields_and_duplicate_query_values(self):
        self.assertEqual(
            self.request("POST", "/v1/agent/tasks",
                         {"goal": "research", "idempotency_key": "x", "owner_id": "spoof"},
                         self.one_session.token)[0],
            400,
        )
        self.assertEqual(
            self.request("GET", "/v1/agent/tasks", token=self.one_session.token,
                         query=b"limit=5&limit=6")[0],
            400,
        )


    def test_session_scope_isolation_within_same_owner(self):
        status, body = self.submit()
        task_id = body["task"]["id"]
        second_session = self.auth.authenticate("owner-one", "a-secure-owner-password")
        self.assertNotEqual(second_session.token, self.one_session.token)
        self.assertEqual(
            self.request("GET", f"/v1/agent/tasks/{task_id}", token=second_session.token),
            (404, {"error": "not_found"}),
        )
        status, body = self.request("GET", "/v1/agent/tasks", token=second_session.token)
        self.assertEqual((status, body["tasks"]), (200, []))

    def test_event_cursor_reports_continuation(self):
        status, body = self.submit()
        task_id = body["task"]["id"]
        self.store.cancel_for_owner(
            task_id, owner_id=self.one.user_id,
            session_id=self.one_session.token, task_type="agent",
        )
        status, page = self.request(
            "GET", f"/v1/agent/tasks/{task_id}/events",
            token=self.one_session.token, query=b"limit=1",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(page["events"]), 1)
        self.assertTrue(page["has_more"])
        self.assertEqual(page["next_after_sequence"], page["events"][-1]["sequence"])
        status, next_page = self.request(
            "GET", f"/v1/agent/tasks/{task_id}/events",
            token=self.one_session.token,
            query=f"after_sequence={page['next_after_sequence']}&limit=1".encode(),
        )
        self.assertEqual(status, 200)
        self.assertNotEqual(next_page["events"][0]["sequence"], page["events"][0]["sequence"])

    def test_event_cursor_supports_full_sqlite_sequence_range(self):
        status, body = self.submit()
        task_id = body["task"]["id"]
        status, page = self.request(
            "GET", f"/v1/agent/tasks/{task_id}/events",
            token=self.one_session.token,
            query=b"after_sequence=1000000&limit=10",
        )
        self.assertEqual(status, 200)
        self.assertEqual(page["events"], [])
        self.assertFalse(page["has_more"])
        self.assertEqual(page["next_after_sequence"], 1000000)
        self.assertEqual(
            self.request(
                "GET", f"/v1/agent/tasks/{task_id}/events",
                token=self.one_session.token,
                query=b"after_sequence=9223372036854775808&limit=10",
            )[0],
            400,
        )

    def test_running_task_cancel_is_cooperative_and_owner_scoped(self):
        status, body = self.submit()
        task_id = body["task"]["id"]
        self.store.approve_owner_task(
            task_id, owner_id=self.one.user_id,
            session_id=self.one_session.token, task_type="agent",
        )
        claimed = self.store.claim_next("api-manual-worker")
        self.assertEqual(claimed["id"], task_id)
        status, body = self.request(
            "POST", f"/v1/agent/tasks/{task_id}/cancel", {},
            self.one_session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["task"]["status"], "running")
        self.assertTrue(body["task"]["cancel_requested"])


    def test_task_api_filters_other_task_types_in_shared_store(self):
        self.store.submit(
            "unrelated", {"private": "not part of the agent API"},
            approval_required=True, owner_id=self.one.user_id,
            session_id=self.one_session.token,
        )
        status, body = self.request(
            "GET", "/v1/agent/tasks", token=self.one_session.token,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["tasks"], [])


    def test_submission_idempotency_is_scoped_to_owner_and_session(self):
        status, first = self.submit()
        self.assertEqual(status, 202)
        status, repeated = self.submit()
        self.assertEqual(status, 202)
        self.assertEqual(first["task"]["id"], repeated["task"]["id"])
        second_session = self.auth.authenticate("owner-one", "a-secure-owner-password")
        status, other_session = self.request(
            "POST", "/v1/agent/tasks",
            {"goal": "Research a topic and summarize the findings",
             "idempotency_key": "research-topic-001"},
            second_session.token,
        )
        self.assertEqual(status, 202)
        self.assertNotEqual(first["task"]["id"], other_session["task"]["id"])
        self.assertEqual(len(self.store.list_tasks()), 2)

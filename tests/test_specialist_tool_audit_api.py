import asyncio
import json
import tempfile
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace

from api.specialist_tool_audit import AuthenticatedSpecialistToolAuditAPI
from automation.specialist_tool_audit import SpecialistToolAuditStore


class FakeAuth:
    def resolve_session(self, token):
        users = {
            "operator": SimpleNamespace(permissions=frozenset({"agents:read"})),
            "admin": SimpleNamespace(permissions=frozenset({"agents:read", "agents:manage"})),
            "user": SimpleNamespace(permissions=frozenset()),
        }
        return users.get(token)


class SpecialistToolAuditAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = SpecialistToolAuditStore(str(Path(self.tmp.name) / "audit.sqlite"))
        self.app = AuthenticatedSpecialistToolAuditAPI(None, FakeAuth(), self.store)
        self.correlation = str(uuid.uuid4())
        self.store.append(correlation_id=self.correlation, event_type="invocation_started",
                          outcome="started", payload={"agent_id": "research"})
        self.store.append(correlation_id=self.correlation, event_type="tool_execution",
                          outcome="completed", payload={"agent_id": "research", "tool": "workspace.read"})
        self.store.append(correlation_id=str(uuid.uuid4()), event_type="invocation_started",
                          outcome="started", payload={"agent_id": "planner"})

    def request(self, method, path, *, token="operator", query=b"", duplicate_auth=False):
        # Keep path and query separate in the ASGI scope. A URL-like path is
        # accepted for concise tests, but ASGI's path field never includes '?'.
        if "?" in path:
            path, embedded_query = path.split("?", 1)
            if query:
                raise ValueError("query_must_be_supplied_once")
            query = embedded_query.encode("ascii")
        messages = [{"type": "http.request", "body": b"", "more_body": False}]
        sent = []

        async def receive():
            return messages.pop(0)

        async def send(message):
            sent.append(message)

        asyncio.run(self.app({
            "type": "http", "method": method, "path": path, "query_string": query,
            "headers": ([(b"authorization", f"Bearer {token}".encode())] * (2 if duplicate_auth else 1)),
        }, receive, send))
        return sent[0]["status"], json.loads(sent[1].get("body", b"{}") or b"{}")

    def test_agent_filter_and_correlation_trace(self):
        status, result = self.request("GET", "/v1/specialist-tool-audit", query=b"agent_id=research")
        self.assertEqual(status, 200)
        self.assertEqual(len(result["events"]), 2)
        self.assertEqual(result["capacity"]["entries"], 3)
        status, result = self.request(
            "GET", f"/v1/specialist-tool-audit/correlations/{self.correlation}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(result["events"]), 2)
        self.assertEqual(result["events"][0]["correlation_id"], self.correlation)

    def test_integrity_and_capacity_status(self):
        status, result = self.request("GET", "/v1/specialist-tool-audit/integrity")
        self.assertEqual(status, 200)
        self.assertTrue(result["integrity"]["valid"])
        status, result = self.request("GET", "/v1/specialist-tool-audit/status")
        self.assertEqual(status, 200)
        self.assertEqual(result["capacity"]["remaining"], 99_997)

    def test_reliability_metrics_and_trends_are_authenticated_read_only_routes(self):
        status, result = self.request("GET", "/v1/specialist-tool-audit/metrics")
        self.assertEqual(status, 200)
        # Two invocation_started records are present; tool_execution is excluded.
        self.assertEqual(result["metrics"]["event_count"], 2)
        status, result = self.request("GET", "/v1/specialist-tool-audit/trends")
        self.assertEqual(status, 200)
        self.assertEqual(result["trends"]["days"], 7)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit/metrics?window_seconds=59",
        )[0], 400)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit/trends?days=31",
        )[0], 400)

    def test_authentication_permissions_and_read_only_methods(self):
        self.assertEqual(self.request("GET", "/v1/specialist-tool-audit", token="bad")[0], 401)
        self.assertEqual(self.request("GET", "/v1/specialist-tool-audit", token="user")[0], 403)
        self.assertEqual(self.request("POST", "/v1/specialist-tool-audit")[0], 405)

    def test_invalid_filters_and_unknown_routes(self):
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit", query=b"agent_id=bad%2Fid",
        )[0], 400)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit", query=b"limit=201",
        )[0], 400)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit", query=b"limit=1&limit=2",
        )[0], 400)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit", duplicate_auth=True,
        )[0], 401)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit/unknown",
        )[0], 404)


if __name__ == "__main__":
    unittest.main()

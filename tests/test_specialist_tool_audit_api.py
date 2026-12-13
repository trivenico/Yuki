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
        self.store.append(
            correlation_id=self.correlation, event_type="invocation_started",
            outcome="started", payload={"agent_id": "research"},
        )
        self.store.append(
            correlation_id=self.correlation, event_type="tool_execution",
            outcome="completed",
            payload={"agent_id": "research", "tool": "workspace.read"},
        )
        self.store.append(
            correlation_id=str(uuid.uuid4()), event_type="invocation_started",
            outcome="started", payload={"agent_id": "planner"},
        )

    def request(self, method, path, *, token="operator", query=b"", headers=None):
        sent = []
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}
        async def send(message):
            sent.append(message)
        scope = {
            "type": "http", "method": method, "path": path,
            "query_string": query,
            "headers": headers if headers is not None else [
                (b"authorization", f"Bearer {token}".encode()),
            ],
        }
        asyncio.run(self.app(scope, receive, send))
        start = next(item for item in sent if item["type"] == "http.response.start")
        body = next(item for item in sent if item["type"] == "http.response.body")
        return start["status"], json.loads(body.get("body", b"{}") or b"{}"), dict(start["headers"])

    def test_agent_filter_and_correlation_trace(self):
        status, result, headers = self.request(
            "GET", "/v1/specialist-tool-audit", query=b"agent_id=research",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(result["events"]), 2)
        self.assertEqual(result["capacity"]["entries"], 3)
        self.assertEqual(headers[b"cache-control"], b"no-store")
        status, result, _ = self.request(
            "GET", f"/v1/specialist-tool-audit/correlations/{self.correlation}",
        )
        self.assertEqual(status, 200)
        self.assertEqual(len(result["events"]), 2)

    def test_integrity_and_capacity_status(self):
        status, result, _ = self.request("GET", "/v1/specialist-tool-audit/integrity")
        self.assertEqual(status, 200)
        self.assertTrue(result["integrity"]["valid"])
        status, result, _ = self.request("GET", "/v1/specialist-tool-audit/status")
        self.assertEqual(status, 200)
        self.assertEqual(result["capacity"]["remaining"], 99_997)

    def test_authentication_permissions_and_read_only_methods(self):
        self.assertEqual(self.request("GET", "/v1/specialist-tool-audit", token="bad")[0], 401)
        self.assertEqual(self.request("GET", "/v1/specialist-tool-audit", token="user")[0], 403)
        self.assertEqual(self.request("POST", "/v1/specialist-tool-audit")[0], 405)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit",
            headers=[
                (b"authorization", b"Bearer operator"),
                (b"authorization", b"Bearer admin"),
            ],
        )[0], 401)

    def test_invalid_filters_duplicates_and_unknown_routes(self):
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit", query=b"agent_id=bad%2Fid",
        )[0], 400)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit", query=b"limit=201",
        )[0], 400)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit", query=b"limit=10&limit=20",
        )[0], 400)
        self.assertEqual(self.request(
            "GET", f"/v1/specialist-tool-audit/correlations/{self.correlation}",
            query=b"limit=10&limit=200",
        )[0], 400)
        self.assertEqual(self.request(
            "GET", "/v1/specialist-tool-audit/unknown",
        )[0], 404)


if __name__ == "__main__":
    unittest.main()

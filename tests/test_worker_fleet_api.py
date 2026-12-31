import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.worker_fleet import AuthenticatedWorkerFleetAPI
from automation.specialist_worker_deployment import SpecialistWorkerDeployment, SpecialistWorkerFleet
from automation.worker_fleet_audit import WorkerFleetAuditStore


class FakeAuth:
    def resolve_session(self, token):
        users = {
            "operator": SimpleNamespace(permissions=frozenset({"workers:read"})),
            "admin": SimpleNamespace(permissions=frozenset({"workers:read", "workers:manage"})),
            "user": SimpleNamespace(permissions=frozenset()),
        }
        return users.get(token)


class WorkerFleetAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.states = {"worker-a": "running", "worker-b": "running"}

        class Manager:
            def __init__(manager_self, worker_id):
                manager_self.worker_id = worker_id

            def snapshot(manager_self, *, worker_id):
                return {"worker_id": worker_id, "status": self.states[worker_id]}

            def request_stop(manager_self, *, worker_id):
                self.states[worker_id] = "stopped"
                return {"worker_id": worker_id, "status": "stopped", "graceful": True}

        deployments = tuple(
            SpecialistWorkerDeployment(
                worker=SimpleNamespace(worker_id=worker_id),
                supervisor=SimpleNamespace(),
                process_manager=Manager(worker_id),
            )
            for worker_id in ("worker-a", "worker-b")
        )
        self.fleet = SpecialistWorkerFleet(deployments)
        self.audit = WorkerFleetAuditStore(str(Path(self.tmp.name) / "audit.sqlite"))
        self.app = AuthenticatedWorkerFleetAPI(None, FakeAuth(), self.fleet, self.audit)

    def request(self, method, path, *, token="admin", body=None, query=b"", headers=None):
        messages = [{
            "type": "http.request",
            "body": json.dumps(body).encode() if body is not None else b"",
            "more_body": False,
        }]
        sent = []

        async def receive():
            return messages.pop(0)

        async def send(message):
            sent.append(message)

        scope = {
            "type": "http", "method": method, "path": path,
            "query_string": query,
            "headers": headers if headers is not None else [
                (b"authorization", f"Bearer {token}".encode()),
                *([(b"content-type", b"application/json")] if method.upper() == "POST" else []),
            ],
        }
        asyncio.run(self.app(scope, receive, send))
        return sent[0]["status"], json.loads(sent[1].get("body", b"{}") or b"{}")

    def test_non_fleet_http_and_lifespan_scopes_delegate_unchanged(self):
        delegated = []

        async def downstream(scope, receive, send):
            delegated.append(scope["type"])
            if scope["type"] == "lifespan":
                message = await receive()
                self.assertEqual(message["type"], "lifespan.startup")
                await send({"type": "lifespan.startup.complete"})
            else:
                await send({
                    "type": "http.response.start",
                    "status": 204,
                    "headers": [],
                })
                await send({"type": "http.response.body", "body": b""})

        wrapped = AuthenticatedWorkerFleetAPI(
            downstream, FakeAuth(), self.fleet, self.audit,
        )
        for scope, message, expected_status in (
            (
                {"type": "lifespan"},
                {"type": "lifespan.startup"},
                None,
            ),
            (
                {
                    "type": "http", "method": "GET", "path": "/health",
                    "query_string": b"", "headers": [],
                },
                {"type": "http.request", "body": b"", "more_body": False},
                204,
            ),
        ):
            sent = []
            async def receive():
                return message
            async def send(item):
                sent.append(item)
            asyncio.run(wrapped(scope, receive, send))
            if expected_status is None:
                self.assertEqual(sent, [{"type": "lifespan.startup.complete"}])
            else:
                self.assertEqual(sent[0]["status"], expected_status)
        self.assertEqual(delegated, ["lifespan", "http"])

    def test_health_and_audit_are_permission_gated_read_only(self):
        status, result = self.request("GET", "/v1/worker-fleet", token="operator")
        self.assertEqual(status, 200)
        self.assertEqual(result["fleet"]["running_count"], 2)
        self.assertEqual(self.request("GET", "/v1/worker-fleet", token="user")[0], 403)
        self.assertEqual(self.request("GET", "/v1/worker-fleet/audit", token="operator")[0], 200)
        self.assertEqual(self.request("POST", "/v1/worker-fleet", token="admin")[0], 405)

    def test_audit_history_and_integrity_endpoint(self):
        # An absent query string is valid for the default pagination values.
        self.assertEqual(self.request(
            "GET", "/v1/worker-fleet/audit", token="operator",
        )[0], 200)
        self.audit.append(operation="start", outcome="started", payload={"worker": "worker-a"})
        status, result = self.request("GET", "/v1/worker-fleet/audit", token="operator")
        self.assertEqual(status, 200)
        self.assertEqual(result["events"][0]["payload"]["worker"], "worker-a")
        status, result = self.request("GET", "/v1/worker-fleet/audit/verify", token="operator")
        self.assertEqual(status, 200)
        self.assertTrue(result["integrity"]["valid"])
        self.assertEqual(self.request(
            "GET", "/v1/worker-fleet/audit", query=b"after_sequence=-1",
        )[0], 400)
        self.assertEqual(self.request(
            "GET", "/v1/worker-fleet/audit", query=b"limit=10&limit=20",
        )[0], 400)

    def test_cooperative_stop_requires_manage_permission_and_confirmation(self):
        self.assertEqual(self.request(
            "POST", "/v1/worker-fleet/stop", token="operator", body={"confirm": True},
        )[0], 403)
        self.assertEqual(self.request(
            "POST", "/v1/worker-fleet/stop", token="admin", body={"confirm": False},
        )[0], 400)
        status, result = self.request(
            "POST", "/v1/worker-fleet/stop", token="admin", body={"confirm": True},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["report"]["outcome"], "stopped")
        self.assertTrue(result["report"]["audit_recorded"])
        self.assertEqual(self.states, {"worker-a": "stopped", "worker-b": "stopped"})
        self.assertEqual(self.audit.verify_integrity()["verified_entries"], 1)

    def test_stop_requires_one_explicit_json_content_type(self):
        invalid_headers = (
            [(b"authorization", b"Bearer admin")],
            [
                (b"authorization", b"Bearer admin"),
                (b"content-type", b"text/plain"),
            ],
            [
                (b"authorization", b"Bearer admin"),
                (b"content-type", b"application/json"),
                (b"content-type", b"application/json"),
            ],
            [
                (b"authorization", b"Bearer admin"),
                (b"content-type", b"application/json; charset=utf-16"),
            ],
        )
        for headers in invalid_headers:
            with self.subTest(headers=headers):
                status, _ = self.request(
                    "POST", "/v1/worker-fleet/stop",
                    token="admin", body={"confirm": True}, headers=headers,
                )
                self.assertEqual(status, 415)
                self.assertEqual(
                    self.states, {"worker-a": "running", "worker-b": "running"},
                )

        status, _ = self.request(
            "POST", "/v1/worker-fleet/stop", token="admin",
            body={"confirm": True},
            headers=[
                (b"authorization", b"Bearer admin"),
                (b"content-type", b"application/json; charset=utf-8"),
            ],
        )
        self.assertEqual(status, 200)

    def test_unauthenticated_duplicate_headers_and_unknown_routes(self):
        self.assertEqual(self.request("GET", "/v1/worker-fleet", token="bad")[0], 401)
        self.assertEqual(self.request("GET", "/v1/worker-fleet/nope")[0], 404)
        self.assertEqual(self.request(
            "GET", "/v1/worker-fleet",
            headers=[
                (b"authorization", b"Bearer operator"),
                (b"authorization", b"Bearer admin"),
            ],
        )[0], 401)

    def test_malformed_and_disconnected_stop_bodies_fail_without_stopping(self):
        for message in (
            {"type": "http.request", "body": b'{"confirm":true,"confirm":false}', "more_body": False},
            {"type": "http.request", "body": b'{"confirm":NaN}', "more_body": False},
            {"type": "http.disconnect"},
        ):
            sent = []
            async def receive():
                return message
            async def send(item):
                sent.append(item)
            scope = {
                "type": "http", "method": "POST", "path": "/v1/worker-fleet/stop",
                "query_string": b"",
                "headers": [
                    (b"authorization", b"Bearer admin"),
                    (b"content-type", b"application/json"),
                ],
            }
            asyncio.run(self.app(scope, receive, send))
            self.assertEqual(sent[0]["status"], 400)
            self.assertEqual(self.states, {"worker-a": "running", "worker-b": "running"})


if __name__ == "__main__":
    unittest.main()

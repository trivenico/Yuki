import asyncio
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from api.recovery import AuthenticatedRecoveryAPI
from core.auth import BuiltInAuthService
from automation.gate_first_recovery_scheduler import GateFirstAuthenticatedRecoveryScheduler


class _Downstream:
    async def __call__(self, scope, receive, send):
        await AuthenticatedRecoveryAPI._respond(send, 404, {"error": "not_found"})


class AuthenticatedRecoveryAPITests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.auth = BuiltInAuthService(
            str(Path(self.tempdir.name) / "auth.sqlite"),
            password_iterations=100_000,
        )
        self.auth.bootstrap_admin("admin", "a-secure-test-password")
        self.admin = self.auth.authenticate("admin", "a-secure-test-password")
        self.auth.create_account("regular", "a-secure-user-password")
        self.regular = self.auth.authenticate("regular", "a-secure-user-password")

    def tearDown(self):
        self.tempdir.cleanup()

    def request(self, api, token=None, body=None):
        async def run():
            sent = []
            received = False
            async def receive():
                nonlocal received
                if received:
                    return {"type": "http.disconnect"}
                received = True
                request_body = body if body is not None else json.dumps({"workspace_id": "ws-" + "a" * 24}).encode()
                return {"type": "http.request", "body": request_body, "more_body": False}
            async def send(message):
                sent.append(message)
            headers = []
            if token:
                headers.append((b"authorization", f"Bearer {token}".encode()))
            await api(
                {"type": "http", "method": "POST", "path": "/v1/recovery/cycles",
                 "headers": headers, "query_string": b""},
                receive, send,
            )
            return sent[0]["status"], json.loads(sent[1]["body"])
        return asyncio.run(run())

    def test_requires_authenticated_session(self):
        api = AuthenticatedRecoveryAPI(_Downstream(), self.auth)
        status, body = self.request(api)
        self.assertEqual(status, 401)
        self.assertEqual(body, {"error": "authentication_required"})

    def test_rejects_non_operator_role(self):
        api = AuthenticatedRecoveryAPI(_Downstream(), self.auth)
        status, body = self.request(api, self.regular.token)
        self.assertEqual(status, 403)
        self.assertEqual(body, {"error": "operator_required"})

    def test_scheduler_without_explicit_action_authorizer_is_unavailable(self):
        scheduler = object.__new__(GateFirstAuthenticatedRecoveryScheduler)
        api = AuthenticatedRecoveryAPI(_Downstream(), self.auth, scheduler)
        status, body = self.request(api, self.admin.token)
        self.assertEqual(status, 503)
        self.assertEqual(body, {"error": "recovery_unavailable"})

    def test_explicit_action_authorization_denies_operator(self):
        scheduler = object.__new__(GateFirstAuthenticatedRecoveryScheduler)
        api = AuthenticatedRecoveryAPI(
            _Downstream(), self.auth, scheduler,
            authorize_recovery=lambda user, workspace_id: False,
        )
        status, body = self.request(api, self.admin.token)
        self.assertEqual(status, 403)
        self.assertEqual(body, {"error": "recovery_not_authorized"})

    def test_authorization_adapter_exception_fails_closed(self):
        scheduler = object.__new__(GateFirstAuthenticatedRecoveryScheduler)
        def broken_authorizer(user, workspace_id):
            raise RuntimeError("sensitive adapter failure")
        api = AuthenticatedRecoveryAPI(
            _Downstream(), self.auth, scheduler,
            authorize_recovery=broken_authorizer,
        )
        status, body = self.request(api, self.admin.token)
        self.assertEqual(status, 403)
        self.assertEqual(body, {"error": "recovery_not_authorized"})
        self.assertNotIn("sensitive", json.dumps(body))

    def test_unconfigured_scheduler_is_unavailable(self):
        api = AuthenticatedRecoveryAPI(_Downstream(), self.auth)
        status, body = self.request(api, self.admin.token)
        self.assertEqual(status, 503)
        self.assertEqual(body, {"error": "recovery_unavailable"})

    def test_rejects_request_supplied_owner_and_other_fields(self):
        api = AuthenticatedRecoveryAPI(_Downstream(), self.auth)
        status, body = self.request(
            api, self.admin.token, json.dumps({"owner_id": "victim"}).encode()
        )
        self.assertEqual(status, 400)
        self.assertEqual(body, {"error": "workspace_selection_required"})

    def test_invokes_scheduler_with_authenticated_principal_and_fixed_limits(self):
        scheduler = object.__new__(GateFirstAuthenticatedRecoveryScheduler)
        captured = {}
        def run_cycle(**kwargs):
            captured.update(kwargs)
            return SimpleNamespace(
                cycle_id="cycle-123", status="completed",
                attempted_count=2, recovered_count=1, failed_count=1, idle=False,
            )
        scheduler.run_cycle = run_cycle
        stop_event = threading.Event()
        api = AuthenticatedRecoveryAPI(
            _Downstream(), self.auth, scheduler, max_tasks=7, scan_limit=31,
            should_stop=stop_event.is_set, authorize_recovery=lambda user, workspace_id: user.role == "admin",
        )
        status, body = self.request(api, self.admin.token)
        self.assertEqual(status, 200)
        self.assertEqual(body, {
            "cycle_id": "cycle-123", "status": "completed",
            "attempted": 2, "recovered": 1, "failed": 1, "idle": False,
        })
        self.assertEqual(captured["max_tasks"], 7)
        self.assertEqual(captured["scan_limit"], 31)
        self.assertEqual(captured["principal"].user.user_id, self.admin.user.user_id)
        self.assertEqual(captured["principal"].session_token, self.admin.token)
        self.assertEqual(captured["principal"].workspace_id, "ws-" + "a" * 24)
        self.assertNotIn("owner_id", captured)
        self.assertFalse(captured["should_stop"]())
        stop_event.set()
        self.assertTrue(captured["should_stop"]())

    def test_revoked_session_is_rejected(self):
        self.auth.revoke_session(self.admin.token)
        api = AuthenticatedRecoveryAPI(_Downstream(), self.auth)
        status, body = self.request(api, self.admin.token)
        self.assertEqual(status, 401)
        self.assertEqual(body, {"error": "authentication_required"})

    def test_rejects_invalid_server_limits(self):
        with self.assertRaisesRegex(ValueError, "max_tasks"):
            AuthenticatedRecoveryAPI(_Downstream(), self.auth, max_tasks=101)
        with self.assertRaisesRegex(ValueError, "scan_limit"):
            AuthenticatedRecoveryAPI(_Downstream(), self.auth, scan_limit=5001)


if __name__ == "__main__":
    unittest.main()

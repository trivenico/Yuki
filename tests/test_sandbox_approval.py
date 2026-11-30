import unittest
from unittest.mock import Mock

from automation.workflow_approval import AuthenticatedPrincipal
from core.coding_task_runner import SandboxExecutionRequest
from core.sandbox_approval import AuthenticatedSandboxApproval


class AuthenticatedSandboxApprovalTests(unittest.TestCase):
    def setUp(self):
        self.principal = AuthenticatedPrincipal(
            actor_id="operator-1",
            session_id="session-secret",
            permissions=frozenset({"sandbox:execute"}),
        )
        self.request = SandboxExecutionRequest(
            image="registry.example/yuki@sha256:" + "a" * 64,
            workspace="/srv/yuki/workspace",
            command=("python", "-m", "pytest"),
            timeout_seconds=30,
            memory_mb=512,
            cpu_millis=1000,
            max_output_bytes=4096,
            capabilities=frozenset({"read_workspace"}),
        )

    def make_adapter(self, *, resolver=None, authorize=None, confirm=None, context="server-context"):
        return AuthenticatedSandboxApproval(
            request_context=context,
            principal_resolver=resolver or Mock(return_value=self.principal),
            authorize=authorize or Mock(return_value=True),
            confirm=confirm or Mock(return_value=True),
        )

    def test_requires_authenticated_permission_authorization_and_confirmation(self):
        resolver, authorize, confirm = Mock(return_value=self.principal), Mock(return_value=True), Mock(return_value=True)
        adapter = self.make_adapter(resolver=resolver, authorize=authorize, confirm=confirm)
        self.assertIs(adapter(self.request), True)
        resolver.assert_called_once_with("server-context")
        authorize.assert_called_once_with(self.principal, self.request)
        confirm.assert_called_once_with(self.principal, self.request)

    def test_missing_permission_is_denied_before_authorize_or_confirmation(self):
        principal = AuthenticatedPrincipal("operator-1", "session-secret", frozenset({"workflow:approve"}))
        authorize, confirm = Mock(return_value=True), Mock(return_value=True)
        adapter = self.make_adapter(resolver=Mock(return_value=principal), authorize=authorize, confirm=confirm)
        with self.assertRaises(PermissionError):
            adapter(self.request)
        authorize.assert_not_called()
        confirm.assert_not_called()

    def test_untrusted_principal_is_denied(self):
        adapter = self.make_adapter(resolver=Mock(return_value={"actor_id": "forged"}))
        with self.assertRaises(PermissionError):
            adapter(self.request)

    def test_authorization_false_or_exception_fails_closed(self):
        confirm = Mock(return_value=True)
        for authorize in (Mock(return_value=False), Mock(side_effect=RuntimeError("internal"))):
            with self.subTest(authorize=authorize), self.assertRaises(PermissionError):
                self.make_adapter(authorize=authorize, confirm=confirm)(self.request)
        confirm.assert_not_called()

    def test_confirmation_false_or_exception_fails_closed(self):
        for confirm in (Mock(return_value=False), Mock(side_effect=RuntimeError("internal"))):
            with self.subTest(confirm=confirm), self.assertRaises(PermissionError):
                self.make_adapter(confirm=confirm)(self.request)

    def test_capability_change_is_part_of_the_confirmed_request(self):
        captured = []
        adapter = self.make_adapter(confirm=lambda principal, request: captured.append(request) or True)
        write_request = SandboxExecutionRequest(
            image=self.request.image, workspace=self.request.workspace,
            command=self.request.command, timeout_seconds=self.request.timeout_seconds,
            memory_mb=self.request.memory_mb, cpu_millis=self.request.cpu_millis,
            max_output_bytes=self.request.max_output_bytes,
            capabilities=frozenset({"write_workspace"}),
        )
        self.assertIs(adapter(write_request), True)
        self.assertEqual(captured, [write_request])
        self.assertNotEqual(captured[0].capabilities, self.request.capabilities)

    def test_invalid_callbacks_are_rejected_at_construction(self):
        with self.assertRaises(ValueError):
            AuthenticatedSandboxApproval(
                request_context="ctx", principal_resolver=None,
                authorize=lambda p, r: True, confirm=lambda p, r: True,
            )


if __name__ == "__main__":
    unittest.main()

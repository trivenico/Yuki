"""Integration tests for the host-composed MCP application runtime."""
import tempfile
import unittest
from pathlib import Path

from core.approval_audit import SQLiteApprovalAuditLog
from core.mcp_runtime import MCPProviderConnectionConfig, MCPRuntimeService
from core.mcp_tool_policy import MCPToolPolicy, MCPToolRisk
from core.mcp_tool_policy_store import SQLiteMCPToolPolicyStore
from core.oauth_mcp_connection import OAuthMCPConnectionManager
from core.tool_execution_ledger import SQLiteToolExecutionLedger


class Vault:
    def get(self, **_kwargs):
        return None


class Refresh:
    def refresh_if_needed(self, **_kwargs):
        return {}


class CapturingClient:
    def __init__(self, *args, **kwargs):
        self.args, self.kwargs = args, kwargs


class MCPRuntimeServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.policy_store = SQLiteMCPToolPolicyStore(
            str(Path(self.tmp.name) / "policies.sqlite3")
        )
        self.audit_log = SQLiteApprovalAuditLog(
            str(Path(self.tmp.name) / "audit.sqlite3")
        )
        self.manager = OAuthMCPConnectionManager(
            provider_id="provider", credential_vault=Vault(),
            refresh_service=Refresh(), client_factory=CapturingClient,
        )
        self.default_ledger = SQLiteToolExecutionLedger(
            str(Path(self.tmp.name) / "default-ledger.sqlite3")
        )
        self.service = MCPRuntimeService(
            connection_managers={"provider": self.manager},
            provider_configs={"provider": MCPProviderConnectionConfig(
                endpoint="https://mcp.example/mcp",
                allowed_hosts=("mcp.example",),
                required_scopes=("profile:read",),
            )},
            policy_store=self.policy_store, audit_log=self.audit_log,
            execution_ledger=self.default_ledger,
        )

    def _policy(self, *, enabled=True):
        return MCPToolPolicy(
            owner_id="owner", provider_id="provider", account_id="account",
            tool_name="read_profile", risk=MCPToolRisk.READ_ONLY,
            required_scopes=("profile:read",), version=1, enabled=enabled,
        )

    def test_durable_receipt_store_binds_sink_and_replay_guard(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        from core.mcp_provider_receipt_store import SQLiteMCPProviderReceiptStore
        private_key = Ed25519PrivateKey.generate()
        public_key = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw,
        )
        import base64
        import os
        from unittest.mock import patch
        service = MCPRuntimeService(
            connection_managers={"provider": self.manager},
            provider_configs={"provider": MCPProviderConnectionConfig(
                endpoint="https://mcp.example/mcp", allowed_hosts=("mcp.example",),
                required_scopes=("profile:read",),
            )},
            policy_store=self.policy_store, audit_log=self.audit_log,
            execution_ledger=self.default_ledger,
        )
        store = SQLiteMCPProviderReceiptStore(str(Path(self.tmp.name) / "receipts.sqlite3"))
        with patch.dict(os.environ, {
            "YUKI_TEST_PROVIDER_RECEIPT_PUBLIC_KEY": base64.b64encode(public_key).decode("ascii"),
        }):
            service.bind_provider_receipt_store(
                store,
                key_references={("provider", "account"): "YUKI_TEST_PROVIDER_RECEIPT_PUBLIC_KEY"},
            )
        verifier = service._provider_receipt_verifier
        self.assertIs(verifier._replay_guard.__self__, store)
        self.assertIsNotNone(service._provider_receipt_sink)
        service._provider_receipt_sink(
            "provider", "account", "owner", "signed-envelope", "a" * 64, "call_1",
        )
        self.assertEqual(store.get_for_execution(
            owner_id="owner", execution_id="a" * 64, call_id="call_1",
        ), "signed-envelope")
    def test_provider_receipt_verifier_is_bound_to_recovery_scanner(self):
        verifier = lambda candidate, decision, receipt: {
            "provider_id": "provider", "account_id": "account",
            "receipt_id": "receipt-1", "outcome": decision,
            "verified_at": "2026-12-12T10:00:00+00:00",
        }
        service = MCPRuntimeService(
            connection_managers={"provider": self.manager},
            provider_configs={"provider": MCPProviderConnectionConfig(
                endpoint="https://mcp.example/mcp", allowed_hosts=("mcp.example",),
                required_scopes=("profile:read",),
            )},
            policy_store=self.policy_store, audit_log=self.audit_log,
            execution_ledger=self.default_ledger,
            provider_receipt_verifier=verifier,
        )
        self.assertIs(service.recovery_scanner._provider_receipt_verifier, verifier)

    def test_provider_receipt_sink_is_bound_to_authenticated_execution_context(self):
        captured = []
        service = MCPRuntimeService(
            connection_managers={"provider": self.manager},
            provider_configs={"provider": MCPProviderConnectionConfig(
                endpoint="https://mcp.example/mcp", allowed_hosts=("mcp.example",),
                required_scopes=("profile:read",),
            )},
            policy_store=self.policy_store, audit_log=self.audit_log,
            execution_ledger=self.default_ledger,
            provider_receipt_sink=lambda *args: captured.append(args),
        )
        self.policy_store.set_policy(
            owner_id="owner", provider_id="provider", account_id="account",
            policy=self._policy(), expected_revision=1,
        )
        client = service.create_client(
            owner_id="owner", provider_id="provider", account_id="account",
            granted_scopes=("profile:read",), owner_approval=lambda _request: True,
        )
        sink = client.kwargs["provider_receipt_sink"]
        sink("signed-receipt", "a" * 64, "call_1")
        self.assertEqual(captured, [("provider", "account", "owner", "signed-receipt", "a" * 64, "call_1")])
    def test_rejects_mcp_stores_that_alias_one_sqlite_file(self):
        shared_path = str(Path(self.tmp.name) / "shared.sqlite3")
        policy_store = SQLiteMCPToolPolicyStore(shared_path)
        audit_log = SQLiteApprovalAuditLog(shared_path)
        with self.assertRaisesRegex(
            ValueError, "mcp_durable_stores_require_distinct_database_paths"
        ):
            MCPRuntimeService(
                connection_managers={"provider": self.manager},
                provider_configs={"provider": MCPProviderConnectionConfig(
                    endpoint="https://mcp.example/mcp",
                    allowed_hosts=("mcp.example",),
                    required_scopes=("profile:read",),
                )},
                policy_store=policy_store, audit_log=audit_log,
            )

    def test_builds_client_from_owner_scoped_durable_policy(self):
        self.policy_store.set_policy(
            owner_id="owner", provider_id="provider", account_id="account",
            policy=self._policy(), expected_revision=1,
        )
        client = self.service.create_client(
            owner_id="owner", provider_id="provider", account_id="account",
            granted_scopes=("profile:read",),
            owner_approval=lambda _request: True,
        )
        self.assertEqual(client.kwargs["allowed_tools"], ("read_profile",))
        self.assertTrue(client.kwargs["approver"]("read_profile", {"id": "1"}))
        self.assertFalse(client.kwargs["approver"]("unlisted", {}))
        self.assertTrue(self.audit_log.verify_chain())

    def test_durable_execution_ledger_is_forwarded_to_policy_client(self):
        ledger = SQLiteToolExecutionLedger(str(Path(self.tmp.name) / "ledger.sqlite3"))
        service = MCPRuntimeService(
            connection_managers={"provider": self.manager},
            provider_configs={"provider": MCPProviderConnectionConfig(
                endpoint="https://mcp.example/mcp", allowed_hosts=("mcp.example",),
                required_scopes=("profile:read",),
            )},
            policy_store=self.policy_store, audit_log=self.audit_log,
            execution_ledger=ledger,
        )
        self.policy_store.set_policy(
            owner_id="owner", provider_id="provider", account_id="account",
            policy=self._policy(), expected_revision=1,
        )
        client = service.create_client(
            owner_id="owner", provider_id="provider", account_id="account",
            granted_scopes=("profile:read",), owner_approval=lambda _request: True,
        )
        self.assertIs(client.kwargs["execution_ledger"], ledger)

    def test_application_ledger_binding_is_single_authority(self):
        service = MCPRuntimeService(
            connection_managers={"provider": self.manager},
            provider_configs={"provider": MCPProviderConnectionConfig(
                endpoint="https://mcp.example/mcp", allowed_hosts=("mcp.example",),
                required_scopes=("profile:read",),
            )},
            policy_store=self.policy_store, audit_log=self.audit_log,
        )
        ledger = SQLiteToolExecutionLedger(str(Path(self.tmp.name) / "bound-ledger.sqlite3"))
        service.bind_execution_ledger(ledger)
        service.bind_execution_ledger(ledger)
        with self.assertRaisesRegex(ValueError, "already_bound"):
            service.bind_execution_ledger(
                SQLiteToolExecutionLedger(str(Path(self.tmp.name) / "other-ledger.sqlite3"))
            )

    def test_policy_change_fences_existing_client(self):
        self.policy_store.set_policy(
            owner_id="owner", provider_id="provider", account_id="account",
            policy=self._policy(), expected_revision=1,
        )
        client = self.service.create_client(
            owner_id="owner", provider_id="provider", account_id="account",
            granted_scopes=("profile:read",),
            owner_approval=lambda _request: True,
        )
        self.policy_store.remove_policy(
            owner_id="owner", provider_id="provider", account_id="account",
            tool_name="read_profile", expected_revision=2,
        )
        self.assertFalse(client.kwargs["approver"]("read_profile", {"id": "1"}))

    def test_missing_required_scope_fails_before_client_creation(self):
        with self.assertRaisesRegex(ValueError, "required_oauth_scope_missing"):
            self.service.create_client(
                owner_id="owner", provider_id="provider", account_id="account",
                granted_scopes=(), owner_approval=lambda _request: True,
            )

    def test_policy_client_creation_requires_durable_execution_ledger(self):
        service = MCPRuntimeService(
            connection_managers={"provider": self.manager},
            provider_configs={"provider": MCPProviderConnectionConfig(
                endpoint="https://mcp.example/mcp", allowed_hosts=("mcp.example",),
                required_scopes=("profile:read",),
            )},
            policy_store=self.policy_store, audit_log=self.audit_log,
        )
        self.policy_store.set_policy(
            owner_id="owner", provider_id="provider", account_id="account",
            policy=self._policy(), expected_revision=1,
        )
        with self.assertRaisesRegex(ValueError, "durable_mcp_execution_ledger_required"):
            service.create_client(
                owner_id="owner", provider_id="provider", account_id="account",
                granted_scopes=("profile:read",), owner_approval=lambda _request: True,
            )

    def test_unconfigured_provider_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "mcp_provider_not_configured"):
            self.service.create_client(
                owner_id="owner", provider_id="unknown", account_id="account",
                granted_scopes=("profile:read",),
                owner_approval=lambda _request: True,
            )

    def test_non_string_allowlist_host_is_rejected_as_validation_error(self):
        with self.assertRaisesRegex(ValueError, "mcp_allowed_hosts_invalid"):
            MCPProviderConnectionConfig(
                endpoint="https://mcp.example/mcp", allowed_hosts=("mcp.example", None),
            )

    def test_malformed_granted_scopes_are_rejected_cleanly(self):
        for scopes in ((None,), (["nested"],), ("x" * 129,), ("",)):
            with self.subTest(scopes=scopes):
                with self.assertRaisesRegex(ValueError, "granted_oauth_scopes_invalid"):
                    self.service.create_client(
                        owner_id="owner", provider_id="provider", account_id="account",
                        granted_scopes=scopes,
                        owner_approval=lambda _request: True,
                    )


    def test_runtime_binds_recovery_scanner_to_same_audit_and_ledger(self):
        from core.approval_recovery import ApprovalRecoveryScanner
        ledger = SQLiteToolExecutionLedger(str(Path(self.tmp.name) / "ledger.sqlite3"))
        self.assertIsNone(self.service.recovery_scanner)
        self.service.bind_execution_ledger(ledger)
        self.assertIsInstance(self.service.recovery_scanner, ApprovalRecoveryScanner)
        self.assertIs(self.service.recovery_scanner.audit_log, self.audit_log)
        self.assertIs(self.service.recovery_scanner.execution_ledger, ledger)



    def test_failed_ledger_binding_does_not_publish_partial_runtime_state(self):
        from core.approval_recovery import ApprovalRecoveryScanner

        service = MCPRuntimeService(
            connection_managers={"provider": self.manager},
            provider_configs={"provider": MCPProviderConnectionConfig(
                endpoint="https://mcp.example/mcp",
                allowed_hosts=("mcp.example",),
                required_scopes=("profile:read",),
            )},
            policy_store=self.policy_store,
            audit_log=self.audit_log,
        )
        already_bound = SQLiteToolExecutionLedger(
            str(Path(self.tmp.name) / "already-bound.sqlite3")
        )
        rejected = SQLiteToolExecutionLedger(
            str(Path(self.tmp.name) / "rejected.sqlite3")
        )
        scanner = ApprovalRecoveryScanner(self.audit_log, already_bound)
        service._recovery_scanner = scanner

        with self.assertRaisesRegex(ValueError, "different_execution_ledger"):
            service.bind_execution_ledger(rejected)

        self.assertIsNone(service._execution_ledger)
        self.assertIs(scanner.execution_ledger, already_bound)


    def test_failed_receipt_store_binding_does_not_publish_verifier_or_sink(self):
        import base64
        import os
        from unittest.mock import patch
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        from core.mcp_provider_receipt_store import SQLiteMCPProviderReceiptStore

        service = MCPRuntimeService(
            connection_managers={"provider": self.manager},
            provider_configs={"provider": MCPProviderConnectionConfig(
                endpoint="https://mcp.example/mcp",
                allowed_hosts=("mcp.example",),
                required_scopes=("profile:read",),
            )},
            policy_store=self.policy_store,
            audit_log=self.audit_log,
        )
        service.bind_execution_ledger(self.default_ledger)
        private_key = Ed25519PrivateKey.generate()
        public_key = private_key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        store = SQLiteMCPProviderReceiptStore(str(Path(self.tmp.name) / "audit.sqlite3"))
        with patch.dict(os.environ, {
            "YUKI_TEST_PROVIDER_RECEIPT_PUBLIC_KEY": base64.b64encode(public_key).decode("ascii"),
        }):
            with self.assertRaisesRegex(ValueError, "distinct_database_paths"):
                service.bind_provider_receipt_store(
                    store,
                    key_references={("provider", "account"): "YUKI_TEST_PROVIDER_RECEIPT_PUBLIC_KEY"},
                )

        self.assertIsNone(service._provider_receipt_verifier)
        self.assertIsNone(service.recovery_scanner._provider_receipt_verifier)
        self.assertIsNone(service._provider_receipt_sink)
        self.assertIsNone(service._provider_receipt_store)


    def test_binding_transaction_blocks_management_reads_until_commit(self):
        import threading

        self.service.begin_binding_transaction()
        completed = threading.Event()
        result = []

        def read_provider():
            result.append(self.service.has_provider("provider"))
            completed.set()

        worker = threading.Thread(target=read_provider)
        worker.start()
        self.assertFalse(completed.wait(0.05))
        self.service.commit_binding_transaction()
        self.assertTrue(completed.wait(1.0))
        worker.join(timeout=1.0)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result, [True])

    def test_binding_transaction_blocks_client_creation_until_commit(self):
        import threading

        self.service.begin_binding_transaction()
        completed = threading.Event()

        def create_client():
            try:
                self.service.create_client(
                    owner_id="", provider_id="provider", account_id="account",
                    granted_scopes=("profile:read",), owner_approval=lambda *_: True,
                )
            except ValueError:
                pass
            finally:
                completed.set()

        worker = threading.Thread(target=create_client)
        worker.start()
        self.assertFalse(completed.wait(0.05))
        self.service.commit_binding_transaction()
        self.assertTrue(completed.wait(1.0))
        worker.join(timeout=1.0)
        self.assertFalse(worker.is_alive())

    def test_binding_transaction_rollback_releases_waiting_client_creation(self):
        import threading

        state = self.service.begin_binding_transaction()
        completed = threading.Event()

        def create_client():
            try:
                self.service.create_client(
                    owner_id="", provider_id="provider", account_id="account",
                    granted_scopes=("profile:read",), owner_approval=lambda *_: True,
                )
            except ValueError:
                pass
            finally:
                completed.set()

        worker = threading.Thread(target=create_client)
        worker.start()
        self.assertFalse(completed.wait(0.05))
        self.service.rollback_binding_transaction(state)
        self.assertTrue(completed.wait(1.0))
        worker.join(timeout=1.0)
        self.assertFalse(worker.is_alive())

if __name__ == "__main__":
    unittest.main()

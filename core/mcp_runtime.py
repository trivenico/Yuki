"""Host-composed, owner-scoped MCP runtime service.

This is the application boundary that combines trusted provider connection
configuration, durable policy snapshots, immediate revision fencing, and
metadata-only policy/execution audit. It never discovers or trusts provider
tool metadata as authorization and never creates provider configurations.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import uuid
import threading
from functools import wraps
from types import MappingProxyType
from typing import Mapping
from urllib.parse import urlsplit

from core.mcp_tool_policy import MCPToolPolicy, MCPToolRisk

from core.approval_audit import MCPExecutionAudit, MCPToolPolicyAudit, SQLiteApprovalAuditLog
from core.mcp_tool_policy_store import MCPToolPolicyConflict, SQLiteMCPToolPolicyStore
from core.oauth_mcp_connection import OAuthMCPConnectionManager


@dataclass(frozen=True)
class MCPProviderConnectionConfig:
    """Trusted host configuration for one already-prepared provider."""

    endpoint: str
    allowed_hosts: tuple[str, ...]
    required_scopes: tuple[str, ...] = ()

    def __post_init__(self):
        if not isinstance(self.endpoint, str):
            raise ValueError("mcp_endpoint_invalid")
        try:
            parsed = urlsplit(self.endpoint)
            endpoint_host = parsed.hostname
        except ValueError:
            raise ValueError("mcp_endpoint_invalid") from None
        if (parsed.scheme != "https" or not endpoint_host or parsed.username
                or parsed.password or parsed.fragment):
            raise ValueError("mcp_endpoint_must_be_trusted_https")
        if not isinstance(self.allowed_hosts, tuple) or not self.allowed_hosts:
            raise ValueError("mcp_allowed_hosts_required")
        if any(not isinstance(host, str) for host in self.allowed_hosts):
            raise ValueError("mcp_allowed_hosts_invalid")
        hosts = tuple(host.lower().rstrip(".") for host in self.allowed_hosts)
        if any(not host or "/" in host or ":" in host or "@" in host for host in hosts):
            raise ValueError("mcp_allowed_hosts_invalid")
        if endpoint_host.lower().rstrip(".") not in hosts:
            raise ValueError("mcp_endpoint_host_not_allowlisted")
        if not isinstance(self.required_scopes, tuple) or len(self.required_scopes) > 64:
            raise ValueError("mcp_required_scopes_invalid")
        if any(not isinstance(scope, str) or not scope or len(scope) > 128 for scope in self.required_scopes):
            raise ValueError("mcp_required_scopes_invalid")
        if len(set(self.required_scopes)) != len(self.required_scopes):
            raise ValueError("mcp_required_scopes_duplicate")
        object.__setattr__(self, "allowed_hosts", hosts)


@dataclass(frozen=True)
class MCPTrustedToolDefinition:
    """Host-reviewed risk and scope profile; remote metadata is never consulted."""

    tool_name: str
    risk: MCPToolRisk
    required_scopes: tuple[str, ...]

    def __post_init__(self):
        if not isinstance(self.tool_name, str) or not self.tool_name or len(self.tool_name) > 128:
            raise ValueError("trusted_mcp_tool_name_invalid")
        if not isinstance(self.risk, MCPToolRisk):
            raise ValueError("trusted_mcp_tool_risk_required")
        if not isinstance(self.required_scopes, tuple) or len(self.required_scopes) > 64:
            raise ValueError("trusted_mcp_tool_scopes_invalid")
        if any(not isinstance(scope, str) or not scope or len(scope) > 128
               for scope in self.required_scopes):
            raise ValueError("trusted_mcp_tool_scopes_invalid")
        if len(set(self.required_scopes)) != len(self.required_scopes):
            raise ValueError("trusted_mcp_tool_scopes_duplicate")



def _binding_synchronized(method):
    """Serialize operations that read or mutate live MCP dependency bindings."""
    @wraps(method)
    def synchronized(self, *args, **kwargs):
        with self._binding_lock:
            return method(self, *args, **kwargs)
    return synchronized


class MCPRuntimeService:
    """Build policy-bound clients from host-owned dependencies only.

    Provider managers and endpoint configuration must be prepared by trusted
    startup code. The authenticated owner ID is supplied by the API session;
    model input is never an identity source.
    """

    def __init__(
        self,
        *,
        connection_managers: Mapping[str, OAuthMCPConnectionManager],
        provider_configs: Mapping[str, MCPProviderConnectionConfig],
        policy_store: SQLiteMCPToolPolicyStore,
        audit_log: SQLiteApprovalAuditLog,
        execution_ledger=None,
        trusted_tool_definitions: Mapping[tuple[str, str], "MCPTrustedToolDefinition"] | None = None,
        provider_receipt_verifier=None,
        provider_receipt_sink=None,
    ):
        if not isinstance(connection_managers, Mapping) or not isinstance(provider_configs, Mapping):
            raise TypeError("trusted_mcp_provider_mappings_required")
        if not connection_managers or set(connection_managers) != set(provider_configs):
            raise ValueError("mcp_provider_manager_config_mismatch")
        if not isinstance(policy_store, SQLiteMCPToolPolicyStore):
            raise TypeError("durable_mcp_policy_store_required")
        if not isinstance(audit_log, SQLiteApprovalAuditLog):
            raise TypeError("durable_mcp_audit_log_required")
        for provider_id, manager in connection_managers.items():
            if not isinstance(provider_id, str) or not provider_id.strip():
                raise ValueError("mcp_provider_id_invalid")
            if not isinstance(manager, OAuthMCPConnectionManager):
                raise TypeError("trusted_oauth_mcp_connection_manager_required")
            if not isinstance(provider_configs[provider_id], MCPProviderConnectionConfig):
                raise TypeError("trusted_mcp_provider_config_required")
            if getattr(manager, "_provider_id", None) != provider_id:
                raise ValueError("mcp_manager_provider_identity_mismatch")
        self._binding_lock = threading.RLock()
        self._managers = MappingProxyType(dict(connection_managers))
        self._configs = MappingProxyType(dict(provider_configs))
        self._policies = policy_store
        if execution_ledger is not None:
            from core.tool_execution_ledger import SQLiteToolExecutionLedger
            if not isinstance(execution_ledger, SQLiteToolExecutionLedger):
                raise TypeError("durable_sqlite_mcp_execution_ledger_required")
        # Each SQLite store owns a distinct schema and transaction boundary.
        # Sharing a physical file can couple migrations and failure domains.
        store_paths = {
            "policy": Path(policy_store.database_path).expanduser().resolve(),
            "audit": Path(audit_log.database_path).expanduser().resolve(),
        }
        if execution_ledger is not None:
            store_paths["ledger"] = Path(execution_ledger.database_path).expanduser().resolve()
        if len(set(store_paths.values())) != len(store_paths):
            raise ValueError("mcp_durable_stores_require_distinct_database_paths")
        if provider_receipt_sink is not None and not callable(provider_receipt_sink):
            raise TypeError("provider_receipt_sink_must_be_callable")
        self._provider_receipt_sink = provider_receipt_sink
        self._provider_receipt_verifier = provider_receipt_verifier
        self._execution_ledger = execution_ledger
        self._recovery_scanner = None
        if execution_ledger is not None:
            from core.approval_recovery import ApprovalRecoveryScanner
            self._recovery_scanner = ApprovalRecoveryScanner(
                audit_log, execution_ledger,
                provider_receipt_verifier=provider_receipt_verifier,
            )
        definitions = {} if trusted_tool_definitions is None else trusted_tool_definitions
        if not isinstance(definitions, Mapping):
            raise TypeError("trusted_mcp_tool_definitions_mapping_required")
        normalized = {}
        for key, definition in definitions.items():
            if (not isinstance(key, tuple) or len(key) != 2
                    or key[0] not in self._managers
                    or not isinstance(key[1], str)
                    or not isinstance(definition, MCPTrustedToolDefinition)):
                raise ValueError("trusted_mcp_tool_definition_invalid")
            if definition.tool_name != key[1]:
                raise ValueError("trusted_mcp_tool_definition_name_mismatch")
            normalized[key] = definition
        self._trusted_tool_definitions = MappingProxyType(normalized)
        self._audit = audit_log

    def begin_binding_transaction(self):
        """Lock binding readers until API composition commits or rolls back."""
        self._binding_lock.acquire()
        try:
            return self.capture_binding_state()
        except BaseException:
            self._binding_lock.release()
            raise

    def commit_binding_transaction(self) -> None:
        """Publish a completed composition by releasing its binding lock."""
        self._binding_lock.release()

    def rollback_binding_transaction(self, state) -> None:
        """Restore the prior dependency graph and release the transaction lock."""
        try:
            self.restore_binding_state(state)
        finally:
            self._binding_lock.release()

    @_binding_synchronized
    def capture_binding_state(self):
        """Capture mutable application bindings for composition rollback."""
        scanner = self._recovery_scanner
        if scanner is not None:
            with scanner._binding_lock:
                scanner_ledger = scanner._execution_ledger
                scanner_verifier = scanner._provider_receipt_verifier
        else:
            scanner_ledger = scanner_verifier = None
        verifier = self._provider_receipt_verifier
        return {
            "execution_ledger": self._execution_ledger,
            "recovery_scanner": scanner,
            "scanner_execution_ledger": scanner_ledger,
            "scanner_verifier": scanner_verifier,
            "provider_receipt_verifier": verifier,
            "verifier_replay_guard": (
                verifier._replay_guard if verifier is not None else None
            ),
            "provider_receipt_sink": self._provider_receipt_sink,
            "provider_receipt_store": getattr(self, "_provider_receipt_store", None),
        }

    @_binding_synchronized
    def restore_binding_state(self, state) -> None:
        """Restore exact pre-composition bindings without closing caller resources."""
        if not isinstance(state, dict):
            raise TypeError("mcp_binding_state_invalid")
        current_scanner = self._recovery_scanner
        original_scanner = state["recovery_scanner"]
        if current_scanner is not None and current_scanner is not original_scanner:
            with current_scanner._binding_lock:
                current_scanner._execution_ledger = None
                current_scanner._provider_receipt_verifier = None
        self._execution_ledger = state["execution_ledger"]
        self._recovery_scanner = original_scanner
        self._provider_receipt_verifier = state["provider_receipt_verifier"]
        self._provider_receipt_sink = state["provider_receipt_sink"]
        if state["provider_receipt_store"] is None:
            self.__dict__.pop("_provider_receipt_store", None)
        else:
            self._provider_receipt_store = state["provider_receipt_store"]
        if original_scanner is not None:
            with original_scanner._binding_lock:
                original_scanner._execution_ledger = state["scanner_execution_ledger"]
                original_scanner._provider_receipt_verifier = state["scanner_verifier"]
        verifier = state["provider_receipt_verifier"]
        if verifier is not None:
            verifier._replay_guard = state["verifier_replay_guard"]

    @_binding_synchronized
    def bind_provider_receipt_store(self, receipt_store, *, key_references=None, secret_resolver=None) -> None:
        """Bind durable evidence capture and replay claims before serving clients."""
        from core.mcp_provider_receipt_store import SQLiteMCPProviderReceiptStore
        from core.mcp_provider_receipts import Ed25519MCPProviderReceiptVerifier
        if not isinstance(receipt_store, SQLiteMCPProviderReceiptStore):
            raise TypeError("durable_mcp_provider_receipt_store_required")
        if self._recovery_scanner is None:
            raise ValueError("mcp_execution_ledger_required_for_receipt_recovery")
        # Stage all validation and verifier construction before mutating the
        # live runtime. A rejected bind must leave the prior runtime usable.
        with self._recovery_scanner._binding_lock:
            verifier = self._recovery_scanner._provider_receipt_verifier
        if verifier is None and key_references is not None:
            from core.mcp_provider_key_config import build_provider_receipt_verifier
            verifier = build_provider_receipt_verifier(
                key_references, replay_guard=receipt_store.claim_replay,
                secret_resolver=secret_resolver,
            )
        if not isinstance(verifier, Ed25519MCPProviderReceiptVerifier):
            raise ValueError("ed25519_provider_receipt_verifier_required")
        paths = {
            Path(self._policies.database_path).expanduser().resolve(),
            Path(self._audit.database_path).expanduser().resolve(),
            Path(self._execution_ledger.database_path).expanduser().resolve(),
            Path(receipt_store.database_path).expanduser().resolve(),
        }
        if len(paths) != 4:
            raise ValueError("mcp_durable_stores_require_distinct_database_paths")
        if self._provider_receipt_sink is not None:
            raise ValueError("provider_receipt_sink_already_configured")
        sink = lambda provider_id, account_id, owner_id, receipt, execution_id, call_id: receipt_store.store(
            owner_id=owner_id, provider_id=provider_id, account_id=account_id,
            receipt=receipt, execution_id=execution_id, call_id=call_id,
        )
        # Commit the binding only after every fallible validation step passed.
        verifier._replay_guard = receipt_store.claim_replay
        with self._recovery_scanner._binding_lock:
            self._recovery_scanner._provider_receipt_verifier = verifier
        self._provider_receipt_verifier = verifier
        self._provider_receipt_sink = sink
        self._provider_receipt_store = receipt_store
    @_binding_synchronized
    def has_provider(self, provider_id: str) -> bool:
        """Report whether a provider exists in trusted host configuration."""
        return isinstance(provider_id, str) and provider_id in self._managers

    @_binding_synchronized
    def discover_tools(self, *, owner_id: str, provider_id: str, account_id: str, granted_scopes):
        """Perform inert, owner-bound discovery using only host-configured endpoints."""
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
            raise ValueError("authenticated_owner_required")
        if not isinstance(provider_id, str) or provider_id not in self._managers:
            raise ValueError("mcp_provider_not_configured")
        if not isinstance(account_id, str) or not account_id.strip() or len(account_id) > 256:
            raise ValueError("provider_account_required")
        if not isinstance(granted_scopes, (tuple, list, set, frozenset)) or len(granted_scopes) > 64:
            raise ValueError("granted_oauth_scopes_invalid")
        if any(not isinstance(scope, str) or not scope or len(scope) > 128
               for scope in granted_scopes):
            raise ValueError("granted_oauth_scopes_invalid")
        scopes = tuple(granted_scopes)
        config = self._configs[provider_id]
        if not set(config.required_scopes).issubset(set(scopes)):
            raise ValueError("required_oauth_scope_missing")
        return self._managers[provider_id].discover_tools(
            owner_id=owner_id,
            account_id=account_id,
            endpoint=config.endpoint,
            allowed_hosts=config.allowed_hosts,
            required_scopes=config.required_scopes,
        )

    @_binding_synchronized
    def list_policies(self, *, owner_id: str, provider_id: str, account_id: str):
        """Return an immutable owner/provider/account policy snapshot."""
        if not isinstance(provider_id, str) or provider_id not in self._managers:
            raise ValueError("mcp_provider_not_configured")
        return self._policies.load_registry(
            owner_id=owner_id, provider_id=provider_id, account_id=account_id,
        )


    @_binding_synchronized
    def set_tool_enabled(
        self, *, owner_id: str, provider_id: str, account_id: str,
        tool_name: str, enabled: bool, expected_revision: int,
        owner_confirmed: bool, granted_scopes,
    ) -> int:
        """Apply an owner-confirmed change using only host-reviewed risk metadata."""
        if owner_confirmed is not True:
            raise ValueError("explicit_owner_confirmation_required")
        if type(enabled) is not bool:
            raise ValueError("policy_enabled_invalid")
        registry = self._policies.load_registry(
            owner_id=owner_id, provider_id=provider_id, account_id=account_id,
        )
        if type(expected_revision) is not int or expected_revision < 1:
            raise ValueError("invalid_expected_revision")
        if expected_revision != registry.revision:
            raise MCPToolPolicyConflict("stale_policy_revision")
        previous = registry.get(
            provider_id=provider_id, account_id=account_id, tool_name=tool_name,
        )
        if enabled:
            definition = self._trusted_tool_definitions.get((provider_id, tool_name))
            if definition is None:
                raise ValueError("trusted_tool_definition_not_configured")
            if (not isinstance(granted_scopes, (tuple, list, set, frozenset))
                    or len(granted_scopes) > 64
                    or any(not isinstance(scope, str) or not scope or len(scope) > 128
                           for scope in granted_scopes)):
                raise ValueError("granted_oauth_scopes_invalid")
            if not set(definition.required_scopes).issubset(set(granted_scopes)):
                raise ValueError("required_oauth_scope_missing")
            risk = definition.risk
            required_scopes = definition.required_scopes
        else:
            if previous is None:
                raise ValueError("policy_not_found")
            # Revocation must remain possible after scope loss or trusted-profile removal.
            risk = previous.risk
            required_scopes = previous.required_scopes
        policy = MCPToolPolicy(
            owner_id=owner_id, provider_id=provider_id, account_id=account_id,
            tool_name=tool_name, risk=risk,
            required_scopes=required_scopes,
            version=(previous.version + 1) if previous else 1,
            enabled=enabled,
        )
        self._audit_policy_mutation(
            owner_id=owner_id, provider_id=provider_id, account_id=account_id,
            tool_name=tool_name, operation="enable" if enabled else "disable",
            expected_revision=expected_revision,
        )
        return self._policies.set_policy(
            owner_id=owner_id, provider_id=provider_id, account_id=account_id,
            policy=policy, expected_revision=expected_revision,
        )

    @_binding_synchronized
    def remove_tool_policy(
        self, *, owner_id: str, provider_id: str, account_id: str,
        tool_name: str, expected_revision: int, owner_confirmed: bool,
    ) -> int:
        if owner_confirmed is not True:
            raise ValueError("explicit_owner_confirmation_required")
        registry = self._policies.load_registry(
            owner_id=owner_id, provider_id=provider_id, account_id=account_id,
        )
        if type(expected_revision) is not int or expected_revision < 1:
            raise ValueError("invalid_expected_revision")
        if expected_revision != registry.revision:
            raise MCPToolPolicyConflict("stale_policy_revision")
        if registry.get(provider_id=provider_id, account_id=account_id, tool_name=tool_name) is None:
            raise ValueError("policy_not_found")
        self._audit_policy_mutation(
            owner_id=owner_id, provider_id=provider_id, account_id=account_id,
            tool_name=tool_name, operation="remove", expected_revision=expected_revision,
        )
        return self._policies.remove_policy(
            owner_id=owner_id, provider_id=provider_id, account_id=account_id,
            tool_name=tool_name, expected_revision=expected_revision,
        )

    def _audit_policy_mutation(
        self, *, owner_id: str, provider_id: str, account_id: str,
        tool_name: str, operation: str, expected_revision: int,
    ) -> None:
        identity = json.dumps(
            [provider_id, account_id, tool_name, operation, expected_revision],
            separators=(",", ":"), ensure_ascii=True,
        )
        skill_id = "mcp-policy-" + operation + ":" + hashlib.sha256(identity.encode("utf-8")).hexdigest()
        self._audit.append(
            event_type="approved", pending_id=uuid.uuid4().hex,
            actor=owner_id, skill_id=skill_id,
        )

    @_binding_synchronized
    def bind_execution_ledger(self, execution_ledger) -> None:
        """Bind the application-owned durable ledger before any MCP client is created."""
        from core.tool_execution_ledger import SQLiteToolExecutionLedger
        if not isinstance(execution_ledger, SQLiteToolExecutionLedger):
            raise TypeError("durable_sqlite_mcp_execution_ledger_required")
        if self._execution_ledger is not None and self._execution_ledger is not execution_ledger:
            raise ValueError("mcp_execution_ledger_already_bound")
        if self._recovery_scanner is None:
            from core.approval_recovery import ApprovalRecoveryScanner
            scanner = ApprovalRecoveryScanner(
                self._audit, execution_ledger,
                provider_receipt_verifier=self._provider_receipt_verifier,
            )
            self._recovery_scanner = scanner
        elif self._recovery_scanner.execution_ledger is not execution_ledger:
            # Attach may reject an already-bound scanner; do not publish the
            # runtime's ledger reference until that operation succeeds.
            self._recovery_scanner.attach_execution_ledger(execution_ledger)
        self._execution_ledger = execution_ledger

    @property
    @_binding_synchronized
    def recovery_scanner(self):
        """Expose the scanner bound to this runtime's exact audit and ledger stores."""
        return self._recovery_scanner

    @_binding_synchronized
    def create_client(
        self,
        *,
        owner_id: str,
        provider_id: str,
        account_id: str,
        granted_scopes,
        owner_approval,
        timeout: float = 10,
    ):
        """Create a caller-owned policy-bound client; caller must close it when finished.

        The client captures the current durable ledger and receipt callback bindings.
        Policy authorization remains live through the revision callback, so policy
        changes fence previously created clients without transferring ownership.
        """
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
            raise ValueError("authenticated_owner_required")
        if not isinstance(provider_id, str) or provider_id not in self._managers:
            raise ValueError("mcp_provider_not_configured")
        if not isinstance(account_id, str) or not account_id.strip() or len(account_id) > 256:
            raise ValueError("provider_account_required")
        if not callable(owner_approval):
            raise ValueError("owner_approval_callback_required")
        if self._execution_ledger is None:
            raise ValueError("durable_mcp_execution_ledger_required")
        config = self._configs[provider_id]
        required = set(config.required_scopes)
        if not isinstance(granted_scopes, (tuple, list, set, frozenset)):
            raise ValueError("granted_oauth_scopes_required")
        if len(granted_scopes) > 64 or any(
            not isinstance(scope, str) or not scope or len(scope) > 128
            for scope in granted_scopes
        ):
            raise ValueError("granted_oauth_scopes_invalid")
        normalized_scopes = tuple(granted_scopes)
        if not required.issubset(set(normalized_scopes)):
            raise ValueError("required_oauth_scope_missing")

        registry = self._policies.load_registry(
            owner_id=owner_id, provider_id=provider_id, account_id=account_id,
        )
        policy_audit = MCPToolPolicyAudit(self._audit)
        execution_audit = MCPExecutionAudit(
            self._audit, owner_id=owner_id,
            provider_id=provider_id, account_id=account_id,
        )

        def current_revision():
            return self._policies.current_revision(
                owner_id=owner_id, provider_id=provider_id, account_id=account_id,
            )

        return self._managers[provider_id].create_policy_client(
            owner_id=owner_id,
            account_id=account_id,
            endpoint=config.endpoint,
            allowed_hosts=config.allowed_hosts,
            policy_registry=registry,
            granted_scopes=normalized_scopes,
            owner_approval=owner_approval,
            audit=policy_audit,
            current_revision=current_revision,
            execution_audit=execution_audit,
            execution_ledger=self._execution_ledger,
            provider_receipt_sink=(
                (lambda receipt, execution_id, call_id: self._provider_receipt_sink(
                    provider_id, account_id, owner_id, receipt, execution_id, call_id
                )) if self._provider_receipt_sink is not None else None
            ),
            timeout=timeout,
        )

"""Owner-scoped OAuth-backed MCP client construction."""
from __future__ import annotations

from contextlib import contextmanager
import re
import time
from typing import Callable

from core.mcp_client import MCPHTTPClient


class OAuthMCPConnectionError(RuntimeError):
    """Stable connection setup failure without credential disclosure."""


_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,255}$")
_SCOPE = re.compile(r"^[\x21\x23-\x5B\x5D-\x7E]{1,128}$")


class OAuthMCPConnectionManager:
    """Build restricted MCP clients backed by one trusted OAuth provider."""

    def __init__(self, *, provider_id: str, credential_vault, refresh_service, client_factory: Callable = MCPHTTPClient):
        if not isinstance(provider_id, str) or not _IDENTIFIER.fullmatch(provider_id):
            raise ValueError("provider_id is invalid")
        if not callable(getattr(credential_vault, "get", None)):
            raise TypeError("an encrypted OAuth credential vault is required")
        if not callable(getattr(refresh_service, "refresh_if_needed", None)):
            raise TypeError("an OAuth refresh service is required")
        if not callable(client_factory):
            raise TypeError("an MCP client factory is required")
        self._provider_id, self._vault = provider_id, credential_vault
        self._refresh, self._client_factory = refresh_service, client_factory

    @staticmethod
    def _scopes(values) -> frozenset[str]:
        if not isinstance(values, (tuple, list)) or len(values) > 64:
            raise ValueError("required_scopes must be a bounded list")
        if any(not isinstance(value, str) or not _SCOPE.fullmatch(value) for value in values):
            raise ValueError("required_scopes contains an invalid scope")
        if len(set(values)) != len(values):
            raise ValueError("required_scopes contains duplicate scopes")
        return frozenset(values)

    def discover_tools(self, *, owner_id: str, account_id: str, endpoint: str, allowed_hosts,
                       required_scopes=(), timeout: float = 10):
        """Discover metadata through a manager-bound deny-all MCP client."""
        from core.mcp_tool_discovery import discover_mcp_tools
        client = self.create_client(owner_id=owner_id, account_id=account_id, endpoint=endpoint,
            allowed_hosts=allowed_hosts, allowed_tools=(), approver=lambda _n, _a: False,
            required_scopes=required_scopes, timeout=timeout)
        return discover_mcp_tools(client, owner_id=owner_id, provider_id=self._provider_id, account_id=account_id)

    def create_policy_client(self, *, owner_id: str, account_id: str, endpoint: str, allowed_hosts,
                             policy_registry, granted_scopes, owner_approval, audit, current_revision,
                             execution_audit, timeout: float = 10):
        """Create a policy-bound client; execution lifecycle auditing is mandatory."""
        from core.mcp_tool_policy import MCPToolPolicyRegistry
        if not isinstance(policy_registry, MCPToolPolicyRegistry):
            raise OAuthMCPConnectionError("trusted_tool_policy_registry_required")
        if not callable(execution_audit):
            raise OAuthMCPConnectionError("mcp_execution_audit_required")
        try:
            scope_values = tuple(sorted(granted_scopes)) if isinstance(granted_scopes, (set, frozenset)) else tuple(granted_scopes)
            approver = policy_registry.build_approver(owner_id=owner_id, provider_id=self._provider_id,
                account_id=account_id, granted_scopes=scope_values, owner_approval=owner_approval,
                audit=audit, current_revision=current_revision)
            allowed_tools = policy_registry.tool_names(provider_id=self._provider_id, account_id=account_id)
        except Exception:
            raise OAuthMCPConnectionError("trusted_tool_policy_invalid") from None
        return self.create_client(owner_id=owner_id, account_id=account_id, endpoint=endpoint,
            allowed_hosts=allowed_hosts, allowed_tools=allowed_tools, approver=approver,
            required_scopes=scope_values, execution_audit=execution_audit, timeout=timeout)

    def create_client(self, *, owner_id: str, account_id: str, endpoint: str, allowed_hosts,
                      allowed_tools, approver, required_scopes=(), execution_audit=None, timeout: float = 10):
        """Create a client with a private just-in-time OAuth token callback."""
        if not isinstance(owner_id, str) or not _IDENTIFIER.fullmatch(owner_id):
            raise OAuthMCPConnectionError("authenticated_owner_invalid")
        if not isinstance(account_id, str) or not _IDENTIFIER.fullmatch(account_id):
            raise OAuthMCPConnectionError("provider_account_invalid")
        scopes = self._scopes(required_scopes)
        if not callable(approver):
            raise OAuthMCPConnectionError("explicit_tool_approver_required")
        if not isinstance(allowed_tools, (set, frozenset, tuple, list)):
            raise OAuthMCPConnectionError("explicit_tool_allowlist_required")
        if any(not isinstance(name, str) or not name or len(name) > 128 for name in allowed_tools):
            raise OAuthMCPConnectionError("invalid_tool_allowlist")
        if execution_audit is not None and not callable(execution_audit):
            raise OAuthMCPConnectionError("mcp_execution_audit_invalid")

        def access_token_provider() -> str:
            try:
                status = self._refresh.refresh_if_needed(owner_id=owner_id, account_id=account_id)
                if (not isinstance(status, dict) or status.get("provider_id") != self._provider_id
                        or status.get("account_id") != account_id):
                    raise OAuthMCPConnectionError("credential_context_mismatch")
                granted = status.get("scopes")
                if not isinstance(granted, (tuple, list)) or not scopes.issubset(set(granted)):
                    raise OAuthMCPConnectionError("required_oauth_scope_missing")
                credential = self._vault.get(owner_id=owner_id, provider_id=self._provider_id, account_id=account_id)
                if (credential is None or credential.owner_id != owner_id or credential.provider_id != self._provider_id
                        or credential.account_id != account_id or not scopes.issubset(set(credential.scopes))):
                    raise OAuthMCPConnectionError("credential_not_available")
                token = credential.access_token
                expires_at = credential.expires_at
                if (not isinstance(token, str) or not token
                        or type(expires_at) is not int):
                    raise OAuthMCPConnectionError("credential_not_available")
                remaining_lifetime = expires_at - time.time()
                if remaining_lifetime <= 0:
                    raise OAuthMCPConnectionError("credential_not_available")
                # MCPHTTPClient consumes a monotonic deadline, not wall-clock time.
                generation = credential.lifecycle_generation
                principal_id = owner_id + ":" + self._provider_id + ":" + account_id

                @contextmanager
                def dispatch_lease():
                    lease_id = self._vault.acquire_dispatch_lease(
                        owner_id=owner_id, provider_id=self._provider_id,
                        account_id=account_id, generation=generation,
                    )
                    try:
                        yield
                    finally:
                        # A failed release intentionally leaves a durable lease
                        # behind. Disconnect then times out safely rather than
                        # assuming an in-flight request has drained.
                        try:
                            self._vault.release_dispatch_lease(lease_id)
                        except Exception:
                            pass

                return (token, time.monotonic() + remaining_lifetime, principal_id, dispatch_lease)
            except OAuthMCPConnectionError:
                raise
            except Exception:
                raise OAuthMCPConnectionError("credential_not_available") from None

        try:
            return self._client_factory(endpoint, allowed_hosts=allowed_hosts, allowed_tools=allowed_tools,
                approver=approver, access_token_provider=access_token_provider,
                execution_audit=execution_audit, require_principal_binding=True,
                timeout=timeout)
        except OAuthMCPConnectionError:
            raise
        except Exception:
            raise OAuthMCPConnectionError("mcp_client_configuration_invalid") from None

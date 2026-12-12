"""Restricted MCP Streamable HTTP client. No stdio subprocesses or implicit tool trust."""
from __future__ import annotations

import hashlib
import json
import re
import threading
import uuid
from urllib.parse import urlsplit

from core.mcp_pinned_transport import MCPPinnedTransportError, PinnedMCPHTTPTransport
from core.prompt_guard import scan_untrusted_text


class MCPError(RuntimeError):
    pass


class MCPRemoteError(MCPError):
    """The remote server returned an explicit JSON-RPC error response."""


class MCPHTTPClient:
    MAX_RESPONSE_BYTES = 1_000_000
    PROTOCOL_VERSION = "2025-03-26"
    _BEARER_TOKEN = re.compile(r"^[A-Za-z0-9._~+/-]+=*$")

    def __init__(self, endpoint, *, allowed_hosts=(), allowed_tools=(), approver=None,
                 access_token_provider=None, timeout=10, http_transport=None,
                 execution_audit=None, execution_ledger=None, provider_receipt_sink=None):
        self.allowed_hosts = frozenset(str(host).lower().rstrip(".") for host in allowed_hosts)
        self.endpoint = self._validate_endpoint(endpoint, self.allowed_hosts)
        self.allowed_tools = frozenset(allowed_tools)
        self.approver = approver
        if access_token_provider is not None and not callable(access_token_provider):
            raise TypeError("MCP access token provider must be callable.")
        self._access_token_provider = access_token_provider
        if execution_audit is not None and not callable(execution_audit):
            raise TypeError("MCP execution audit must be callable.")
        self._execution_audit = execution_audit
        if provider_receipt_sink is not None and not callable(provider_receipt_sink):
            raise TypeError("MCP provider receipt sink must be callable.")
        self._provider_receipt_sink = provider_receipt_sink
        if execution_ledger is not None:
            from core.tool_execution_ledger import SQLiteToolExecutionLedger
            if not isinstance(execution_ledger, SQLiteToolExecutionLedger):
                raise TypeError("durable_sqlite_mcp_execution_ledger_required")
        self._execution_ledger = execution_ledger
        if execution_ledger is not None and not callable(getattr(execution_audit, "record_execution", None)):
            raise TypeError("typed_mcp_execution_audit_required_for_durable_ledger")
        self.timeout = timeout
        if http_transport is not None and not callable(getattr(http_transport, "post_json", None)):
            raise TypeError("MCP HTTP transport must provide post_json.")
        self._http = http_transport or PinnedMCPHTTPTransport(allowed_hosts=self.allowed_hosts, timeout=timeout)
        self.session_id = None
        self._initialized = False
        self._request_id = 0
        self._lifecycle_lock = threading.RLock()
        self._closed = False

    @staticmethod
    def _validate_endpoint(endpoint, allowed_hosts):
        if not isinstance(endpoint, str) or not 1 <= len(endpoint) <= 2048:
            raise MCPError("MCP endpoint must be a bounded URL.")
        try:
            parts = urlsplit(endpoint)
            port = parts.port
        except ValueError:
            raise MCPError("MCP endpoint is invalid.") from None
        host = (parts.hostname or "").lower().rstrip(".")
        if (parts.scheme != "https" or not host or parts.username is not None
                or parts.password is not None or port not in (None, 443)
                or parts.fragment or host not in allowed_hosts):
            raise MCPError("MCP endpoint is not trusted.")
        return endpoint

    def _authorization_header(self):
        if self._access_token_provider is None:
            return None
        try:
            token = self._access_token_provider()
        except Exception:
            raise MCPError("MCP authorization credentials are unavailable.") from None
        if not isinstance(token, str) or not token or len(token) > 8192 or not self._BEARER_TOKEN.fullmatch(token):
            raise MCPError("MCP authorization credentials are invalid.")
        return "Bearer " + token

    def _rpc(self, method, params=None, *, notification=False, receipt_context=None):
        """Serialize session and request-ID state for this client instance."""
        with self._lifecycle_lock:
            if self._closed:
                raise MCPError("MCP client is closed.")
            return self._rpc_locked(
                method, params, notification=notification,
                receipt_context=receipt_context,
            )

    def close(self):
        """Close this caller-owned client; transports release sockets per request."""
        with self._lifecycle_lock:
            self._closed = True

    def __enter__(self):
        with self._lifecycle_lock:
            if self._closed:
                raise MCPError("MCP client is closed.")
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()
        return False

    def _rpc_locked(self, method, params=None, *, notification=False, receipt_context=None):
        self._request_id += 1
        payload = {"jsonrpc": "2.0", "method": method}
        if not notification:
            payload["id"] = self._request_id
        if params is not None:
            payload["params"] = params
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        authorization = self._authorization_header()
        if authorization is not None:
            headers["Authorization"] = authorization
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self._initialized:
            headers["MCP-Protocol-Version"] = self.PROTOCOL_VERSION
        try:
            status, response_headers, body = self._http.post_json(self.endpoint, payload=payload, headers=headers)
            if method == "tools/call" and self._provider_receipt_sink is not None:
                receipt = next((value for key, value in response_headers.items()
                                if isinstance(key, str) and key.lower() == "mcp-execution-receipt"), None)
                if receipt is not None:
                    if not isinstance(receipt, str) or not receipt.strip() or len(receipt.encode("utf-8")) > 16384:
                        raise MCPError("MCP provider receipt header is invalid.")
                    try:
                        if (not isinstance(receipt_context, tuple) or len(receipt_context) != 2
                                or any(not isinstance(value, str) or not value for value in receipt_context)):
                            raise MCPError("MCP provider receipt correlation is unavailable.")
                        self._provider_receipt_sink(receipt, receipt_context[0], receipt_context[1])
                    except Exception:
                        raise MCPError("MCP provider receipt could not be securely retained.") from None
        except MCPPinnedTransportError:
            raise MCPError("MCP server was unreachable or rejected the request.") from None
        self.session_id = response_headers.get("mcp-session-id", self.session_id)
        if not body and notification and status in (202, 204):
            return None
        content_type = response_headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if content_type != "application/json" and not content_type.endswith("+json"):
            raise MCPError("MCP server returned an unsupported response content type.")
        try:
            result = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise MCPError("MCP server returned invalid JSON.") from None
        if not isinstance(result, dict) or result.get("jsonrpc") != "2.0":
            raise MCPError("MCP server returned an invalid JSON-RPC envelope.")
        if not notification and result.get("id") != self._request_id:
            raise MCPError("MCP server returned a mismatched response identifier.")
        if "error" in result:
            raise MCPRemoteError("MCP server returned a JSON-RPC error.")
        return result.get("result")

    def initialize(self):
        result = self._rpc("initialize", {
            "protocolVersion": self.PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "Yuki", "version": "0.1"},
        })
        if not isinstance(result, dict):
            raise MCPError("MCP initialize response is invalid.")
        self._initialized = True
        self._rpc("notifications/initialized", notification=True)
        return {"server_info": result.get("serverInfo", {}),
                "protocol_version": result.get("protocolVersion", self.PROTOCOL_VERSION)}

    def list_tools(self):
        result = self._rpc("tools/list", {})
        tools = result.get("tools", []) if isinstance(result, dict) else None
        if not isinstance(tools, list):
            raise MCPError("MCP tools/list response is invalid.")
        safe = []
        for tool in tools[:200]:
            if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
                continue
            safe.append({"name": tool["name"][:128], "description": str(tool.get("description", ""))[:500],
                         "input_schema": tool.get("inputSchema", {})})
        return safe

    def _record_execution(self, event, invocation_id, tool_name, payload_hash,
                          execution_id=None, call_id=None):
        if self._execution_audit is None:
            return
        recorder = getattr(self._execution_audit, "record_execution", None)
        if callable(recorder):
            recorder(event, invocation_id, tool_name, payload_hash,
                     execution_id=execution_id, call_id=call_id)
        else:
            # Legacy callbacks remain supported; the typed MCPExecutionAudit
            # adapter is required for durable payload correlation.
            self._execution_audit(event, invocation_id, tool_name)

    def call_tool(self, name, arguments, *, execution_id=None, call_id=None):
        if not isinstance(name, str) or name not in self.allowed_tools:
            raise MCPError("MCP tool is not explicitly allow-listed.")
        if not isinstance(arguments, dict):
            raise MCPError("MCP tool arguments must be an object.")
        try:
            encoded_arguments = json.dumps(arguments, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError, UnicodeEncodeError):
            raise MCPError("MCP tool arguments must be JSON-serializable.") from None
        if len(encoded_arguments) > 64000:
            raise MCPError("MCP tool arguments exceed the 64 KB limit.")
        if self.approver is None or self.approver(name, arguments) is not True:
            raise MCPError("MCP tool call was not explicitly approved.")

        if self._execution_ledger is not None and execution_id is None:
            raise MCPError("Durable MCP execution requires structured execution and call identifiers.")
        if (execution_id is None) != (call_id is None):
            raise MCPError("Structured execution ID and call ID must be supplied together.")
        if execution_id is not None and (
            not isinstance(execution_id, str) or not re.fullmatch(r"[a-f0-9]{64}", execution_id)
            or not isinstance(call_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", call_id)
        ):
            raise MCPError("Structured execution correlation is invalid.")
        invocation_id = uuid.uuid4().hex
        canonical_arguments = json.dumps(arguments, sort_keys=True, ensure_ascii=False,
                                         separators=(",", ":"), allow_nan=False)
        payload_hash = hashlib.sha256(canonical_arguments.encode("utf-8")).hexdigest()
        if self._execution_ledger is not None:
            try:
                prepared = self._execution_ledger.prepare(execution_id, call_id, name, arguments)
                if (prepared.get("execution_id") != execution_id or prepared.get("call_id") != call_id
                        or prepared.get("tool_name") != name or prepared.get("payload_hash") != payload_hash):
                    raise MCPError("MCP execution ledger identity does not match the approved call.")
                if self._execution_ledger.claim(execution_id, call_id) is None:
                    raise MCPError("MCP execution already exists and cannot be replayed.")
                if self._execution_ledger.mark_started(execution_id, call_id) is None:
                    raise MCPError("MCP execution could not acquire its durable start fence.")
            except MCPError:
                raise
            except Exception:
                raise MCPError("MCP execution ledger is unavailable; call was not dispatched.") from None
        try:
            self._record_execution("execution_started", invocation_id, name, payload_hash, execution_id, call_id)
        except Exception:
            if self._execution_ledger is not None:
                try:
                    self._execution_ledger.mark_unknown(execution_id, call_id)
                except Exception:
                    pass
            raise MCPError("MCP execution audit is unavailable; call was not dispatched.") from None

        try:
            result = self._rpc("tools/call", {"name": name, "arguments": arguments}, receipt_context=(execution_id, call_id))
        except MCPRemoteError:
            # A JSON-RPC error is an application-level response, but it does
            # not prove that the provider performed no partial side effect.
            # Preserve the invocation for reconciliation rather than retry.
            if self._execution_ledger is not None:
                try:
                    self._execution_ledger.mark_unknown(execution_id, call_id)
                except Exception:
                    pass
            try:
                self._record_execution("outcome_unknown", invocation_id, name, payload_hash, execution_id, call_id)
            except Exception:
                pass
            raise
        except Exception:
            if self._execution_ledger is not None:
                try:
                    self._execution_ledger.mark_unknown(execution_id, call_id)
                except Exception:
                    pass
            try:
                self._record_execution("outcome_unknown", invocation_id, name, payload_hash, execution_id, call_id)
            except Exception:
                pass
            raise

        # MCP tool-level errors are not proof that an external side effect did
        # not occur: a provider may fail after partially applying the operation.
        # Keep these outcomes in the reconciliation queue instead of closing
        # the approval lifecycle as a definitive failure.
        event = "outcome_unknown" if isinstance(result, dict) and result.get("isError") is True else "executed"
        if self._execution_ledger is not None:
            try:
                if event == "outcome_unknown":
                    self._execution_ledger.mark_unknown(execution_id, call_id)
                else:
                    durable_output = json.dumps(result, ensure_ascii=False, sort_keys=True,
                                                separators=(",", ":"), allow_nan=False)
                    if len(durable_output.encode("utf-8")) > 3600:
                        raise ValueError("mcp_result_exceeds_durable_limit")
                    if self._execution_ledger.complete(execution_id, call_id, durable_output) is None:
                        raise RuntimeError("mcp_ledger_completion_not_committed")
            except Exception:
                try:
                    self._execution_ledger.mark_unknown(execution_id, call_id)
                except Exception:
                    pass
                raise MCPError("MCP result could not be durably committed; operator reconciliation is required.") from None
        try:
            self._record_execution(event, invocation_id, name, payload_hash, execution_id, call_id)
        except Exception:
            raise MCPError("MCP result received but durable audit confirmation failed.") from None
        if event == "outcome_unknown":
            # Do not expose a tool-level error as an ordinary successful tool
            # result. Its external effects are unresolved and require operator
            # reconciliation before any dependent action can proceed.
            raise MCPError("MCP tool reported an uncertain outcome; operator reconciliation is required.")

        serialized = json.dumps(result, ensure_ascii=False)
        scan = scan_untrusted_text(serialized)
        return {"result": result, "untrusted": True, "prompt_injection_scan": scan}

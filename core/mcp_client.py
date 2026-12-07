"""Restricted MCP Streamable HTTP client. No stdio subprocesses or implicit tool trust."""
from __future__ import annotations

import json
import math
import re
import threading
import time
import uuid
from urllib.parse import urlsplit

from core.mcp_pinned_transport import MCPPinnedTransportError, PinnedMCPHTTPTransport
from core.prompt_guard import scan_untrusted_text


class MCPError(RuntimeError):
    pass


class MCPRemoteError(MCPError):
    """The remote server returned an explicit JSON-RPC error response."""


class MCPPreDispatchError(MCPError):
    """A request was rejected locally before transport dispatch began."""
    pass


class MCPHTTPClient:
    MAX_RESPONSE_BYTES = 1_000_000
    PROTOCOL_VERSION = "2025-03-26"
    _BEARER_TOKEN = re.compile(r"^[A-Za-z0-9._~+/-]+=*$")

    def __init__(self, endpoint, *, allowed_hosts=(), allowed_tools=(), approver=None,
                 access_token_provider=None, require_principal_binding=False,
                 timeout=10, http_transport=None, execution_audit=None):
        self.allowed_hosts = frozenset(str(host).lower().rstrip(".") for host in allowed_hosts)
        self.endpoint = self._validate_endpoint(endpoint, self.allowed_hosts)
        self.allowed_tools = frozenset(allowed_tools)
        self.approver = approver
        if access_token_provider is not None and not callable(access_token_provider):
            raise TypeError("MCP access token provider must be callable.")
        self._access_token_provider = access_token_provider
        if type(require_principal_binding) is not bool:
            raise TypeError("MCP principal-binding requirement must be a boolean.")
        if require_principal_binding and access_token_provider is None:
            raise ValueError("MCP principal binding requires an access-token provider.")
        self._require_principal_binding = require_principal_binding
        self._session_principal_id = None
        if execution_audit is not None and not callable(execution_audit):
            raise TypeError("MCP execution audit must be callable.")
        self._execution_audit = execution_audit
        self.timeout = timeout
        if http_transport is not None and not callable(getattr(http_transport, "post_json", None)):
            raise TypeError("MCP HTTP transport must provide post_json.")
        self._http = http_transport or PinnedMCPHTTPTransport(allowed_hosts=self.allowed_hosts, timeout=timeout)
        self.session_id = None
        self._initialized = False
        self._request_id = 0
        # Serialize protocol state transitions and request/response correlation.
        self._state_lock = threading.RLock()
        self._state_changed = threading.Condition(self._state_lock)
        self._initializing = False
        self._session_generation = 0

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
            return None, None, None, None
        try:
            credential = self._access_token_provider()
        except Exception:
            raise MCPPreDispatchError("MCP authorization credentials are unavailable.") from None
        expires_at = None
        principal_id = None
        dispatch_lease_factory = None
        if isinstance(credential, tuple) and len(credential) in (2, 3, 4):
            if len(credential) == 4:
                token, expires_at, principal_id, dispatch_lease_factory = credential
            elif len(credential) == 3:
                token, expires_at, principal_id = credential
            else:
                token, expires_at = credential
            if type(expires_at) not in (int, float) or not math.isfinite(expires_at):
                raise MCPPreDispatchError("MCP authorization credentials are invalid.")
        else:
            token = credential
        if (not isinstance(token, str) or not token or len(token) > 8192
                or not self._BEARER_TOKEN.fullmatch(token)):
            raise MCPPreDispatchError("MCP authorization credentials are invalid.")
        if dispatch_lease_factory is not None and not callable(dispatch_lease_factory):
            raise MCPPreDispatchError("MCP dispatch lease provider is invalid.")
        if principal_id is not None and (
                not isinstance(principal_id, str) or not principal_id
                or len(principal_id) > 256
                or any(ord(char) < 0x21 or ord(char) > 0x7e for char in principal_id)):
            raise MCPPreDispatchError("MCP authorization credentials are invalid.")
        if self._require_principal_binding and principal_id is None:
            raise MCPPreDispatchError("MCP credentials require a stable principal identifier.")
        if expires_at is not None and expires_at <= time.monotonic():
            raise MCPPreDispatchError("MCP authorization credentials have expired.")
        return "Bearer " + token, expires_at, principal_id, dispatch_lease_factory

    def _validate_session_principal(self, principal_id, *, initializing=False):
        if self._require_principal_binding and principal_id is None:
            raise MCPPreDispatchError("MCP credentials require a stable principal identifier.")
        if initializing:
            if principal_id is not None:
                self._session_principal_id = principal_id
            return
        if self._session_principal_id is not None and principal_id != self._session_principal_id:
            raise MCPPreDispatchError(
                "MCP authenticated principal changed during the session; request was not dispatched."
            )

    def _rpc(self, method, params=None, *, notification=False):
        # Bind credentials to the session generation observed before invoking
        # the external provider. Never send an old credential snapshot to a
        # session established while the provider was running.
        with self._state_lock:
            request_generation = self._session_generation
        authorization, authorization_expires_at, principal_id, dispatch_lease_factory = self._authorization_header()
        with self._state_lock:
            if self._session_generation != request_generation:
                raise MCPPreDispatchError(
                    "MCP session changed while acquiring credentials; request was not dispatched."
                )
            self._validate_session_principal(principal_id, initializing=(method == "initialize"))
            return self._rpc_locked(method, params, notification=notification,
                                    authorization_header=authorization,
                                    authorization_expires_at=authorization_expires_at,
                                    dispatch_lease_factory=dispatch_lease_factory)

    def _rpc_locked(self, method, params=None, *, notification=False, authorization_header=None,
                    authorization_expires_at=None, dispatch_lease_factory=None):
        self._request_id += 1
        payload = {"jsonrpc": "2.0", "method": method}
        if not notification:
            payload["id"] = self._request_id
        if params is not None:
            payload["params"] = params
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        if authorization_header is not None:
            headers["Authorization"] = authorization_header
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self._initialized:
            headers["MCP-Protocol-Version"] = self.PROTOCOL_VERSION
        if authorization_expires_at is not None and time.monotonic() >= authorization_expires_at:
            raise MCPPreDispatchError("MCP authorization credentials expired before dispatch.")
        try:
            if dispatch_lease_factory is None:
                status, response_headers, body = self._http.post_json(
                    self.endpoint, payload=payload, headers=headers
                )
            else:
                lease_context = dispatch_lease_factory()
                try:
                    lease_context.__enter__()
                except Exception:
                    raise MCPPreDispatchError(
                        "MCP dispatch lease could not be acquired; request was not sent."
                    ) from None
                try:
                    status, response_headers, body = self._http.post_json(
                        self.endpoint, payload=payload, headers=headers
                    )
                except BaseException as error:
                    lease_context.__exit__(type(error), error, error.__traceback__)
                    raise
                else:
                    lease_context.__exit__(None, None, None)
        except MCPPreDispatchError:
            raise
        except MCPPinnedTransportError:
            raise MCPError("MCP server was unreachable or rejected the request.") from None
        if type(status) is not int or not isinstance(response_headers, dict) or not isinstance(body, bytes):
            raise MCPError("MCP server returned an invalid HTTP response.")
        if status == 404 and self.session_id is not None:
            # The remote session no longer exists. Invalidate local state, but never
            # replay the request: a failed tool call may have had side effects.
            self.session_id = None
            self._initialized = False
            self._session_generation += 1
            raise MCPError("MCP session was not found; initialize a new session explicitly.")
        if (status not in (202, 204) if notification else status != 200):
            raise MCPError("MCP server returned an unexpected HTTP status.")
        received_session_id = response_headers.get("mcp-session-id")
        if received_session_id is not None:
            if (not isinstance(received_session_id, str) or not 1 <= len(received_session_id) <= 1024
                    or any(ord(char) < 0x21 or ord(char) > 0x7e for char in received_session_id)):
                raise MCPError("MCP server returned an invalid session identifier.")
            if received_session_id != self.session_id:
                self._session_generation += 1
                self.session_id = received_session_id
        if notification:
            if status not in (202, 204) or body:
                raise MCPError("MCP server returned an invalid notification response.")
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
        if not notification and (type(result.get("id")) is not type(self._request_id) or result.get("id") != self._request_id):
            raise MCPError("MCP server returned a mismatched response identifier.")
        has_result = "result" in result
        has_error = "error" in result
        if has_result == has_error:
            raise MCPError("MCP server returned an invalid JSON-RPC response shape.")
        if has_error:
            error = result["error"]
            if (not isinstance(error, dict)
                    or type(error.get("code")) is not int
                    or not isinstance(error.get("message"), str)):
                raise MCPError("MCP server returned an invalid JSON-RPC error object.")
            raise MCPRemoteError("MCP server returned a JSON-RPC error.")
        return result["result"]

    def initialize(self):
        with self._state_changed:
            if self._initializing:
                raise MCPError("MCP initialization is already in progress.")
            self._initializing = True
            self._initialized = False
            self._session_generation += 1
            self.session_id = None
            self._session_principal_id = None
        try:
            result = self._rpc("initialize", {
                "protocolVersion": self.PROTOCOL_VERSION, "capabilities": {},
                "clientInfo": {"name": "Yuki", "version": "0.1"},
            })
            if (not isinstance(result, dict)
                    or not isinstance(result.get("protocolVersion"), str)
                    or result["protocolVersion"] != self.PROTOCOL_VERSION
                    or not isinstance(result.get("capabilities"), dict)
                    or not isinstance(result.get("serverInfo"), dict)):
                raise MCPError("MCP initialize response is invalid or uses an unsupported protocol version.")
            with self._state_lock:
                self._initialized = True
            self._rpc("notifications/initialized", notification=True)
            return {"server_info": result["serverInfo"],
                    "protocol_version": result["protocolVersion"]}
        except Exception:
            with self._state_lock:
                self._initialized = False
                self.session_id = None
                self._session_principal_id = None
            raise
        finally:
            with self._state_changed:
                self._initializing = False
                self._state_changed.notify_all()
    @staticmethod
    def _sanitize_tool_schema(value, *, max_nodes=5000, max_depth=16):
        nodes = [0]

        def visit(item, depth):
            nodes[0] += 1
            if nodes[0] > max_nodes or depth > max_depth:
                raise MCPError("MCP tool input schema exceeds structural limits.")
            if item is None or isinstance(item, (bool, int, float)):
                if isinstance(item, float) and not math.isfinite(item):
                    raise MCPError("MCP tool input schema contains an invalid number.")
                return item
            if isinstance(item, str):
                if len(item) > 8192:
                    raise MCPError("MCP tool input schema contains an oversized string.")
                return item
            if isinstance(item, list):
                if len(item) > 500:
                    raise MCPError("MCP tool input schema contains too many array entries.")
                return [visit(child, depth + 1) for child in item]
            if isinstance(item, dict):
                if len(item) > 500 or any(not isinstance(key, str) or len(key) > 256 for key in item):
                    raise MCPError("MCP tool input schema contains invalid object keys.")
                return {key: visit(child, depth + 1) for key, child in item.items()}
            raise MCPError("MCP tool input schema contains an unsupported value.")

        if not isinstance(value, dict):
            raise MCPError("MCP tool input schema must be an object.")
        return visit(value, 0)

    def _require_initialized(self):
        while self._initializing:
            self._state_changed.wait()
        if not self._initialized:
            raise MCPError("MCP client must be initialized before protocol operations.")

    def list_tools(self):
        with self._state_lock:
            self._require_initialized()
            request_generation = self._session_generation
        authorization, authorization_expires_at, principal_id, dispatch_lease_factory = self._authorization_header()
        with self._state_lock:
            self._require_initialized()
            if self._session_generation != request_generation:
                raise MCPPreDispatchError(
                    "MCP session changed while acquiring credentials; request was not dispatched."
                )
            self._validate_session_principal(principal_id)
            result = self._rpc_locked(
                "tools/list", {}, authorization_header=authorization,
                authorization_expires_at=authorization_expires_at,
                dispatch_lease_factory=dispatch_lease_factory,
            )
        tools = result.get("tools", []) if isinstance(result, dict) else None
        if not isinstance(tools, list):
            raise MCPError("MCP tools/list response is invalid.")
        safe = []
        for tool in tools[:200]:
            if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
                continue
            name = tool["name"]
            if not name or len(name) > 128:
                continue
            description = tool.get("description", "")
            if not isinstance(description, str):
                description = ""
            schema = self._sanitize_tool_schema(tool.get("inputSchema", {}))
            safe.append({"name": name, "description": description[:500],
                         "input_schema": schema})
        return safe

    def _record_execution(self, event, invocation_id, tool_name):
        if self._execution_audit is not None:
            self._execution_audit(event, invocation_id, tool_name)

    def call_tool(self, name, arguments):
        if not isinstance(name, str) or name not in self.allowed_tools:
            raise MCPError("MCP tool is not explicitly allow-listed.")
        if not isinstance(arguments, dict):
            raise MCPError("MCP tool arguments must be an object.")

        def validate_json_value(value):
            if value is None or type(value) in (str, bool, int):
                return
            if type(value) is float:
                if not math.isfinite(value):
                    raise MCPError("MCP tool arguments must be finite JSON numbers.")
                return
            if type(value) is list:
                for item in value:
                    validate_json_value(item)
                return
            if type(value) is dict:
                if any(not isinstance(key, str) for key in value):
                    raise MCPError("MCP tool argument object keys must be strings.")
                for item in value.values():
                    validate_json_value(item)
                return
            raise MCPError("MCP tool arguments must contain only JSON values.")

        validate_json_value(arguments)
        try:
            encoded_arguments = json.dumps(
                arguments, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).encode("utf-8")
        except (TypeError, ValueError, UnicodeEncodeError):
            raise MCPError("MCP tool arguments must be JSON-serializable.") from None
        if len(encoded_arguments) > 64000:
            raise MCPError("MCP tool arguments exceed the 64 KB limit.")

        # Check initialization before approval, then run callbacks outside the lock.
        with self._state_lock:
            self._require_initialized()
            approval_generation = self._session_generation
        dispatch_arguments = json.loads(encoded_arguments.decode("utf-8"))
        approval_arguments = json.loads(encoded_arguments.decode("utf-8"))
        if self.approver is None or self.approver(name, approval_arguments) is not True:
            raise MCPError("MCP tool call was not explicitly approved.")

        invocation_id = uuid.uuid4().hex
        try:
            self._record_execution("execution_started", invocation_id, name)
        except Exception:
            raise MCPError("MCP execution audit is unavailable; call was not dispatched.") from None

        try:
            # Resolve credentials before acquiring the protocol-state lock.
            authorization, authorization_expires_at, principal_id, dispatch_lease_factory = self._authorization_header()
            with self._state_lock:
                try:
                    self._require_initialized()
                    if self._session_generation != approval_generation:
                        raise MCPPreDispatchError(
                            "MCP session changed after approval; call was not dispatched."
                        )
                    self._validate_session_principal(principal_id)
                except MCPPreDispatchError:
                    raise
                except MCPError:
                    raise MCPPreDispatchError(
                        "MCP client initialization changed before dispatch."
                    ) from None
                result = self._rpc_locked(
                    "tools/call", {"name": name, "arguments": dispatch_arguments},
                    authorization_header=authorization,
                    authorization_expires_at=authorization_expires_at,
                    dispatch_lease_factory=dispatch_lease_factory,
                )
        except MCPPreDispatchError:
            try:
                self._record_execution("execution_blocked", invocation_id, name)
            except Exception:
                raise MCPError("MCP call was not dispatched, but durable audit confirmation failed.") from None
            raise
        except MCPRemoteError:
            try:
                self._record_execution("execution_failed", invocation_id, name)
            except Exception:
                raise MCPError("MCP server reported tool failure, but durable audit confirmation failed.") from None
            raise
        except Exception:
            try:
                self._record_execution("outcome_unknown", invocation_id, name)
            except Exception:
                raise MCPError("MCP tool outcome is unknown and durable audit confirmation failed.") from None
            raise

        event = "execution_failed" if isinstance(result, dict) and result.get("isError") is True else "executed"
        try:
            self._record_execution(event, invocation_id, name)
        except Exception:
            raise MCPError("MCP result received but durable audit confirmation failed.") from None
        serialized = json.dumps(result, ensure_ascii=False)
        scan = scan_untrusted_text(serialized)
        return {"result": result, "untrusted": True, "prompt_injection_scan": scan}

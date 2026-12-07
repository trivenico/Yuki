"""Task-scoped adapter for policy-bound remote MCP tools.

This adapter deliberately does not route MCP through GuardedToolRuntime.
MCPHTTPClient remains responsible for owner approval, live policy revision
fencing, OAuth scope checks, and durable execution auditing. The task harness
only narrows the already-authorized remote tool surface.
"""
from __future__ import annotations

import json
import re
from copy import deepcopy
from typing import Any, Mapping

from core.structured_tool_protocol import (
    StructuredToolResult,
    parse_tool_calls,
)

_ALIAS = re.compile(r"^mcp\.[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,63}\.[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$")
_MAX_RESULT_BYTES = 4_000


class MCPTaskToolboxError(ValueError):
    """Invalid task-scoped MCP toolbox configuration or invocation."""


class MCPTaskToolboxSession:
    """Expose reviewed MCP schemas under task-scoped, namespaced aliases.

    tool_definitions must come from trusted application configuration, not
    directly from remote MCP metadata. Each entry has an alias and a JSON
    function schema. The alias embeds the provider ID and maps to one remote
    tool name; the client itself must already be created by MCPRuntimeService.
    """

    def __init__(self, harness, *, provider_id: str, client, tool_definitions, invocation_guard=None):
        from core.task_harness import TaskHarness

        if not isinstance(harness, TaskHarness):
            raise TypeError("harness must be a TaskHarness.")
        if invocation_guard is not None and not callable(invocation_guard):
            raise TypeError("invocation_guard must be callable when provided.")
        if not isinstance(provider_id, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,63}", provider_id
        ):
            raise MCPTaskToolboxError("mcp_provider_id_invalid")
        from core.mcp_client import MCPHTTPClient

        if type(client) is not MCPHTTPClient:
            raise TypeError("client must be the exact MCPHTTPClient type created by MCPRuntimeService.")
        if not callable(getattr(client, "approver", None)):
            raise TypeError("MCP client must retain its owner policy approver.")
        if not callable(getattr(client, "_execution_audit", None)):
            raise TypeError("MCP client must retain mandatory durable execution auditing.")
        if not callable(getattr(client, "_access_token_provider", None)):
            raise TypeError("MCP client must retain its OAuth token provider.")
        allowed = getattr(client, "allowed_tools", None)
        if not isinstance(allowed, (set, frozenset, tuple, list)):
            raise TypeError("client must expose its policy-derived allowed_tools.")
        if not isinstance(tool_definitions, (tuple, list)) or len(tool_definitions) > 128:
            raise MCPTaskToolboxError("trusted_mcp_tool_definitions_required")

        aliases: dict[str, tuple[str, dict[str, Any]]] = {}
        remote_names = set()
        schemas = []
        for entry in tool_definitions:
            if not isinstance(entry, Mapping) or set(entry) != {"alias", "remote_name", "definition"}:
                raise MCPTaskToolboxError("trusted_mcp_tool_definition_invalid")
            alias, remote_name, definition = (
                entry["alias"], entry["remote_name"], entry["definition"]
            )
            if not isinstance(alias, str) or not _ALIAS.fullmatch(alias):
                raise MCPTaskToolboxError("mcp_tool_alias_invalid")
            if not alias.startswith("mcp." + provider_id + "."):
                raise MCPTaskToolboxError("mcp_tool_provider_alias_mismatch")
            if not isinstance(remote_name, str) or not remote_name or len(remote_name) > 128:
                raise MCPTaskToolboxError("mcp_remote_tool_name_invalid")
            if remote_name not in allowed:
                raise MCPTaskToolboxError("mcp_tool_not_enabled_by_policy")
            if alias in aliases or remote_name in remote_names:
                raise MCPTaskToolboxError("duplicate_mcp_tool_mapping")
            if not isinstance(definition, dict):
                raise MCPTaskToolboxError("trusted_mcp_tool_schema_invalid")
            function = definition.get("function")
            if (not isinstance(function, dict) or function.get("name") != alias
                    or definition.get("type") != "function"):
                raise MCPTaskToolboxError("trusted_mcp_tool_schema_invalid")
            # Schemas are host-reviewed inputs, copied to prevent mutation after registration.
            copied = deepcopy(definition)
            aliases[alias] = (remote_name, copied)
            remote_names.add(remote_name)
            schemas.append(copied)

        task_scoped = harness.filter_tool_definitions(schemas)
        visible = {item["function"]["name"] for item in task_scoped}
        self.harness = harness
        self.provider_id = provider_id
        self._client = client
        self._invocation_guard = invocation_guard
        self._aliases = aliases
        self.available_tool_names = tuple(sorted(visible))
        self._definitions = tuple(
            deepcopy(aliases[name][1]) for name in self.available_tool_names
        )

    def filter_tool_definitions(self, _definitions=None):
        """Return only trusted MCP schemas whose aliases are in task scope."""
        return tuple(deepcopy(item) for item in self._definitions)

    @staticmethod
    def format_results(results: tuple[StructuredToolResult, ...]) -> str:
        """Use the same bounded untrusted-evidence envelope as local tools."""
        from core.structured_tool_protocol import StructuredToolProtocol

        return StructuredToolProtocol.format_results(results)

    def dispatch(self, response: str) -> tuple[StructuredToolResult, ...]:
        """Validate the whole proposal before invoking any remote side effect."""
        calls = parse_tool_calls(response)
        selected = []
        for call in calls:
            if call.name not in self.harness.tool_scope:
                raise MCPTaskToolboxError("tool_call_outside_task_scope")
            mapping = self._aliases.get(call.name)
            if mapping is None or call.name not in self.available_tool_names:
                raise MCPTaskToolboxError("mcp_tool_not_registered_for_task")
            selected.append((call, mapping[0]))

        results = []
        for call, remote_name in selected:
            # This host-owned fence is evaluated immediately before every remote
            # side effect. It complements, and never replaces, MCP owner policy.
            if self._invocation_guard is not None:
                try:
                    permitted = self._invocation_guard() is True
                except Exception:
                    permitted = False
                if not permitted:
                    raise MCPTaskToolboxError("task_invocation_fenced")
            try:
                result = self._client.call_tool(remote_name, dict(call.arguments))
                encoded = json.dumps(
                    result, ensure_ascii=False, separators=(",", ":"), allow_nan=False
                )
                if len(encoded.encode("utf-8")) > _MAX_RESULT_BYTES:
                    output = json.dumps({"error": "mcp_result_exceeds_toolbox_limit"})
                else:
                    output = encoded
            except Exception as exc:
                # Do not return provider exception text, credentials, or transport details.
                output = json.dumps({
                    "error": "mcp_tool_call_failed",
                    "error_type": type(exc).__name__[:80],
                })
            results.append(StructuredToolResult(call.call_id, call.name, output))
        return tuple(results)

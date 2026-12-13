"""Fail-closed adapter for tools that require live request authorization.

The host supplies authorization and execution callbacks. Authorization runs for
every invocation, against the trusted request context and parsed arguments;
model-provided arguments can never manufacture that context.
"""
from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any

from core.tool_execution_context import ToolExecutionContext


class ContextBoundToolHandler:
    """Adapt a host-authorized operation to GuardedToolRuntime's context API.

    The authorization callback must revalidate all relevant live grants
    (session, actor/owner, conversation, workspace and resource) on each call.
    It must return exactly True to permit execution. Exceptions and every
    other return value deny. The execute callback is never called on denial.
    """

    def __init__(
        self,
        authorize: Callable[[ToolExecutionContext, Mapping[str, Any]], bool],
        execute: Callable[[ToolExecutionContext, Mapping[str, Any]], Any],
        *,
        max_argument_bytes: int = 8_000,
    ) -> None:
        if not callable(authorize) or not callable(execute):
            raise TypeError("authorize and execute must be callable")
        if type(max_argument_bytes) is not int or not 1 <= max_argument_bytes <= 64_000:
            raise ValueError("max_argument_bytes must be an integer from 1 to 64000")
        self._authorize = authorize
        self._execute = execute
        self._max_argument_bytes = max_argument_bytes

    @staticmethod
    def _reject_constant(value: str) -> None:
        raise ValueError("non-standard JSON constant is not permitted")

    @staticmethod
    def _unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON object key")
            result[key] = value
        return result

    @classmethod
    def _freeze(cls, value):
        if isinstance(value, dict):
            return MappingProxyType({
                key: cls._freeze(item) for key, item in value.items()
            })
        if isinstance(value, list):
            return tuple(cls._freeze(item) for item in value)
        return value

    def invoke_with_context(
        self, argument: str, execution_context: ToolExecutionContext
    ) -> str:
        if not isinstance(execution_context, ToolExecutionContext):
            return "A trusted execution context is required for this tool."
        if not isinstance(argument, str) or "\x00" in argument:
            return "Tool argument is invalid."
        try:
            encoded = argument.encode("utf-8")
            if len(encoded) > self._max_argument_bytes:
                return "Tool argument is invalid or too large."
            payload = json.loads(
                argument,
                parse_constant=self._reject_constant,
                object_pairs_hook=self._unique_object,
            )
            if not isinstance(payload, dict):
                return "Tool arguments must be a JSON object."
        except (UnicodeEncodeError, json.JSONDecodeError, ValueError, TypeError):
            return "Tool arguments must be valid bounded JSON."
        # Nested objects and arrays are frozen too, so authorization inputs
        # cannot be changed before the operation callback receives them.
        arguments = self._freeze(payload)
        try:
            permitted = self._authorize(execution_context, arguments)
        except Exception:
            permitted = False
        if permitted is not True:
            return "Tool blocked because its live authorization could not be verified."
        try:
            return str(self._execute(execution_context, arguments))
        except Exception:
            return "The authorized tool operation failed."

    def __call__(self, argument: str) -> str:
        # Deliberately do not provide a legacy invocation path: callers must
        # register this handler as context-required in GuardedToolRuntime.
        return "A trusted execution context is required for this tool."

"""Fail-closed host-side orchestration for bounded code executors.

This service is not a sandbox. It composes an independently isolated executor with
Yuki's trusted grant verifier and host-owned tool dispatcher. Production adapters
must enforce process isolation, hard deadlines, memory/CPU limits and termination.
"""
from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from typing import Callable

from core.code_execution import (
    CodeExecutionContractError,
    CodeExecutionRequest,
    CodeExecutionResult,
    CodeExecutor,
    ExecutionGrant,
    ExecutionGrantVerifier,
)

_MAX_TOOL_ARGUMENT_BYTES = 65_536


class CodeExecutionAuthorizationError(PermissionError):
    """Execution or a tool operation was not authorized by the host."""


class CodeExecutionService:
    """Verify exact grants and mediate every generated-code tool operation."""

    def __init__(
        self,
        executor: CodeExecutor,
        grant_verifier: ExecutionGrantVerifier,
        *,
        max_concurrent_executions: int = 2,
    ) -> None:
        if not callable(getattr(executor, "execute", None)):
            raise TypeError("executor must implement execute")
        if not callable(getattr(grant_verifier, "verify", None)) or not callable(
            getattr(grant_verifier, "authorize_tool_call", None)
        ):
            raise TypeError("grant_verifier must implement verify and authorize_tool_call")
        if type(max_concurrent_executions) is not int or not 1 <= max_concurrent_executions <= 8:
            raise ValueError("max_concurrent_executions must be between 1 and 8")
        self._executor = executor
        self._grant_verifier = grant_verifier
        self._slots = threading.BoundedSemaphore(max_concurrent_executions)

    @staticmethod
    def _cancelled(check: Callable[[], bool]) -> bool:
        try:
            # Only the exact boolean False means "not cancelled". Truthy or
            # missing/non-boolean signal values are malformed and fail closed.
            return check() is not False
        except Exception:
            # A broken cancellation/revocation signal must never authorize work.
            return True

    @staticmethod
    def _canonical_size(value: Mapping[str, object]) -> int:
        if not isinstance(value, Mapping):
            raise CodeExecutionContractError("tool arguments and results must be mappings")
        try:
            payload = dict(value)
            if any(not isinstance(key, str) for key in payload):
                raise CodeExecutionContractError("tool payload keys must be strings")
            encoded = json.dumps(
                payload, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8", errors="strict")
        except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
            raise CodeExecutionContractError("tool payload must be bounded JSON data") from exc
        return len(encoded)

    def execute(
        self,
        request: CodeExecutionRequest,
        grant: ExecutionGrant,
        *,
        dispatch_tool: Callable[[str, Mapping[str, object]], Mapping[str, object]],
        cancellation_requested: Callable[[], bool],
    ) -> CodeExecutionResult:
        request.validate()
        grant.validate_for(request)
        if not callable(dispatch_tool) or not callable(cancellation_requested):
            raise TypeError("dispatch_tool and cancellation_requested must be callable")
        if self._cancelled(cancellation_requested):
            raise CodeExecutionAuthorizationError("execution_cancelled_before_start")
        if not self._slots.acquire(blocking=False):
            raise CodeExecutionContractError("execution_capacity_reached")
        try:
            # This is only an initial cryptographic/control-plane check. The
            # verifier must re-check revocation atomically for every tool effect.
            if self._grant_verifier.verify(grant, request) is not True:
                raise CodeExecutionAuthorizationError("execution_grant_denied")

            state_lock = threading.Lock()
            state = {"calls": 0, "result_bytes": 0}

            def guarded_dispatch(
                tool_name: str, arguments: Mapping[str, object],
            ) -> Mapping[str, object]:
                if not isinstance(tool_name, str) or tool_name not in request.tool_names:
                    raise CodeExecutionAuthorizationError("tool_not_in_execution_manifest")
                argument_bytes = self._canonical_size(arguments)
                if argument_bytes > _MAX_TOOL_ARGUMENT_BYTES:
                    raise CodeExecutionContractError("tool_arguments_exceed_64_kib")
                with state_lock:
                    if state["calls"] >= request.max_tool_calls:
                        raise CodeExecutionContractError("execution_tool_call_limit_reached")
                    state["calls"] += 1

                operation_lock = threading.Lock()
                operation_state = {"called": False, "result": None}

                def operation() -> Mapping[str, object]:
                    with operation_lock:
                        if operation_state["called"]:
                            raise CodeExecutionAuthorizationError("tool_operation_replayed")
                        operation_state["called"] = True
                    if self._cancelled(cancellation_requested):
                        raise CodeExecutionAuthorizationError("execution_cancelled_before_tool_dispatch")
                    result = dispatch_tool(tool_name, dict(arguments))
                    result_bytes = self._canonical_size(result)
                    with state_lock:
                        if state["result_bytes"] + result_bytes > request.max_result_bytes:
                            raise CodeExecutionContractError("execution_tool_result_budget_exceeded")
                        state["result_bytes"] += result_bytes
                    operation_state["result"] = dict(result)
                    return dict(result)

                # The trusted verifier must linearize grant/revocation validation
                # with the operation callback. A pre-check alone is racy.
                authorized_result = self._grant_verifier.authorize_tool_call(
                    grant, request, tool_name=tool_name, operation=operation,
                )
                if not operation_state["called"]:
                    raise CodeExecutionAuthorizationError("grant_verifier_did_not_dispatch_operation")
                if not isinstance(authorized_result, Mapping):
                    raise CodeExecutionContractError("grant_verifier_returned_invalid_tool_result")
                if self._canonical_size(authorized_result) != self._canonical_size(operation_state["result"]):
                    raise CodeExecutionAuthorizationError("grant_verifier_result_mismatch")
                return dict(authorized_result)

            result = self._executor.execute(
                request, grant,
                dispatch_tool=guarded_dispatch,
                cancellation_requested=lambda: self._cancelled(cancellation_requested),
            )
            if not isinstance(result, CodeExecutionResult):
                raise CodeExecutionContractError("executor_returned_invalid_result_type")
            result.validate(request)
            with state_lock:
                actual_calls = state["calls"]
            if result.tool_calls != actual_calls:
                raise CodeExecutionContractError("executor_tool_call_count_mismatch")
            return result
        finally:
            self._slots.release()

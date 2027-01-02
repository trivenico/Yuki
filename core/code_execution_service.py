"""Fail-closed host-side orchestration for bounded code executors.

This service is not a sandbox. It composes an independently isolated executor with
Yuki's trusted grant verifier and host-owned tool dispatcher. Production adapters
must enforce process isolation, hard deadlines, memory/CPU limits and termination.
"""
from __future__ import annotations

import json
import math
import threading
import uuid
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
        audit_store,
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
        if not callable(getattr(audit_store, "append", None)):
            raise TypeError("audit_store must implement durable append")
        self._executor = executor
        self._grant_verifier = grant_verifier
        self._audit_store = audit_store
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
        """Return canonical JSON size after a bounded, non-recursive shape check."""
        if type(value) is not dict:
            raise CodeExecutionContractError("tool arguments and results must be plain dictionaries")

        max_nodes = 8_192
        max_depth = 32
        max_total_text_bytes = 2 * 1_048_576
        max_container_items = 8_192
        stack = [(value, 0)]
        nodes = 0
        payload_bytes = 0
        while stack:
            current, depth = stack.pop()
            nodes += 1
            if nodes > max_nodes or depth > max_depth:
                raise CodeExecutionContractError("tool_payload_structure_exceeds_budget")
            if type(current) is str:
                payload_bytes += len(current.encode("utf-8", errors="strict"))
            elif current is None or type(current) is bool:
                continue
            elif type(current) is int:
                if current.bit_length() > 4_096:
                    raise CodeExecutionContractError("tool_payload_integer_exceeds_budget")
                payload_bytes += (current.bit_length() * 30103 // 100000) + 2
            elif type(current) is float:
                if not math.isfinite(current):
                    raise CodeExecutionContractError("tool_payload_must_be_finite_json")
                payload_bytes += 32
            elif type(current) is list:
                if len(current) > max_container_items:
                    raise CodeExecutionContractError("tool_payload_container_exceeds_budget")
                stack.extend((item, depth + 1) for item in current)
            elif type(current) is dict:
                if len(current) > max_container_items:
                    raise CodeExecutionContractError("tool_payload_container_exceeds_budget")
                for key, item in current.items():
                    if type(key) is not str:
                        raise CodeExecutionContractError("tool_payload_keys_must_be_strings")
                    payload_bytes += len(key.encode("utf-8", errors="strict"))
                    stack.append((item, depth + 1))
            else:
                raise CodeExecutionContractError("tool_payload_must_be_plain_json_data")
            if payload_bytes > max_total_text_bytes:
                raise CodeExecutionContractError("tool_payload_encoded_budget_exceeded")

        try:
            encoded = json.dumps(
                value, sort_keys=True, separators=(",", ":"),
                ensure_ascii=False, allow_nan=False,
            ).encode("utf-8", errors="strict")
        except (TypeError, ValueError, UnicodeError, RecursionError) as exc:
            raise CodeExecutionContractError("tool_payload_must_be_bounded_json_data") from exc
        if len(encoded) > max_total_text_bytes:
            raise CodeExecutionContractError("tool_payload_encoded_budget_exceeded")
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
                    correlation_id = str(uuid.uuid4())
                    audit_payload = {
                        "actor_id": request.actor_id[:200],
                        "task_id": request.task_id[:160],
                        "execution_id": request.execution_id[:160],
                        "tool": tool_name,
                    }
                    # Durable intent precedes the tool effect. If the ledger is
                    # unavailable or full, dispatch is never attempted.
                    self._audit_store.append(
                        correlation_id=correlation_id,
                        event_type="tool_execution",
                        outcome="started",
                        payload=audit_payload,
                    )
                    try:
                        result = dispatch_tool(tool_name, dict(arguments))
                    except Exception:
                        self._audit_store.append(
                            correlation_id=correlation_id,
                            event_type="tool_execution",
                            outcome="failed",
                            payload=audit_payload,
                        )
                        raise
                    # The host operation returned successfully. Record that
                    # fact before validating its untrusted result envelope;
                    # malformed output does not mean the side effect failed.
                    self._audit_store.append(
                        correlation_id=correlation_id,
                        event_type="tool_execution",
                        outcome="completed",
                        payload=audit_payload,
                    )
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

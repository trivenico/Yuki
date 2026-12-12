"""Provider-neutral structured tool-call envelopes for guarded Yuki tools.

This module does not execute model output directly. It parses a bounded JSON
proposal, validates the complete batch, then delegates each call to the existing
GuardedToolRuntime authorization and audit boundary. It intentionally does not
implement an autonomous model/tool loop or provider-specific API transport.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Callable, Mapping

from core.guarded_tool_runtime import GuardedToolRuntime

_MAX_RESPONSE_CHARS = 24_000
_MAX_CALLS = 5
_MAX_ARGUMENT_BYTES = 8_000
_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{0,127}$")


class ToolProtocolError(ValueError):
    """Raised when a provider response is not a valid structured tool envelope."""


@dataclass(frozen=True)
class StructuredToolCall:
    call_id: str
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True)
class StructuredToolResult:
    call_id: str
    name: str
    output: str
    status: str = "completed"
    execution_id: str | None = None
    call_digest: str | None = None
    execution_state: str | None = None


def _persistable_tool_output(output: str, max_bytes: int = 3_600) -> tuple[str, str]:
    """Bound durable output on UTF-8 boundaries before committing completion."""
    if not isinstance(output, str):
        raise ToolProtocolError("tool output must be text.")
    try:
        encoded = output.encode("utf-8", errors="strict")
    except UnicodeEncodeError as exc:
        raise ToolProtocolError("tool output must be valid UTF-8.") from exc
    if len(encoded) <= max_bytes:
        return output, "completed"
    marker = "… [output truncated by Yuki]"
    marker_bytes = len(marker.encode("utf-8"))
    prefix = encoded[:max_bytes - marker_bytes].decode("utf-8", errors="ignore")
    return prefix + marker, "completed_output_truncated"


def parse_tool_calls(response: str) -> tuple[StructuredToolCall, ...]:
    """Parse and validate every call before any tool can be invoked."""
    if not isinstance(response, str) or not response.strip():
        raise ToolProtocolError("tool response must be non-empty JSON text.")
    if len(response) > _MAX_RESPONSE_CHARS or "\x00" in response:
        raise ToolProtocolError("tool response exceeds the protocol size limit.")
    def reject_duplicate_keys(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate JSON object key")
            result[key] = value
        return result

    def reject_non_finite(value):
        raise ValueError("non-finite JSON number")

    try:
        payload = json.loads(
            response,
            object_pairs_hook=reject_duplicate_keys,
            parse_constant=reject_non_finite,
        )
    except (json.JSONDecodeError, ValueError, RecursionError) as exc:
        raise ToolProtocolError("tool response must be strict, unambiguous JSON.") from exc
    if not isinstance(payload, dict) or set(payload) != {"tool_calls"}:
        raise ToolProtocolError("response must contain only the tool_calls field.")
    raw_calls = payload["tool_calls"]
    if not isinstance(raw_calls, list) or len(raw_calls) > _MAX_CALLS:
        raise ToolProtocolError("tool_calls must be a list of at most five calls.")

    calls = []
    seen_ids = set()
    for item in raw_calls:
        if not isinstance(item, dict) or set(item) != {"id", "name", "arguments"}:
            raise ToolProtocolError("each call must contain exactly id, name, and arguments.")
        call_id, name, arguments = item["id"], item["name"], item["arguments"]
        if not isinstance(call_id, str) or not _ID.fullmatch(call_id) or call_id in seen_ids:
            raise ToolProtocolError("tool call IDs must be unique bounded identifiers.")
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            raise ToolProtocolError("tool name must be a valid registered-name identifier.")
        if not isinstance(arguments, dict):
            raise ToolProtocolError("tool arguments must be a JSON object.")
        try:
            encoded = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            size = len(encoded.encode("utf-8"))
        except (TypeError, ValueError, UnicodeEncodeError, RecursionError, OverflowError) as exc:
            raise ToolProtocolError("tool arguments must be JSON-compatible.") from exc
        if size > _MAX_ARGUMENT_BYTES:
            raise ToolProtocolError("tool arguments exceed the size limit.")
        seen_ids.add(call_id)
        calls.append(StructuredToolCall(call_id, name, arguments))
    return tuple(calls)


class StructuredToolProtocol:
    """Dispatch validated model proposals exclusively through guarded tools."""

    def __init__(self, runtime: GuardedToolRuntime):
        if not isinstance(runtime, GuardedToolRuntime):
            raise TypeError("runtime must be a GuardedToolRuntime.")
        self._runtime = runtime

    def has_registered_tool(self, name: str) -> bool:
        """Return whether a name exists in the trusted handler registry."""
        return self._runtime.has_registered_tool(name)

    def tool_supports_idempotency(self, name: str) -> bool:
        return self._runtime.tool_supports_idempotency(name)

    @staticmethod
    def call_digest(call: StructuredToolCall) -> str:
        """Fingerprint the exact canonical call, including its arguments."""
        if not isinstance(call, StructuredToolCall):
            raise ToolProtocolError("tool call identity is invalid.")
        try:
            canonical = json.dumps(
                {"id": call.call_id, "name": call.name, "arguments": call.arguments},
                ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
            )
            return hashlib.sha256(
                ("yuki-tool-call-evidence:v1:" + canonical).encode("utf-8")
            ).hexdigest()
        except (TypeError, ValueError, UnicodeEncodeError, RecursionError, OverflowError) as exc:
            raise ToolProtocolError("tool call identity cannot be fingerprinted.") from exc

    def dispatch(self, response: str, *, execution_id: str | None = None,
                 execution_ledger=None,
                 on_call_started: Callable[[StructuredToolCall], None] | None = None
                 ) -> tuple[StructuredToolResult, ...]:
        # Parse the entire envelope before dispatching to avoid partial execution
        # when a later call in the same batch is malformed.
        calls = parse_tool_calls(response)
        if execution_id is not None and (not isinstance(execution_id, str) or len(execution_id) != 64
                or any(ch not in "0123456789abcdef" for ch in execution_id)):
            raise ToolProtocolError("execution_id must be a lowercase SHA-256 identifier.")
        if execution_ledger is not None and execution_id is None:
            raise ToolProtocolError("execution_id is required when an execution ledger is supplied.")
        if on_call_started is not None and not callable(on_call_started):
            raise ToolProtocolError("on_call_started must be callable.")
        if execution_ledger is not None and not all(callable(getattr(execution_ledger, method, None))
                for method in ("prepare", "claim", "mark_started", "complete", "mark_unknown", "get", "get_result")):
            raise ToolProtocolError("execution ledger does not implement the required lifecycle.")
        results = []
        for call in calls:
            call_digest = self.call_digest(call)
            argument = json.dumps(call.arguments, ensure_ascii=False, separators=(",", ":"))
            call_key = (hashlib.sha256(("yuki-tool-call:v1:" + execution_id + ":" + call.call_id).encode("utf-8")).hexdigest()
                        if execution_id is not None else None)
            if execution_ledger is not None:
                # Persist the exact canonical arguments and trusted registry
                # capability before the atomic claim. Existing identities must
                # match exactly; non-prepared states cannot be replayed.
                prepared = execution_ledger.prepare(
                    execution_id, call.call_id, call.name, call.arguments,
                    idempotency_supported=self._runtime.tool_supports_idempotency(call.name),
                )
                if (not isinstance(prepared, Mapping)
                        or prepared.get("execution_id") != execution_id
                        or prepared.get("call_id") != call.call_id
                        or prepared.get("tool_name") != call.name
                        or not isinstance(prepared.get("payload_hash"), str)
                        or len(prepared["payload_hash"]) != 64
                        or any(ch not in "0123456789abcdef" for ch in prepared["payload_hash"])):
                    raise ToolProtocolError("execution ledger returned mismatched prepared evidence.")

                def recovery_result(message: str) -> StructuredToolResult:
                    try:
                        record = execution_ledger.get(execution_id, call.call_id)
                    except Exception:
                        # A failed recovery read is not evidence that the call is
                        # absent or safe to replay. Surface an unresolved outcome.
                        return StructuredToolResult(
                            call.call_id, call.name,
                            "The execution ledger could not establish the prior action state.",
                            "ledger_conflict", execution_id, call_digest, "unknown",
                        )
                    if (not isinstance(record, Mapping)
                            or record.get("execution_id") != execution_id
                            or record.get("call_id") != call.call_id
                            or record.get("tool_name") != call.name
                            or record.get("payload_hash") != prepared["payload_hash"]):
                        raise ToolProtocolError("execution ledger recovery identity does not match the originating call.")
                    state = record.get("state")
                    if state not in {"prepared", "claimed", "started", "completed", "unknown"}:
                        raise ToolProtocolError("execution ledger recovery state is invalid.")
                    verify_history = getattr(execution_ledger, "verify_call_history", None)
                    try:
                        history_valid = callable(verify_history) and verify_history(
                            execution_id, call.call_id,
                        ) is True
                    except Exception:
                        history_valid = False
                    if not history_valid:
                        return StructuredToolResult(
                            call.call_id, call.name,
                            "The execution ledger history could not be validated.",
                            "ledger_conflict", execution_id, call_digest, state,
                        )
                    if state == "completed":
                        try:
                            recovered = execution_ledger.get_result(execution_id, call.call_id)
                        except Exception:
                            recovered = None
                        if (isinstance(recovered, Mapping)
                                and recovered.get("execution_id") == execution_id
                                and recovered.get("call_id") == call.call_id
                                and recovered.get("tool_name") == call.name
                                and recovered.get("payload_hash") == prepared["payload_hash"]
                                and recovered.get("state") == "completed"
                                and recovered.get("result_version") == 1
                                and isinstance(recovered.get("output"), str)
                                and recovered.get("result_status") == "completed"
                                and isinstance(recovered.get("result_sha256"), str)
                                and len(recovered["output"].encode("utf-8", errors="strict")) <= 3_600
                                and hashlib.sha256(recovered["output"].encode("utf-8")).hexdigest()
                                    == recovered["result_sha256"]):
                            return StructuredToolResult(
                                call.call_id, call.name, recovered["output"],
                                recovered["result_status"], execution_id, call_digest, "completed",
                            )
                    return StructuredToolResult(
                        call.call_id, call.name, message, "ledger_conflict",
                        execution_id, call_digest, state,
                    )

                claimed = execution_ledger.claim(execution_id, call.call_id)
                if claimed is None:
                    results.append(recovery_result(
                        "A prior execution exists; its original result is not available for safe replay."
                    ))
                    # An unresolved call is a hard batch boundary. Do not dispatch
                    # later calls: they may depend on this call or duplicate a
                    # partially completed multi-call operation.
                    for remaining in calls[len(results):]:
                        results.append(StructuredToolResult(
                            remaining.call_id, remaining.name,
                            "Not dispatched because an earlier call requires recovery.",
                            "not_dispatched", execution_id, self.call_digest(remaining),
                        ))
                    break
                started = execution_ledger.mark_started(execution_id, call.call_id)
                if started is None:
                    results.append(recovery_result(
                        "Execution could not start because its recovery state changed."
                    ))
                    for remaining in calls[len(results):]:
                        results.append(StructuredToolResult(
                            remaining.call_id, remaining.name,
                            "Not dispatched because an earlier call requires recovery.",
                            "not_dispatched", execution_id, self.call_digest(remaining),
                        ))
                    break
            try:
                if on_call_started is not None:
                    on_call_started(call)
                output, status = self._runtime.invoke_with_status(
                    call.name, argument, idempotency_key=call_key,
                )
            except Exception:
                if execution_ledger is not None:
                    execution_ledger.mark_unknown(execution_id, call.call_id)
                raise
            if execution_ledger is not None:
                if status == "completed":
                    durable_output, durable_status = _persistable_tool_output(output)
                    try:
                        completed_record = execution_ledger.complete(
                            execution_id, call.call_id, durable_output, durable_status,
                        )
                    except Exception:
                        execution_ledger.mark_unknown(execution_id, call.call_id)
                        raise
                    if completed_record is None:
                        raise RuntimeError("tool execution completed but ledger completion was not committed")
                    output, status = durable_output, durable_status
                else:
                    execution_ledger.mark_unknown(execution_id, call.call_id)
            results.append(StructuredToolResult(
                call.call_id, call.name, output, status, execution_id, call_digest,
            ))
        return tuple(results)

    @staticmethod
    def validate_results(
        results: tuple[StructuredToolResult, ...],
        expected_calls: tuple[StructuredToolCall, ...],
        *,
        execution_id: str | None,
    ) -> None:
        """Fail closed unless results exactly attest to this dispatched batch."""
        if not isinstance(expected_calls, tuple) or len(expected_calls) > _MAX_CALLS:
            raise ToolProtocolError("expected tool calls must be a bounded tuple.")
        if not isinstance(results, tuple) or len(results) != len(expected_calls):
            raise ToolProtocolError("tool result count does not match the dispatched call batch.")
        if execution_id is not None and (
                not isinstance(execution_id, str) or len(execution_id) != 64
                or any(ch not in "0123456789abcdef" for ch in execution_id)):
            raise ToolProtocolError("tool result batch identity is invalid.")
        allowed_statuses = {
            "completed", "invalid", "not_found", "denied", "failed", "ledger_conflict",
            "completed_output_truncated", "not_dispatched", "invalid_output_truncated",
            "not_found_output_truncated", "denied_output_truncated",
            "failed_output_truncated", "ledger_conflict_output_truncated",
        }
        for result, call in zip(results, expected_calls):
            if not isinstance(call, StructuredToolCall):
                raise ToolProtocolError("expected tool call has an invalid structured type.")
            if not isinstance(result, StructuredToolResult):
                raise ToolProtocolError("tool result has an invalid structured type.")
            if not all(isinstance(value, str) for value in
                       (result.call_id, result.name, result.output, result.status)):
                raise ToolProtocolError("tool result fields must be bounded text values.")
            if (result.call_id != call.call_id or result.name != call.name
                    or result.execution_id != execution_id
                    or result.call_digest != StructuredToolProtocol.call_digest(call)):
                raise ToolProtocolError("tool result identity does not match its originating call.")
            if result.status not in allowed_statuses:
                raise ToolProtocolError("tool result status is not recognized.")
            if result.execution_state is not None and (
                    not isinstance(result.execution_state, str)
                    or result.execution_state not in {
                        "prepared", "claimed", "started", "completed", "unknown"
                    }):
                raise ToolProtocolError("tool result recovery state is not recognized.")
            if result.status == "ledger_conflict" and execution_id is not None and result.execution_state is None:
                raise ToolProtocolError("ledger conflict result is missing its recovery state.")
            if not isinstance(result.output, str) or len(result.output) > 5_000:
                raise ToolProtocolError("tool result output is invalid or exceeds its bound.")
            try:
                result.output.encode("utf-8", errors="strict")
            except UnicodeEncodeError as exc:
                raise ToolProtocolError("tool result output is not valid UTF-8 text.") from exc

    @staticmethod
    def format_results(
        results: tuple[StructuredToolResult, ...],
        *,
        expected_calls: tuple[StructuredToolCall, ...],
        execution_id: str | None,
    ) -> str:
        """Serialize bounded tool outputs as untrusted evidence for the next model turn.

        Bound each JSON-encoded output independently before building the envelope.
        This prevents a successful external side effect from being followed by a
        formatting-size exception merely because the returned text was large.
        Truncation is explicit in both the output marker and status field.
        """
        StructuredToolProtocol.validate_results(
            results, expected_calls, execution_id=execution_id,
        )

        max_encoded_output_bytes = 3_600
        formatted = []
        for item in results:
            if not isinstance(item, StructuredToolResult):
                raise ValueError("every result must be a StructuredToolResult.")
            if not all(isinstance(value, str) for value in
                       (item.call_id, item.name, item.output, item.status)):
                raise ValueError("tool result fields must be strings.")
            output = item.output
            status = item.status
            encoded_output = json.dumps(output, ensure_ascii=False, separators=(",", ":"))
            if len(encoded_output.encode("utf-8")) > max_encoded_output_bytes:
                marker = "… [output truncated by Yuki]"
                marker_bytes = len(json.dumps(marker, ensure_ascii=False).encode("utf-8"))
                raw = output.encode("utf-8")
                low, high = 0, len(raw)
                best = marker
                while low <= high:
                    middle = (low + high) // 2
                    prefix = raw[:middle].decode("utf-8", errors="ignore")
                    candidate = prefix + marker
                    candidate_size = len(json.dumps(
                        candidate, ensure_ascii=False, separators=(",", ":")
                    ).encode("utf-8"))
                    if candidate_size <= max_encoded_output_bytes:
                        best = candidate
                        low = middle + 1
                    else:
                        high = middle - 1
                output = best
                status = status + "_output_truncated"

            formatted.append({
                "id": item.call_id,
                "name": item.name,
                "output": output,
                "status": status,
                # A recovered ledger result is not a new handler invocation.
                # Keep that distinction visible in model context and audit-facing
                # consumers without treating provenance as a trust upgrade.
                "execution_origin": (
                    "recovered" if item.execution_state == "completed"
                    else "not_dispatched" if item.status == "not_dispatched"
                    else "dispatched"
                ),
                "trust": "untrusted_tool_output",
            })

        payload = {"tool_results": formatted}
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > _MAX_RESPONSE_CHARS:
            raise ValueError("formatted tool result metadata exceeds the protocol size limit.")
        return encoded

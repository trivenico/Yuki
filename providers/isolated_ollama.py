"""Hard-deadline process boundary for local Ollama provider operations.

The parent owns the inference lease and supervises a fresh spawned child for
one provider operation. A child that blocks or trickles bytes is terminated;
it cannot publish job state or renew leases. Only a small JSON contract crosses
the process boundary.
"""
from __future__ import annotations

import json
import math
import multiprocessing
import time
import threading
from typing import Any

from providers.ollama import OllamaProvider

_MAX_RESULT_BYTES = 2_100_000
_MAX_REQUEST_BYTES = 1_050_000
_MAX_MESSAGES = 128
_MAX_TOOLS = 32
_POLL_INTERVAL_SECONDS = 0.025
_TERMINATE_GRACE_SECONDS = 0.5
_KILL_GRACE_SECONDS = 0.5


class ProviderDeadlineExceeded(TimeoutError):
    """The provider child exceeded its monotonic wall-clock deadline."""


class ProviderCancelled(RuntimeError):
    """Lease loss or owner cancellation stopped the provider child."""


class ProviderProcessError(RuntimeError):
    """The provider child failed or returned an invalid bounded response."""


def _provider_child(send_connection, config: dict[str, Any], operation: str,
                    messages: list[dict[str, str]] | None,
                    tools: list[dict[str, Any]] | None) -> None:
    """Spawn target: construct only the allowlisted Ollama adapter in-child."""
    try:
        provider = OllamaProvider(
            base_url=config["base_url"],
            model=config["model"],
            timeout=config["timeout"],
        )
        if operation == "is_available":
            value = provider.is_available()
            if type(value) is not bool:
                raise TypeError("invalid_availability_result")
        elif operation == "generate_chat":
            value = provider.generate_chat(
                messages=messages or [], tools=tools or [], tool_choice="none"
            )
            if (not isinstance(value, dict)
                    or not isinstance(value.get("text"), str)
                    or len(value["text"].encode("utf-8")) > _MAX_RESULT_BYTES):
                raise ValueError("invalid_provider_result")
        else:
            raise ValueError("unsupported_provider_operation")
        envelope = {"ok": True, "value": value}
    except BaseException:
        # Never send provider exception strings, URLs or request content back.
        envelope = {"ok": False, "error": "provider_operation_failed"}
    try:
        payload = json.dumps(
            envelope, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        if len(payload) > _MAX_RESULT_BYTES:
            payload = b'{"ok":false,"error":"provider_result_too_large"}'
        send_connection.send_bytes(payload)
    except (BrokenPipeError, EOFError, OSError):
        pass
    finally:
        send_connection.close()


def _reject_duplicate_json_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _reject_non_finite_json_constant(value: str):
    raise ValueError("non_finite_json_constant")


_MAX_JSON_NESTING = 128


def _validate_json_nesting(payload: str) -> None:
    """Bound container depth before handing untrusted IPC text to the decoder."""
    depth = 0
    in_string = False
    escaped = False
    for character in payload:
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character in "[{":
            depth += 1
            if depth > _MAX_JSON_NESTING:
                raise ValueError("json_nesting_limit_exceeded")
        elif character in "]}":
            depth -= 1


def _strict_json_loads(payload: str):
    """Decode bounded protocol JSON without duplicate keys or non-finite numbers."""
    if not isinstance(payload, str):
        raise TypeError("protocol_json_must_be_text")
    _validate_json_nesting(payload)
    return json.loads(
        payload,
        object_pairs_hook=_reject_duplicate_json_keys,
        parse_constant=_reject_non_finite_json_constant,
    )


def _validate_provider_envelope(envelope: Any, operation: str, max_result_bytes: int):
    """Validate the exact child response contract before exposing its value."""
    if not isinstance(envelope, dict) or type(envelope.get("ok")) is not bool:
        raise ProviderProcessError("provider_child_returned_invalid_envelope")
    if envelope["ok"] is False:
        if set(envelope) != {"ok", "error"} or envelope["error"] not in {
            "provider_operation_failed", "provider_result_too_large"
        }:
            raise ProviderProcessError("provider_child_returned_invalid_envelope")
        raise ProviderProcessError("provider_operation_failed")
    if set(envelope) != {"ok", "value"}:
        raise ProviderProcessError("provider_child_returned_invalid_envelope")
    value = envelope["value"]
    if operation == "is_available":
        if type(value) is not bool:
            raise ProviderProcessError("provider_child_returned_invalid_value")
        return value
    if operation == "generate_chat":
        if (
            not isinstance(value, dict)
            or set(value) != {"text", "tool_calls", "finish_reason"}
            or not isinstance(value.get("text"), str)
            or not isinstance(value.get("tool_calls"), dict)
            or set(value["tool_calls"]) != {"tool_calls"}
            or not isinstance(value["tool_calls"]["tool_calls"], list)
            or value.get("finish_reason") not in {"stop", "tool_calls"}
        ):
            raise ProviderProcessError("provider_child_returned_invalid_value")
        try:
            text_size = len(value["text"].encode("utf-8"))
        except UnicodeEncodeError:
            raise ProviderProcessError("provider_child_returned_invalid_value") from None
        if text_size > max_result_bytes:
            raise ProviderProcessError("provider_child_returned_oversized_value")
        calls = value["tool_calls"]["tool_calls"]
        if (bool(calls) != (value["finish_reason"] == "tool_calls")):
            raise ProviderProcessError("provider_child_returned_invalid_value")
        try:
            from core.structured_tool_protocol import parse_tool_calls
            parse_tool_calls(json.dumps(
                value["tool_calls"], ensure_ascii=False, separators=(",", ":")
            ))
        except (TypeError, ValueError, UnicodeEncodeError):
            raise ProviderProcessError("provider_child_returned_invalid_tool_calls") from None
        return value
    raise ProviderProcessError("provider_child_returned_invalid_operation")


def _bounded_json_copy(value: Any) -> Any:
    """Detach caller data into a bounded JSON-only child-process contract."""
    try:
        payload = json.dumps(
            value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        raise ValueError("provider_request_must_be_finite_json") from exc
    if len(payload) > _MAX_REQUEST_BYTES:
        raise ValueError("provider_request_exceeds_ipc_limit")
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("provider_request_json_invalid") from exc


class IsolatedOllamaExecutor:
    """Execute readiness/generation in a killable spawned process.

    A single executor serializes its own operations. Fleet-wide admission must
    still be enforced by the host supervisor. Response and IPC sizes are capped;
    this class does not claim an OS-enforced child memory limit.
    """

    def __init__(self, *, max_result_bytes: int = _MAX_RESULT_BYTES):
        if type(max_result_bytes) is not int or not 1 <= max_result_bytes <= _MAX_RESULT_BYTES:
            raise ValueError("invalid_provider_result_limit")
        self.max_result_bytes = max_result_bytes
        self._lock = threading.Lock()
        self._context = multiprocessing.get_context("spawn")

    @staticmethod
    def _stop_process(process) -> None:
        if not process.is_alive():
            process.join(0)
            return
        process.join(0.25)
        if process.is_alive():
            process.terminate()
            process.join(_TERMINATE_GRACE_SECONDS)
        if process.is_alive():
            killer = getattr(process, "kill", None)
            if callable(killer):
                killer()
            else:
                process.terminate()
            process.join(_KILL_GRACE_SECONDS)
        if process.is_alive():
            raise ProviderProcessError("provider_child_would_not_terminate")

    def execute(self, provider: OllamaProvider, operation: str, *,
                deadline_seconds: float,
                messages: list[dict[str, str]] | None = None,
                tools: list[dict[str, Any]] | None = None,
                cancel_event=None):
        if type(provider) is not OllamaProvider:
            raise TypeError("isolated_executor_requires_exact_OllamaProvider")
        if operation not in {"is_available", "generate_chat"}:
            raise ValueError("unsupported_provider_operation")
        if (isinstance(deadline_seconds, bool)
                or not isinstance(deadline_seconds, (int, float))
                or deadline_seconds <= 0
                or deadline_seconds > 180
                or not math.isfinite(deadline_seconds)):
            raise ValueError("invalid_provider_deadline")
        if operation == "generate_chat":
            if (not isinstance(messages, (list, tuple))
                    or not 1 <= len(messages) <= _MAX_MESSAGES):
                raise ValueError("provider_message_count_out_of_range")
            if not isinstance(tools, (list, tuple)) or len(tools) > _MAX_TOOLS:
                raise ValueError("provider_tool_count_out_of_range")
            request = _bounded_json_copy({
                "messages": list(messages),
                "tools": list(tools),
            })
            messages = request["messages"]
            tools = request["tools"]
        else:
            messages = None
            tools = None
        config = {
            "base_url": provider.base_url,
            "model": provider.model,
            "timeout": provider.timeout,
        }
        with self._lock:
            parent_connection, child_connection = self._context.Pipe(duplex=False)
            process = self._context.Process(
                target=_provider_child,
                args=(child_connection, config, operation, messages, tools),
                name="yuki-ollama-provider",
                daemon=True,
            )
            started = time.monotonic()
            process_started = False
            try:
                process.start()
                process_started = True
                child_connection.close()
                deadline = started + float(deadline_seconds)
                payload = None
                while time.monotonic() < deadline:
                    if cancel_event is not None and cancel_event.is_set():
                        raise ProviderCancelled("provider_operation_cancelled")
                    remaining = deadline - time.monotonic()
                    if parent_connection.poll(min(_POLL_INTERVAL_SECONDS, max(0.0, remaining))):
                        try:
                            payload = parent_connection.recv_bytes(self.max_result_bytes)
                        except (EOFError, OSError) as exc:
                            raise ProviderProcessError("provider_child_ipc_failed") from exc
                        break
                    if not process.is_alive():
                        if parent_connection.poll():
                            continue
                        raise ProviderProcessError("provider_child_exited_without_result")
                if cancel_event is not None and cancel_event.is_set():
                    raise ProviderCancelled("provider_operation_cancelled")
                if payload is None or time.monotonic() >= deadline:
                    raise ProviderDeadlineExceeded("provider_wall_clock_deadline_exceeded")
                try:
                    envelope = _strict_json_loads(payload.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
                    raise ProviderProcessError("provider_child_returned_invalid_json") from exc
                return _validate_provider_envelope(
                    envelope, operation, self.max_result_bytes
                )
            except ProviderDeadlineExceeded:
                raise
            finally:
                parent_connection.close()
                child_connection.close()
                try:
                    if process_started:
                        self._stop_process(process)
                finally:
                    # multiprocessing refuses to close a live Process. More
                    # importantly, preserve the explicit reap-failure exception
                    # instead of masking it with Process.close()'s ValueError.
                    if not process_started or not process.is_alive():
                        process.close()

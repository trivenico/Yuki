"""Adapt Yuki provider APIs to the message-based bounded agent loop."""
from __future__ import annotations

from typing import Any, Mapping, Sequence
import inspect
import json


class ProviderAgentAdapter:
    """Present a provider's chat/tool-call API as an AgentExecutionLoop model callable.

    Providers must expose generate_chat(messages, tools, tool_choice). This
    explicit contract avoids lossy transcript flattening and keeps tool
    execution exclusively in StructuredToolProtocol.
    """

    def __init__(self, provider: Any = None, *, usage_tracker=None, provider_lease=None):
        if provider_lease is not None and not callable(provider_lease):
            raise TypeError("provider_lease must be a callable context-manager factory.")
        if provider is None and provider_lease is None:
            raise TypeError("provider or provider_lease is required.")
        if provider is not None and not callable(getattr(provider, "generate_chat", None)):
            raise TypeError("provider must implement generate_chat(messages, tools, tool_choice).")
        if usage_tracker is not None and not callable(getattr(usage_tracker, "record", None)):
            raise TypeError("usage_tracker must provide record().")
        self.provider = provider
        self.provider_lease = provider_lease
        self.usage_tracker = usage_tracker

    def set_usage_tracker(self, usage_tracker) -> None:
        """Attach an explicitly owner-scoped tracker before the loop is used."""
        if usage_tracker is not None and not callable(getattr(usage_tracker, "record", None)):
            raise TypeError("usage_tracker must provide record().")
        self.usage_tracker = usage_tracker

    @property
    def supports_streaming(self) -> bool:
        """Report native streaming support from the currently selected provider."""
        if self.provider_lease is not None:
            with self.provider_lease() as provider:
                return callable(getattr(provider, "generate_chat_stream", None))
        return callable(getattr(self.provider, "generate_chat_stream", None))

    def stream_model(
        self, *, messages: Sequence[Mapping[str, str]],
        tools: Sequence[dict[str, Any]], tool_choice: str = "auto",
        cancellation_requested=None, timeout_seconds=None,
    ):
        """Expose provider streaming through the agent loop's normalized event contract."""
        if self.provider_lease is not None:
            def leased_events():
                with self.provider_lease() as provider:
                    adapter = ProviderAgentAdapter(provider, usage_tracker=self.usage_tracker)
                    yield from adapter.stream_model(
                        messages=messages, tools=tools, tool_choice=tool_choice,
                        cancellation_requested=cancellation_requested,
                        timeout_seconds=timeout_seconds,
                    )
            return leased_events()
        stream = getattr(self.provider, "generate_chat_stream", None)
        if not callable(stream):
            # Provider selection may change after AgentExecutionLoop snapshots
            # supports_streaming. Preserve the current provider lease and the
            # same response validation contract by degrading to one bounded
            # non-streaming request rather than failing the entire Brain turn.
            def non_streaming_events():
                response = self(
                    messages=messages, tools=tools, tool_choice=tool_choice,
                    timeout_seconds=timeout_seconds,
                )
                yield {"type": "response", "response": dict(response)}
            return non_streaming_events()
        # Reuse the same strict, detached input snapshot as non-streaming calls.
        normalized_messages, normalized_tools = self._validate_inputs(messages, tools, tool_choice)
        kwargs = {"messages": normalized_messages, "tools": normalized_tools, "tool_choice": tool_choice}
        if timeout_seconds is not None:
            if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not 0 < timeout_seconds <= 3600:
                raise ValueError("timeout_seconds must be between 0 and 3600 seconds.")
            try:
                parameters = inspect.signature(stream).parameters.values()
                supports_timeout = any(item.name == "timeout_seconds" or item.kind == inspect.Parameter.VAR_KEYWORD for item in parameters)
            except (TypeError, ValueError):
                supports_timeout = False
            if supports_timeout:
                kwargs["timeout_seconds"] = float(timeout_seconds)
        if cancellation_requested is not None:
            try:
                parameters = inspect.signature(stream).parameters.values()
                supports_cancellation = any(
                    item.name == "cancellation_requested" or item.kind == inspect.Parameter.VAR_KEYWORD
                    for item in parameters
                )
            except (TypeError, ValueError):
                supports_cancellation = False
            if supports_cancellation:
                kwargs["cancellation_requested"] = cancellation_requested
        def normalized_events():
            # Acquire only when iteration begins. Closing a never-started
            # generator does not execute its body/finally block, so eager
            # acquisition here would strand an otherwise unobservable stream.
            source = stream(**kwargs)
            try:
                for event in source:
                    if not isinstance(event, Mapping) or event.get("type") != "response":
                        yield event
                        continue
                    if set(event) != {"type", "response"} or not isinstance(event["response"], Mapping):
                        raise ValueError("provider stream terminal response is invalid.")
                    response = event["response"]
                    if set(response) - {"text", "tool_calls", "finish_reason", "usage"}:
                        raise ValueError("provider stream response contains unsupported fields.")
                    usage = response.get("usage")
                    if usage is not None:
                        if (not isinstance(usage, Mapping)
                                or set(usage) != {"input_tokens", "output_tokens"}
                                or any(type(value) is not int or not 0 <= value <= 10_000_000
                                       for value in usage.values())):
                            raise ValueError("provider stream usage metadata is invalid.")
                        if self.usage_tracker is not None:
                            self.usage_tracker.record(
                                provider=type(self.provider).__name__,
                                model=getattr(self.provider, "model", ""),
                                input_tokens=usage["input_tokens"],
                                output_tokens=usage["output_tokens"],
                                estimated=False,
                            )
                    yield {"type": "response", "response": dict(response)}
            except BaseException as stream_error:
                # Closing this normalized generator must also release the raw
                # provider iterator (including a leased HTTP stream).
                close_source = getattr(source, "close", None)
                if callable(close_source):
                    try:
                        close_source()
                    except Exception as cleanup_error:
                        failures = tuple(getattr(stream_error, "yuki_cleanup_failures", ()))
                        try:
                            stream_error.yuki_cleanup_failures = failures + (cleanup_error,)
                        except Exception:
                            pass
                raise
            else:
                close_source = getattr(source, "close", None)
                if callable(close_source):
                    close_source()

        return normalized_events()

    @staticmethod
    def _validate_inputs(messages, tools, tool_choice):
        if not isinstance(messages, (list, tuple)) or not messages or len(messages) > 128:
            raise ValueError("messages must be a non-empty sequence of at most 128 entries.")
        total_chars = 0
        normalized_messages = []
        for message in messages:
            if not isinstance(message, Mapping) or set(message) != {"role", "content"}:
                raise ValueError("each message must contain only role and content.")
            role, content = message["role"], message["content"]
            if not isinstance(role, str) or role not in {"system", "user", "assistant"} or not isinstance(content, str):
                raise ValueError("message role or content is invalid.")
            total_chars += len(content)
            if total_chars > 100_000:
                raise ValueError("message transcript exceeds the character limit.")
            normalized_messages.append({"role": role, "content": content})
        if not isinstance(tools, (list, tuple)) or len(tools) > 32:
            raise ValueError("tools must contain at most 32 definitions.")
        if any(not isinstance(tool, Mapping) for tool in tools):
            raise ValueError("each tool definition must be an object.")
        if not isinstance(tool_choice, str) or tool_choice not in {"auto", "none", "required"}:
            raise ValueError("tool_choice is invalid.")
        try:
            encoded_tools = json.dumps(
                list(tools), ensure_ascii=False, separators=(",", ":"),
                allow_nan=False,
            )
            if len(encoded_tools.encode("utf-8")) > 64_000:
                raise ValueError("serialized tool definitions exceed the 64000-byte limit.")
            normalized_tools = json.loads(encoded_tools)
        except (TypeError, ValueError, RecursionError, OverflowError) as exc:
            if isinstance(exc, ValueError) and str(exc).startswith("serialized tool"):
                raise
            raise ValueError("tool definitions must be bounded strict JSON.") from exc
        return normalized_messages, normalized_tools

    def __call__(
        self, *, messages: Sequence[Mapping[str, str]],
        tools: Sequence[dict[str, Any]], tool_choice: str = "auto",
        timeout_seconds: float | None = None,
    ) -> Mapping[str, Any]:
        if self.provider_lease is not None:
            with self.provider_lease() as provider:
                adapter = ProviderAgentAdapter(provider, usage_tracker=self.usage_tracker)
                return adapter(
                    messages=messages, tools=tools, tool_choice=tool_choice,
                    timeout_seconds=timeout_seconds,
                )
        normalized, normalized_tools = self._validate_inputs(messages, tools, tool_choice)
        kwargs = {"messages": normalized, "tools": normalized_tools, "tool_choice": tool_choice}
        if timeout_seconds is not None:
            if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or not 0 < timeout_seconds <= 3600:
                raise ValueError("timeout_seconds must be between 0 and 3600 seconds.")
            try:
                parameters = inspect.signature(self.provider.generate_chat).parameters.values()
                supports_timeout = any(item.name == "timeout_seconds" or item.kind == inspect.Parameter.VAR_KEYWORD for item in parameters)
            except (TypeError, ValueError):
                supports_timeout = False
            if supports_timeout:
                kwargs["timeout_seconds"] = float(timeout_seconds)
        response = self.provider.generate_chat(**kwargs)
        if not isinstance(response, Mapping) or set(response) - {"text", "tool_calls", "finish_reason", "usage"}:
            raise ValueError("provider returned an unsupported response envelope.")
        text = response.get("text", "")
        calls = response.get("tool_calls", {"tool_calls": []})
        finish_reason = response.get("finish_reason")
        usage = response.get("usage")
        if not isinstance(text, str) or len(text) > 24_000:
            raise ValueError("provider response text is invalid or exceeds the 24000-character limit.")
        try:
            text.encode("utf-8", errors="strict")
        except UnicodeEncodeError as exc:
            raise ValueError("provider response text must be valid UTF-8.") from exc
        if not isinstance(calls, Mapping) or set(calls) != {"tool_calls"}:
            raise ValueError("provider tool-call envelope is invalid.")
        if finish_reason is not None and (
                not isinstance(finish_reason, str) or len(finish_reason) > 64):
            raise ValueError("provider finish_reason is invalid.")
        if usage is not None:
            if not isinstance(usage, Mapping) or set(usage) != {"input_tokens", "output_tokens"}:
                raise ValueError("provider usage metadata is invalid.")
            if any(type(value) is not int or not 0 <= value <= 10_000_000
                   for value in usage.values()):
                raise ValueError("provider usage token counts are invalid.")
        try:
            from core.structured_tool_protocol import parse_tool_calls
            serialized_calls = json.dumps(
                dict(calls), ensure_ascii=False, separators=(",", ":"),
                allow_nan=False,
            )
            parsed_calls = parse_tool_calls(serialized_calls)
        except (TypeError, ValueError, UnicodeEncodeError, RecursionError, OverflowError) as exc:
            raise ValueError("provider returned malformed or oversized tool calls.") from exc
        if tool_choice == "none" and parsed_calls:
            raise ValueError("provider returned tool calls when tool_choice was none.")
        if tool_choice == "required" and not parsed_calls:
            raise ValueError("provider did not return a required tool call.")
        result = {"text": text, "tool_calls": dict(calls),
                  "finish_reason": finish_reason}
        if usage is not None:
            result["usage"] = dict(usage)
            if self.usage_tracker is not None:
                self.usage_tracker.record(
                    provider=type(self.provider).__name__,
                    model=getattr(self.provider, "model", ""),
                    input_tokens=usage["input_tokens"],
                    output_tokens=usage["output_tokens"],
                    estimated=False,
                )
        return result

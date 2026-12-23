"""Adapt Yuki provider APIs to the message-based bounded agent loop."""
from __future__ import annotations

import json
from typing import Any, Mapping, Sequence

from core.structured_tool_protocol import parse_tool_calls


class ProviderAgentAdapter:
    """Present a provider's chat/tool-call API as an AgentExecutionLoop model callable.

    Providers must expose generate_chat(messages, tools, tool_choice). This
    explicit contract avoids lossy transcript flattening and keeps tool
    execution exclusively in StructuredToolProtocol.
    """

    def __init__(self, provider: Any):
        if provider is None or not callable(getattr(provider, "generate_chat", None)):
            raise TypeError("provider must implement generate_chat(messages, tools, tool_choice).")
        self.provider = provider

    def stream_model(
        self, *, messages: Sequence[Mapping[str, str]],
        tools: Sequence[dict[str, Any]], tool_choice: str = "auto",
    ):
        """Expose provider streaming through the agent loop's normalized event contract."""
        stream = getattr(self.provider, "generate_chat_stream", None)
        if not callable(stream):
            raise RuntimeError("configured provider does not support native streaming.")
        # Reuse the same input contract as the non-streaming adapter.
        self._validate_inputs(messages, tools, tool_choice)
        return stream(messages=list(messages), tools=list(tools), tool_choice=tool_choice)

    @staticmethod
    def _validate_inputs(messages, tools, tool_choice):
        if not isinstance(messages, (list, tuple)) or not messages or len(messages) > 128:
            raise ValueError("messages must be a non-empty sequence of at most 128 entries.")
        total_chars = 0
        for message in messages:
            if not isinstance(message, Mapping) or set(message) != {"role", "content"}:
                raise ValueError("each message must contain only role and content.")
            role, content = message["role"], message["content"]
            if not isinstance(role, str) or role not in {"system", "user", "assistant"} or not isinstance(content, str):
                raise ValueError("message role or content is invalid.")
            total_chars += len(content)
            if total_chars > 100_000:
                raise ValueError("message transcript exceeds the character limit.")
        if not isinstance(tools, (list, tuple)) or len(tools) > 32:
            raise ValueError("tools must contain at most 32 definitions.")
        if not isinstance(tool_choice, str) or tool_choice not in {"auto", "none", "required"}:
            raise ValueError("tool_choice is invalid.")

    def __call__(
        self, *, messages: Sequence[Mapping[str, str]],
        tools: Sequence[dict[str, Any]], tool_choice: str = "auto",
    ) -> Mapping[str, Any]:
        self._validate_inputs(messages, tools, tool_choice)
        normalized = [
            {"role": message["role"], "content": message["content"]}
            for message in messages
        ]
        response = self.provider.generate_chat(
            messages=normalized, tools=list(tools), tool_choice=tool_choice,
        )
        if not isinstance(response, Mapping) or set(response) - {"text", "tool_calls", "finish_reason"}:
            raise ValueError("provider returned an unsupported response envelope.")
        text = response.get("text", "")
        calls = response.get("tool_calls", {"tool_calls": []})
        finish_reason = response.get("finish_reason")
        if not isinstance(text, str) or len(text) > 24_000:
            raise ValueError("provider response text is invalid or exceeds the agent limit.")
        if finish_reason is not None and (
            not isinstance(finish_reason, str) or not finish_reason or len(finish_reason) > 64
        ):
            raise ValueError("provider finish_reason is invalid.")
        if not isinstance(calls, Mapping):
            raise ValueError("provider tool-call envelope must be an object.")
        try:
            encoded_calls = json.dumps(
                dict(calls), ensure_ascii=False, separators=(",", ":"),
                allow_nan=False,
            )
            encoded_size = len(encoded_calls.encode("utf-8"))
            if encoded_size > 24_000:
                raise ValueError("provider tool-call envelope exceeds the protocol limit.")
            parse_tool_calls(encoded_calls)
        except (TypeError, UnicodeEncodeError, ValueError) as exc:
            raise ValueError("provider returned an invalid structured tool-call envelope.") from exc
        return {
            "text": text,
            "tool_calls": dict(calls),
            "finish_reason": finish_reason,
        }

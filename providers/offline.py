"""Explicit model-free provider for constrained or disconnected devices.

This provider is intentionally deterministic, not a language model. It lets the
conversation UI, persistence, and local workflow operate without downloading a
model or making network requests. Its limitations are stated in every reply.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Sequence


class OfflineProvider:
    availability_scope = "local_deterministic"

    def close(self) -> None:
        """Satisfy the owned-provider lifecycle; offline mode holds no resources."""
        return None

    def is_available(self) -> bool:
        return True

    def generate(self, prompt: str) -> str:
        if not isinstance(prompt, str) or not prompt.strip():
            return "I'm Yuki in offline mode. Please enter a message."
        if len(prompt) > 20_000:
            raise ValueError("prompt exceeds the offline limit.")
        return self._reply(prompt.strip())

    def generate_chat(
        self, *, messages: Sequence[Mapping[str, str]],
        tools: Sequence[dict[str, Any]], tool_choice: str = "auto",
    ) -> dict[str, Any]:
        if not isinstance(messages, (list, tuple)) or not messages:
            raise ValueError("messages must be a non-empty sequence.")
        if tools:
            raise ValueError("offline mode does not execute or propose tools.")
        if tool_choice not in {"auto", "none"}:
            raise ValueError("offline mode does not support required tool selection.")
        if len(messages) > 128:
            raise ValueError("messages exceeds the item limit.")
        user_messages = []
        total_chars = 0
        for item in messages:
            if not isinstance(item, Mapping) or set(item) != {"role", "content"}:
                raise ValueError("each message must contain only role and content.")
            role, content = item["role"], item["content"]
            if not isinstance(role, str) or role not in {"system", "user", "assistant"} or not isinstance(content, str):
                raise ValueError("message role or content is invalid.")
            total_chars += len(content)
            if total_chars > 20_000:
                raise ValueError("message transcript exceeds the offline limit.")
            if role == "user":
                user_messages.append(content)
        if not user_messages:
            raise ValueError("messages must include a user message.")
        prompt = user_messages[-1]
        return {"text": self._reply(prompt), "tool_calls": {"tool_calls": []},
                "finish_reason": "stop"}

    @staticmethod
    def _reply(prompt: str) -> str:
        normalized = prompt.strip()
        lowered = normalized.casefold()
        if lowered in {"hi", "hello", "hey", "hello yuki", "hi yuki"}:
            response = "Hello! I'm Yuki in deterministic offline mode, ready to help with simple local tasks."
        elif "help" in lowered:
            response = (
                "I can keep this conversation locally, help structure notes and plans, "
                "and guide you through tasks. For complex reasoning, enable a compatible "
                "local model or an explicitly configured remote provider."
            )
        elif "who are you" in lowered or "what are you" in lowered:
            response = (
                "I'm Yuki running in deterministic offline mode. I don't load a language "
                "model or send your messages to a network service in this mode."
            )
        else:
            response = (
                "I've saved your message in this conversation: " + normalized[:1200]
                + ("…" if len(normalized) > 1200 else "")
                + "\n\nI'm currently in deterministic offline mode, not a generative AI model. "
                "I can help preserve context and organize next steps, but switch to a "
                "compatible model provider for open-ended reasoning."
            )
        return response

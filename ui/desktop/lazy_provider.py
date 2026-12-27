"""Lazy, lifecycle-safe desktop provider adapter.

Provider construction is deferred until the first inference operation. Active
calls and streams hold a lease so shutdown cannot close a provider underneath
them. Both native streaming and non-streaming providers use the same adapter.
"""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from threading import Condition, RLock
from typing import Any, Callable


class LazyDesktopProvider:
    """Defer provider startup and coordinate calls with deterministic shutdown."""

    def __init__(
        self,
        config: dict[str, Any],
        provider_factory: Callable[..., Any],
    ) -> None:
        if not isinstance(config, dict):
            raise TypeError("config must be a dictionary.")
        if not callable(provider_factory):
            raise TypeError("provider_factory must be callable.")
        self._config = dict(config)
        self._provider_factory = provider_factory
        self._provider: Any = None
        self._initialization_failed = False
        self._closed = False
        self._closing = False
        self._active_operations = 0
        self._condition = Condition(RLock())

    @property
    def initialized(self) -> bool:
        with self._condition:
            return self._provider is not None

    def _get_provider_locked(self) -> Any:
        if self._closed or self._closing:
            raise RuntimeError("desktop_provider_closed")
        if self._provider is not None:
            return self._provider
        if self._initialization_failed:
            raise RuntimeError("configured_provider_unavailable")
        try:
            provider = self._provider_factory(dict(self._config))
            if provider is None or not callable(getattr(provider, "generate_chat", None)):
                raise TypeError("provider_does_not_support_chat")
        except Exception:
            self._initialization_failed = True
            raise RuntimeError("configured_provider_unavailable") from None
        self._provider = provider
        return provider

    def _begin_operation(self) -> Any:
        with self._condition:
            provider = self._get_provider_locked()
            self._active_operations += 1
            return provider

    def _end_operation(self) -> None:
        with self._condition:
            self._active_operations -= 1
            if self._active_operations == 0:
                self._condition.notify_all()

    def generate_chat(self, *args: Any, **kwargs: Any) -> Any:
        """Support structured provider calls and the legacy desktop transcript API."""
        if kwargs:
            if args:
                raise TypeError("structured chat does not accept mixed arguments.")
            provider = self._begin_operation()
            try:
                return provider.generate_chat(**kwargs)
            finally:
                self._end_operation()

        if len(args) != 2:
            raise TypeError("legacy chat requires system text and messages.")
        system, messages = args
        if not isinstance(system, str) or not isinstance(messages, (list, tuple)):
            raise TypeError("legacy chat input is invalid.")
        transcript = [{"role": "system", "content": system}]
        for item in messages:
            if not isinstance(item, Mapping) or set(item) != {"role", "content"}:
                raise ValueError("legacy chat message is invalid.")
            if not isinstance(item["role"], str) or not isinstance(item["content"], str):
                raise ValueError("legacy chat message is invalid.")
            transcript.append({"role": item["role"], "content": item["content"]})

        provider = self._begin_operation()
        try:
            response = provider.generate_chat(
                messages=transcript, tools=[], tool_choice="none",
            )
            if not isinstance(response, Mapping) or not isinstance(response.get("text"), str):
                raise RuntimeError("configured_provider_returned_invalid_response")
            return response["text"]
        finally:
            self._end_operation()

    def generate_chat_stream(
        self, *, messages: list[dict[str, str]],
        tools: list[dict[str, Any]], tool_choice: str = "auto",
    ) -> Iterator[dict[str, Any]]:
        """Forward native events or emit one response event for non-stream providers."""
        provider = self._begin_operation()
        try:
            stream_factory = getattr(provider, "generate_chat_stream", None)
            if not callable(stream_factory):
                response = provider.generate_chat(
                    messages=messages, tools=tools, tool_choice=tool_choice,
                )
                yield {"type": "response", "response": response}
                return

            events = stream_factory(
                messages=messages, tools=tools, tool_choice=tool_choice,
            )
            if events is None or not callable(getattr(events, "__iter__", None)):
                raise RuntimeError("configured_provider_returned_invalid_stream")
            try:
                yield from events
            finally:
                close_stream = getattr(events, "close", None)
                if callable(close_stream):
                    close_stream()
        finally:
            self._end_operation()

    def close(self) -> None:
        """Block new work, drain active calls/streams, then close exactly once."""
        with self._condition:
            while self._closing:
                self._condition.wait()
            if self._closed:
                return
            self._closing = True
            while self._active_operations:
                self._condition.wait()
            provider = self._provider

        try:
            close_provider = getattr(provider, "close", None)
            if callable(close_provider):
                close_provider()
        except Exception:
            with self._condition:
                self._closing = False
                self._condition.notify_all()
            # Keep the exact provider reachable for lifecycle retry.
            raise

        with self._condition:
            self._provider = None
            self._closed = True
            self._closing = False
            self._condition.notify_all()

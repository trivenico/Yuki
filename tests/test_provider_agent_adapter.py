import unittest

from providers.agent_adapter import ProviderAgentAdapter


class FakeChatProvider:
    def __init__(self, response=None):
        self.response = response or {"text": "hello", "tool_calls": {"tool_calls": []}}
        self.received = None

    def generate_chat(self, *, messages, tools, tool_choice):
        self.received = (messages, tools, tool_choice)
        return self.response


class ProviderAgentAdapterTests(unittest.TestCase):
    def test_forwards_structured_messages_and_tool_definitions(self):
        provider = FakeChatProvider()
        adapter = ProviderAgentAdapter(provider)
        messages = [{"role": "system", "content": "You are Yuki"},
                    {"role": "user", "content": "Hello"}]
        tools = [{"type": "function", "function": {"name": "echo"}}]
        result = adapter(messages=messages, tools=tools, tool_choice="auto")
        self.assertEqual(result["text"], "hello")
        self.assertEqual(provider.received, (messages, tools, "auto"))

    def test_returns_tool_proposals_without_executing_them(self):
        provider = FakeChatProvider({"text": "", "tool_calls": {"tool_calls": [
            {"id": "c1", "name": "echo", "arguments": {"value": "x"}}
        ]}})
        result = ProviderAgentAdapter(provider)(
            messages=[{"role": "user", "content": "do"}], tools=[], tool_choice="auto")
        self.assertEqual(len(result["tool_calls"]["tool_calls"]), 1)

    def test_rejects_invalid_message_roles_and_shapes(self):
        adapter = ProviderAgentAdapter(FakeChatProvider())
        for messages in (
            [], [{"role": "developer", "content": "x"}],
            [{"role": "user", "content": "x", "extra": True}],
            [{"role": "user", "content": 3}],
            [{"role": [], "content": "x"}],
        ):
            with self.subTest(messages=messages), self.assertRaises(ValueError):
                adapter(messages=messages, tools=[])

    def test_rejects_unhashable_tool_choice_as_contract_error(self):
        adapter = ProviderAgentAdapter(FakeChatProvider())
        with self.assertRaisesRegex(ValueError, "tool_choice is invalid"):
            adapter(
                messages=[{"role": "user", "content": "x"}],
                tools=[],
                tool_choice=[],
            )

    def test_enforces_transcript_and_tool_bounds(self):
        adapter = ProviderAgentAdapter(FakeChatProvider())
        with self.assertRaises(ValueError):
            adapter(messages=[{"role": "user", "content": "x" * 100_001}], tools=[])
        with self.assertRaises(ValueError):
            adapter(messages=[{"role": "user", "content": "x"}], tools=[{}] * 33)

    def test_rejects_unsupported_provider_envelopes(self):
        for response in (
            {"text": "x", "tool_calls": {}, "secret": "unexpected"},
            {"text": 3, "tool_calls": {}},
            {"text": "x", "tool_calls": []},
        ):
            with self.subTest(response=response), self.assertRaises(ValueError):
                ProviderAgentAdapter(FakeChatProvider(response))(
                    messages=[{"role": "user", "content": "x"}], tools=[])

    def test_requires_explicit_chat_provider_contract(self):
        with self.assertRaises(TypeError):
            ProviderAgentAdapter(object())



    def test_stream_model_forwards_provider_native_events(self):
        class StreamingProvider(FakeChatProvider):
            def generate_chat_stream(self, *, messages, tools, tool_choice):
                self.received = (messages, tools, tool_choice)
                yield {"type": "text_delta", "text": "Hi"}
                yield {"type": "response", "response": {
                    "text": "Hi", "tool_calls": {"tool_calls": []}
                }}
        provider = StreamingProvider()
        adapter = ProviderAgentAdapter(provider)
        events = list(adapter.stream_model(
            messages=[{"role": "user", "content": "Hello"}], tools=[]
        ))
        self.assertEqual(events[0], {"type": "text_delta", "text": "Hi"})
        self.assertEqual(provider.received[0][0]["content"], "Hello")

    def test_stream_model_rejects_malformed_final_tool_call_envelope(self):
        class StreamingProvider(FakeChatProvider):
            def generate_chat_stream(self, *, messages, tools, tool_choice):
                yield {"type": "response", "response": {
                    "text": "", "tool_calls": {"tool_calls": [{
                        "id": "duplicate", "name": "echo", "arguments": {},
                    }, {
                        "id": "duplicate", "name": "echo", "arguments": {},
                    }]},
                }}
        with self.assertRaisesRegex(ValueError, "invalid structured tool-call"):
            list(ProviderAgentAdapter(StreamingProvider()).stream_model(
                messages=[{"role": "user", "content": "run"}], tools=[]
            ))

    def test_stream_model_rejects_oversized_and_malformed_events(self):
        class StreamingProvider(FakeChatProvider):
            def __init__(self, events):
                super().__init__()
                self.events = events
            def generate_chat_stream(self, *, messages, tools, tool_choice):
                yield from self.events
        invalid_streams = (
            [{"type": "text_delta", "text": "x" * 4097}],
            [{"type": "text_delta", "text": "ok", "extra": True}],
            [{"type": "tool_call", "payload": {}}],
            [{"type": "response", "response": {"text": "ok", "tool_calls": {"tool_calls": []}}},
             {"type": "response", "response": {"text": "ok", "tool_calls": {"tool_calls": []}}}],
        )
        for events in invalid_streams:
            with self.subTest(events=events), self.assertRaises(ValueError):
                list(ProviderAgentAdapter(StreamingProvider(events)).stream_model(
                    messages=[{"role": "user", "content": "run"}], tools=[]
                ))

    def test_closing_adapter_stream_closes_upstream_provider_iterator(self):
        closed = []
        class StreamingProvider(FakeChatProvider):
            def generate_chat_stream(self, *, messages, tools, tool_choice):
                try:
                    yield {"type": "text_delta", "text": "partial"}
                    yield {"type": "text_delta", "text": "unreachable"}
                finally:
                    closed.append(True)
        events = ProviderAgentAdapter(StreamingProvider()).stream_model(
            messages=[{"role": "user", "content": "Hello"}], tools=[]
        )
        self.assertEqual(next(events), {"type": "text_delta", "text": "partial"})
        events.close()
        self.assertEqual(closed, [True])

    def test_stream_model_fails_closed_when_provider_has_no_streaming(self):
        adapter = ProviderAgentAdapter(FakeChatProvider())
        with self.assertRaises(RuntimeError):
            list(adapter.stream_model(
                messages=[{"role": "user", "content": "Hello"}], tools=[]
            ))


    def test_rejects_malformed_structured_tool_calls_before_returning(self):
        invalid_envelopes = (
            {"tool_calls": [{"id": "duplicate", "name": "echo", "arguments": {}},
                            {"id": "duplicate", "name": "echo", "arguments": {}}]},
            {"tool_calls": [{"id": "bad id", "name": "echo", "arguments": {}}]},
            {"tool_calls": [{"id": "call_1", "name": "echo", "arguments": []}]},
            {"tool_calls": [None]},
            {"unexpected": []},
        )
        for envelope in invalid_envelopes:
            with self.subTest(envelope=envelope), self.assertRaises(ValueError):
                ProviderAgentAdapter(FakeChatProvider({
                    "text": "", "tool_calls": envelope,
                }))(
                    messages=[{"role": "user", "content": "run"}], tools=[]
                )

    def test_rejects_provider_text_and_finish_reason_outside_agent_contract(self):
        invalid_responses = (
            {"text": "x" * 24_001, "tool_calls": {"tool_calls": []}},
            {"text": "ok", "tool_calls": {"tool_calls": []}, "finish_reason": 3},
            {"text": "ok", "tool_calls": {"tool_calls": []}, "finish_reason": ""},
        )
        for response in invalid_responses:
            with self.subTest(response=response), self.assertRaises(ValueError):
                ProviderAgentAdapter(FakeChatProvider(response))(
                    messages=[{"role": "user", "content": "run"}], tools=[]
                )

    def test_rejects_non_json_provider_tool_arguments(self):
        response = {
            "text": "",
            "tool_calls": {"tool_calls": [{
                "id": "call_1", "name": "echo", "arguments": {"value": float("nan")},
            }]},
        }
        with self.assertRaises(ValueError):
            ProviderAgentAdapter(FakeChatProvider(response))(
                messages=[{"role": "user", "content": "run"}], tools=[]
            )



    def test_stream_model_supports_lazy_non_streaming_desktop_provider(self):
        from ui.desktop.lazy_provider import LazyDesktopProvider

        provider = FakeChatProvider({
            "text": "deferred answer",
            "tool_calls": {"tool_calls": []},
        })
        constructions = []
        lazy = LazyDesktopProvider(
            {}, lambda config: constructions.append(True) or provider,
        )
        adapter = ProviderAgentAdapter(lazy)

        self.assertEqual(constructions, [])
        events = list(adapter.stream_model(
            messages=[{"role": "user", "content": "Hello"}], tools=[],
        ))

        self.assertEqual(constructions, [True])
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["type"], "response")
        self.assertEqual(events[0]["response"]["text"], "deferred answer")
        lazy.close()
        self.assertFalse(lazy.initialized)  # The lazy wrapper released its provider reference.

    def test_closing_agent_stream_releases_lazy_provider_lifecycle_lease(self):
        from ui.desktop.lazy_provider import LazyDesktopProvider

        closed = []

        class StreamingProvider(FakeChatProvider):
            def close(self):
                closed.append(True)

            def generate_chat_stream(self, *, messages, tools, tool_choice):
                try:
                    yield {"type": "text_delta", "text": "partial"}
                    yield {"type": "text_delta", "text": "unreachable"}
                finally:
                    closed.append("stream")

        provider = StreamingProvider()
        lazy = LazyDesktopProvider({}, lambda config: provider)
        events = ProviderAgentAdapter(lazy).stream_model(
            messages=[{"role": "user", "content": "Hello"}], tools=[],
        )

        self.assertEqual(next(events), {"type": "text_delta", "text": "partial"})
        events.close()
        lazy.close()

        self.assertEqual(closed, ["stream", True])


if __name__ == "__main__":
    unittest.main()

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
            messages=[{"role": "user", "content": "do"}],
            tools=[{"type": "function", "function": {"name": "echo", "parameters": {"type": "object"}}}],
            tool_choice="auto")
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

    def test_enforces_transcript_and_tool_bounds(self):
        adapter = ProviderAgentAdapter(FakeChatProvider())
        with self.assertRaises(ValueError):
            adapter(messages=[{"role": "user", "content": "x" * 100_001}], tools=[])
        with self.assertRaises(ValueError):
            adapter(messages=[{"role": "user", "content": "x"}], tools=[{}] * 33)

    def test_provider_receives_detached_message_and_tool_snapshots(self):
        class MutatingProvider(FakeChatProvider):
            def generate_chat(self, *, messages, tools, tool_choice):
                messages[0]["content"] = "mutated"
                tools[0]["function"]["name"] = "mutated"
                return {"text": "ok", "tool_calls": {"tool_calls": []}}

        messages = [{"role": "system", "content": "policy"}]
        tools = [{"type": "function", "function": {"name": "safe"}}]
        ProviderAgentAdapter(MutatingProvider())(
            messages=messages, tools=tools, tool_choice="auto",
        )
        self.assertEqual(messages[0]["content"], "policy")
        self.assertEqual(tools[0]["function"]["name"], "safe")

    def test_rejects_non_json_and_oversized_tool_definitions(self):
        adapter = ProviderAgentAdapter(FakeChatProvider())
        for tools in (
            [{"value": float("nan")}],
            [{"value": object()}],
            [{"value": "x" * 64_001}],
        ):
            with self.subTest(tools=tools), self.assertRaises(ValueError):
                adapter(
                    messages=[{"role": "user", "content": "x"}],
                    tools=tools,
                )

    def test_rejects_unhashable_tool_choice(self):
        adapter = ProviderAgentAdapter(FakeChatProvider())
        with self.assertRaises(ValueError):
            adapter(
                messages=[{"role": "user", "content": "x"}],
                tools=[], tool_choice=[],
            )

    def test_rejects_unsupported_provider_envelopes(self):
        for response in (
            {"text": "x", "tool_calls": {}, "secret": "unexpected"},
            {"text": 3, "tool_calls": {}},
            {"text": "x", "tool_calls": []},
        ):
            with self.subTest(response=response), self.assertRaises(ValueError):
                ProviderAgentAdapter(FakeChatProvider(response))(
                    messages=[{"role": "user", "content": "x"}], tools=[])

    def test_rejects_malformed_tool_call_envelopes_at_provider_boundary(self):
        malformed = (
            {"tool_calls": [{"id": "bad id", "name": "echo", "arguments": {}}]},
            {"tool_calls": [{"id": "c1", "name": "echo", "arguments": {"x": float("nan")}}]},
            {"tool_calls": [{"id": "c1", "name": "echo", "arguments": {}},
                            {"id": "c1", "name": "echo", "arguments": {}}]},
            {"tool_calls": [], "unexpected": True},
        )
        for calls in malformed:
            with self.subTest(calls=calls), self.assertRaises(ValueError):
                ProviderAgentAdapter(FakeChatProvider({
                    "text": "ok", "tool_calls": calls,
                }))(
                    messages=[{"role": "user", "content": "x"}],
                    tools=[], tool_choice="auto",
                )

    def test_bounds_provider_text_and_enforces_tool_choice(self):
        for response in (
            {"text": "x" * 24_001, "tool_calls": {"tool_calls": []}},
            {"text": "ok", "tool_calls": {"tool_calls": [{"id": "c1", "name": "echo", "arguments": {}}]}},
            {"text": "ok", "tool_calls": {"tool_calls": []}, "finish_reason": []},
        ):
            with self.subTest(response=response), self.assertRaises(ValueError):
                ProviderAgentAdapter(FakeChatProvider(response))(
                    messages=[{"role": "user", "content": "x"}],
                    tools=[], tool_choice="none" if response.get("tool_calls", {}).get("tool_calls") else "auto",
                )
        with self.assertRaises(ValueError):
            ProviderAgentAdapter(FakeChatProvider({
                "text": "ok", "tool_calls": {"tool_calls": []},
            }))(
                messages=[{"role": "user", "content": "x"}],
                tools=[], tool_choice="required",
            )

    def test_records_only_provider_reported_exact_usage(self):
        class Tracker:
            def __init__(self): self.events = []
            def record(self, **kwargs): self.events.append(kwargs)
        provider = FakeChatProvider({
            "text": "ok", "tool_calls": {"tool_calls": []},
            "usage": {"input_tokens": 12, "output_tokens": 7},
        })
        tracker = Tracker()
        result = ProviderAgentAdapter(provider, usage_tracker=tracker)(
            messages=[{"role": "user", "content": "hello"}], tools=[])
        self.assertEqual(result["usage"], {"input_tokens": 12, "output_tokens": 7})
        self.assertEqual(len(tracker.events), 1)
        self.assertFalse(tracker.events[0]["estimated"])
        self.assertEqual(tracker.events[0]["input_tokens"], 12)

    def test_rejects_malformed_usage_metadata_without_recording(self):
        class Tracker:
            def __init__(self): self.events = []
            def record(self, **kwargs): self.events.append(kwargs)
        for usage in (
            {"input_tokens": True, "output_tokens": 1},
            {"input_tokens": -1, "output_tokens": 1},
            {"input_tokens": 1, "output_tokens": 1, "cost": 2},
        ):
            tracker = Tracker()
            provider = FakeChatProvider({
                "text": "ok", "tool_calls": {"tool_calls": []}, "usage": usage,
            })
            with self.subTest(usage=usage), self.assertRaises(ValueError):
                ProviderAgentAdapter(provider, usage_tracker=tracker)(
                    messages=[{"role": "user", "content": "hello"}], tools=[])
            self.assertEqual(tracker.events, [])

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
        self.assertTrue(adapter.supports_streaming)
        events = list(adapter.stream_model(
            messages=[{"role": "user", "content": "Hello"}], tools=[]
        ))
        self.assertEqual(events[0], {"type": "text_delta", "text": "Hi"})
        self.assertEqual(provider.received[0][0]["content"], "Hello")

    def test_stream_model_records_provider_reported_terminal_usage(self):
        class Tracker:
            def __init__(self): self.events = []
            def record(self, **kwargs): self.events.append(kwargs)
        class StreamingProvider(FakeChatProvider):
            def generate_chat_stream(self, *, messages, tools, tool_choice):
                yield {"type": "text_delta", "text": "Hi"}
                yield {"type": "response", "response": {
                    "text": "Hi", "tool_calls": {"tool_calls": []},
                    "usage": {"input_tokens": 21, "output_tokens": 4},
                }}
        tracker = Tracker()
        provider = StreamingProvider()
        events = list(ProviderAgentAdapter(provider, usage_tracker=tracker).stream_model(
            messages=[{"role": "user", "content": "Hello"}], tools=[]
        ))
        self.assertEqual(events[-1]["response"]["usage"], {
            "input_tokens": 21, "output_tokens": 4,
        })
        self.assertEqual(len(tracker.events), 1)
        self.assertEqual(tracker.events[0]["input_tokens"], 21)
        self.assertFalse(tracker.events[0]["estimated"])

    def test_stream_model_rejects_malformed_terminal_usage(self):
        class StreamingProvider(FakeChatProvider):
            def generate_chat_stream(self, *, messages, tools, tool_choice):
                yield {"type": "response", "response": {
                    "text": "Hi", "tool_calls": {"tool_calls": []},
                    "usage": {"input_tokens": True, "output_tokens": 4},
                }}
        with self.assertRaises(ValueError):
            list(ProviderAgentAdapter(StreamingProvider()).stream_model(
                messages=[{"role": "user", "content": "Hello"}], tools=[]
            ))

    def test_stream_model_forwards_cooperative_cancellation_callback(self):
        class StreamingProvider(FakeChatProvider):
            def generate_chat_stream(self, *, messages, tools, tool_choice, cancellation_requested=None):
                self.cancel_callback = cancellation_requested
                if cancellation_requested is not None and cancellation_requested():
                    return
                yield {"type": "text_delta", "text": "Hi"}
        provider = StreamingProvider()
        adapter = ProviderAgentAdapter(provider)
        cancelled = {"value": False}
        events = list(adapter.stream_model(
            messages=[{"role": "user", "content": "Hello"}], tools=[],
            cancellation_requested=lambda: cancelled["value"],
        ))
        self.assertEqual(len(events), 1)
        self.assertTrue(callable(provider.cancel_callback))
        cancelled["value"] = True
        self.assertTrue(provider.cancel_callback())

    def test_timeout_budget_is_forwarded_to_provider_when_supported(self):
        class TimedProvider:
            def __init__(self): self.timeout = None
            def generate_chat(self, *, messages, tools, tool_choice, timeout_seconds=None):
                self.timeout = timeout_seconds
                return {"text": "ok", "tool_calls": {"tool_calls": []}}
        provider = TimedProvider()
        result = ProviderAgentAdapter(provider)(
            messages=[{"role": "user", "content": "hello"}], tools=[], timeout_seconds=2.5)
        self.assertEqual(result["text"], "ok")
        self.assertEqual(provider.timeout, 2.5)

    def test_stream_model_falls_back_when_provider_has_no_streaming(self):
        provider = FakeChatProvider({
            "text": "bounded fallback",
            "tool_calls": {"tool_calls": []},
        })
        adapter = ProviderAgentAdapter(provider)
        self.assertFalse(adapter.supports_streaming)
        events = list(adapter.stream_model(
            messages=[{"role": "user", "content": "Hello"}], tools=[]
        ))
        self.assertEqual(events, [{
            "type": "response",
            "response": {
                "text": "bounded fallback",
                "tool_calls": {"tool_calls": []},
            },
        }])

    def test_provider_switch_from_streaming_to_non_streaming_preserves_brain_turn(self):
        from contextlib import contextmanager

        class StreamingProvider(FakeChatProvider):
            def generate_chat_stream(self, *, messages, tools, tool_choice):
                yield {"type": "text_delta", "text": "old provider"}
                yield {"type": "response", "response": {
                    "text": "old provider",
                    "tool_calls": {"tool_calls": []},
                }}

        streaming = StreamingProvider()
        replacement = FakeChatProvider({
            "text": "replacement provider response",
            "tool_calls": {"tool_calls": []},
        })
        providers = [streaming, replacement]

        @contextmanager
        def provider_lease():
            yield providers.pop(0)

        adapter = ProviderAgentAdapter(provider_lease=provider_lease)
        # The loop's construction-time capability check sees the first provider.
        self.assertTrue(adapter.supports_streaming)
        # A provider switch occurs before the actual stream request acquires its lease.
        events = list(adapter.stream_model(
            messages=[{"role": "user", "content": "Hello"}], tools=[]
        ))
        self.assertEqual(events, [{
            "type": "response",
            "response": {
                "text": "replacement provider response",
                "tool_calls": {"tool_calls": []},
            },
        }])


    def test_closing_or_rejecting_normalized_stream_closes_provider_iterator(self):
        class StreamingProvider(FakeChatProvider):
            def __init__(self, malformed=False):
                super().__init__()
                self.closed = False
                self.malformed = malformed

            def generate_chat_stream(self, *, messages, tools, tool_choice):
                try:
                    yield {"type": "text_delta", "text": "partial"}
                    if self.malformed:
                        yield {"type": "response", "unexpected": True}
                    else:
                        yield {"type": "text_delta", "text": "more"}
                finally:
                    self.closed = True

        provider = StreamingProvider()
        events = ProviderAgentAdapter(provider).stream_model(
            messages=[{"role": "user", "content": "Hello"}], tools=[]
        )
        self.assertEqual(next(events), {"type": "text_delta", "text": "partial"})
        events.close()
        self.assertTrue(provider.closed)

        malformed_provider = StreamingProvider(malformed=True)
        with self.assertRaisesRegex(ValueError, "terminal response"):
            list(ProviderAgentAdapter(malformed_provider).stream_model(
                messages=[{"role": "user", "content": "Hello"}], tools=[]
            ))
        self.assertTrue(malformed_provider.closed)


    def test_closing_unstarted_normalized_stream_does_not_acquire_provider_stream(self):
        class StreamingProvider(FakeChatProvider):
            def __init__(self):
                super().__init__()
                self.open_calls = 0
            def generate_chat_stream(self, *, messages, tools, tool_choice):
                self.open_calls += 1
                yield {"type": "text_delta", "text": "unused"}

        provider = StreamingProvider()
        events = ProviderAgentAdapter(provider).stream_model(
            messages=[{"role": "user", "content": "Hello"}], tools=[]
        )
        events.close()
        self.assertEqual(provider.open_calls, 0)

if __name__ == "__main__":
    unittest.main()

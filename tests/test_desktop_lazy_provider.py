import threading
import time
import unittest

from ui.desktop.lazy_provider import LazyDesktopProvider


class FakeProvider:
    def __init__(self):
        self.calls = []
        self.closed = 0

    def generate_chat(self, *, messages, tools, tool_choice):
        self.calls.append((messages, tools, tool_choice))
        return {"text": "answer", "tool_calls": {"tool_calls": []}}

    def close(self):
        self.closed += 1


class LazyDesktopProviderTests(unittest.TestCase):
    def test_construction_is_deferred_and_structured_contract_is_preserved(self):
        provider = FakeProvider()
        calls = []
        adapter = LazyDesktopProvider({}, lambda config: calls.append(config) or provider)
        self.assertFalse(adapter.initialized)
        result = adapter.generate_chat(
            messages=[{"role": "user", "content": "hello"}],
            tools=[], tool_choice="none",
        )
        self.assertEqual(result["text"], "answer")
        self.assertEqual(len(calls), 1)
        self.assertEqual(provider.calls[0][1:], ([], "none"))

    def test_legacy_contract_is_adapted_without_tools(self):
        provider = FakeProvider()
        adapter = LazyDesktopProvider({}, lambda config: provider)
        answer = adapter.generate_chat("You are Yuki.", [{"role": "user", "content": "hello"}])
        self.assertEqual(answer, "answer")
        messages, tools, choice = provider.calls[0]
        self.assertEqual(messages[0], {"role": "system", "content": "You are Yuki."})
        self.assertEqual(tools, [])
        self.assertEqual(choice, "none")

    def test_invalid_legacy_request_does_not_initialize_provider(self):
        calls = []
        adapter = LazyDesktopProvider({}, lambda config: calls.append(True) or FakeProvider())
        with self.assertRaisesRegex(ValueError, "legacy chat message is invalid"):
            adapter.generate_chat("system", [{"role": "user", "content": "hello", "extra": True}])
        self.assertEqual(calls, [])
        self.assertFalse(adapter.initialized)

    def test_initialization_failure_is_sanitized_and_cached(self):
        calls = []
        def fail(config):
            calls.append(True)
            raise RuntimeError("secret endpoint and credential details")
        adapter = LazyDesktopProvider({}, fail)
        for _ in range(2):
            with self.assertRaisesRegex(RuntimeError, "^configured_provider_unavailable$"):
                adapter.generate_chat(messages=[], tools=[], tool_choice="none")
        self.assertEqual(len(calls), 1)

    def test_concurrent_first_use_initializes_once(self):
        provider = FakeProvider()
        calls = []
        adapter = LazyDesktopProvider({}, lambda config: (calls.append(True), provider)[1])
        failures = []
        def invoke():
            try:
                adapter.generate_chat(messages=[{"role": "user", "content": "x"}],
                                       tools=[], tool_choice="none")
            except Exception as exc:
                failures.append(exc)
        threads = [threading.Thread(target=invoke) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(failures, [])
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(provider.calls), 8)

    def test_close_waits_for_inflight_generation_and_rejects_new_work(self):
        entered = threading.Event()
        release = threading.Event()
        closed = threading.Event()

        class BlockingProvider(FakeProvider):
            def generate_chat(self, **kwargs):
                entered.set()
                self.assert_release = release.wait(2)
                return {"text": "answer"}
            def close(self):
                super().close()
                closed.set()

        provider = BlockingProvider()
        adapter = LazyDesktopProvider({}, lambda config: provider)
        request = threading.Thread(target=lambda: adapter.generate_chat(
            messages=[{"role": "user", "content": "x"}], tools=[], tool_choice="none",
        ))
        request.start()
        self.assertTrue(entered.wait(1))
        shutdown = threading.Thread(target=adapter.close)
        shutdown.start()
        time.sleep(0.05)
        self.assertFalse(closed.is_set())
        with self.assertRaisesRegex(RuntimeError, "desktop_provider_closed"):
            adapter.generate_chat(messages=[], tools=[], tool_choice="none")
        release.set()
        request.join(2)
        shutdown.join(2)
        self.assertFalse(request.is_alive())
        self.assertFalse(shutdown.is_alive())
        self.assertTrue(closed.is_set())
        self.assertEqual(provider.closed, 1)

    def test_streaming_provider_is_forwarded_and_holds_lifecycle_lease(self):
        entered = threading.Event()
        release = threading.Event()

        class StreamingProvider(FakeProvider):
            def generate_chat_stream(self, **kwargs):
                entered.set()
                yield {"type": "text_delta", "text": "hi"}
                release.wait(2)
                yield {"type": "response", "response": {"text": "hi"}}

        provider = StreamingProvider()
        adapter = LazyDesktopProvider({}, lambda config: provider)
        stream = adapter.generate_chat_stream(messages=[{"role": "user", "content": "x"}],
                                              tools=[], tool_choice="none")
        self.assertEqual(next(stream), {"type": "text_delta", "text": "hi"})
        self.assertTrue(entered.is_set())
        shutdown = threading.Thread(target=adapter.close)
        shutdown.start()
        time.sleep(0.05)
        self.assertEqual(provider.closed, 0)
        release.set()
        self.assertEqual(next(stream), {"type": "response", "response": {"text": "hi"}})
        with self.assertRaises(StopIteration):
            next(stream)
        shutdown.join(2)
        self.assertFalse(shutdown.is_alive())
        self.assertEqual(provider.closed, 1)

    def test_non_streaming_provider_gets_compatible_response_event(self):
        provider = FakeProvider()
        adapter = LazyDesktopProvider({}, lambda config: provider)
        events = list(adapter.generate_chat_stream(
            messages=[{"role": "user", "content": "x"}], tools=[], tool_choice="none",
        ))
        self.assertEqual(events, [{
            "type": "response",
            "response": {"text": "answer", "tool_calls": {"tool_calls": []}},
        }])

    def test_failed_provider_close_is_retained_for_lifecycle_retry(self):
        class RetryProvider(FakeProvider):
            def close(self):
                self.closed += 1
                if self.closed == 1:
                    raise OSError("temporary close failure")
        provider = RetryProvider()
        adapter = LazyDesktopProvider({}, lambda config: provider)
        adapter.generate_chat(messages=[{"role": "user", "content": "x"}],
                              tools=[], tool_choice="none")
        with self.assertRaises(OSError):
            adapter.close()
        self.assertTrue(adapter.initialized)
        adapter.close()
        self.assertEqual(provider.closed, 2)
        adapter.close()
        self.assertEqual(provider.closed, 2)

    def test_close_is_idempotent_and_closes_only_initialized_provider(self):
        provider = FakeProvider()
        adapter = LazyDesktopProvider({}, lambda config: provider)
        adapter.close()
        adapter.close()
        self.assertEqual(provider.closed, 0)
        with self.assertRaisesRegex(RuntimeError, "desktop_provider_closed"):
            adapter.generate_chat(messages=[], tools=[], tool_choice="none")


if __name__ == "__main__":
    unittest.main()

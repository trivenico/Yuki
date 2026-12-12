import unittest
from providers.hybrid import HybridProvider
from providers.mock import MockProvider
from providers.ollama import OllamaProvider
from yuki_providers import ProviderManager

class ProviderRegistryRuntimeTests(unittest.TestCase):
    def test_registry_reports_only_factory_supported_integrations(self):
        manager = ProviderManager(environ={})
        entries = {item["name"]: item for item in manager.list_providers()}
        self.assertNotIn("mock", entries)
        self.assertTrue(entries["ollama"]["implemented"])
        self.assertTrue(entries["hybrid"]["implemented"])
        self.assertTrue(entries["openai"]["implemented"])
        self.assertFalse(entries["anthropic"]["implemented"])
        self.assertTrue(entries["gemini"]["implemented"])

    def test_default_openai_adapter_is_constructible_without_credentials(self):
        from providers.openai_compatible import OpenAICompatibleProvider
        adapter = ProviderManager(environ={}).create_selected_adapter()
        self.assertIsInstance(adapter, OpenAICompatibleProvider)
        self.assertFalse(adapter.is_available())

    def test_ollama_requires_configuration_and_failed_selection_is_atomic(self):
        manager = ProviderManager(environ={})
        message = manager.select("ollama")
        self.assertIn("Cannot select ollama", message)
        self.assertEqual(manager.current().name, "openai")

    def test_ollama_and_hybrid_use_shared_factory(self):
        manager = ProviderManager({"ollama_model": "test-model"}, environ={})
        self.assertEqual(manager.select("ollama"), "Selected provider: ollama")
        self.assertIsInstance(manager.create_selected_adapter(), OllamaProvider)
        self.assertEqual(manager.select("hybrid"), "Selected provider: hybrid")
        self.assertIsInstance(manager.create_selected_adapter(), HybridProvider)

    def test_selected_openai_provider_exposes_bounded_agent_model(self):
        from providers.agent_adapter import ProviderAgentAdapter
        manager = ProviderManager(environ={"OPENAI_API_KEY": "test-key"})
        model = manager.create_selected_agent_model()
        self.assertIsInstance(model, ProviderAgentAdapter)

    def test_selected_ollama_provider_exposes_bounded_agent_model(self):
        from providers.agent_adapter import ProviderAgentAdapter
        manager = ProviderManager(
            {"provider": "ollama", "ollama_model": "test-model"}, environ={}
        )
        model = manager.create_selected_agent_model()
        self.assertIsInstance(model, ProviderAgentAdapter)

    def test_text_only_hybrid_provider_fails_closed_for_agent_chat(self):
        manager = ProviderManager(
            {"provider": "hybrid", "ollama_model": "test-model"}, environ={}
        )
        with self.assertRaisesRegex(RuntimeError, "does not support structured agent chat"):
            manager.create_selected_agent_model()

    def test_selected_provider_lease_blocks_shutdown_until_invocation_finishes(self):
        import threading
        from yuki_providers import ProviderInfo

        class CloseableProvider:
            def __init__(self):
                self.closed = threading.Event()
            def generate(self, prompt):
                return "ok"
            def is_available(self):
                return True
            def close(self):
                self.closed.set()

        manager = ProviderManager({"provider": "openai"}, environ={})
        provider = CloseableProvider()
        manager.register(
            ProviderInfo("openai", ("test",), True),
            factory=lambda: provider,
        )
        entered = threading.Event()
        release = threading.Event()

        def invoke():
            with manager.lease_selected_adapter() as active:
                self.assertIs(active, provider)
                entered.set()
                release.wait(3)

        worker = threading.Thread(target=invoke)
        worker.start()
        self.assertTrue(entered.wait(2))
        closer = threading.Thread(target=manager.close)
        closer.start()
        self.assertFalse(provider.closed.wait(0.05))
        release.set()
        worker.join(2)
        closer.join(2)
        self.assertFalse(worker.is_alive())
        self.assertFalse(closer.is_alive())
        self.assertTrue(provider.closed.is_set())

    def test_selected_agent_model_holds_lease_until_chat_call_finishes(self):
        import threading
        from yuki_providers import ProviderInfo

        class ChatProvider:
            def __init__(self):
                self.entered = threading.Event()
                self.release = threading.Event()
                self.closed = threading.Event()
            def generate(self, prompt):
                return "ok"
            def is_available(self):
                return True
            def generate_chat(self, **kwargs):
                self.entered.set()
                self.release.wait(3)
                return {"text": "ok", "tool_calls": {"tool_calls": []}}
            def close(self):
                self.closed.set()

        manager = ProviderManager({"provider": "openai"}, environ={})
        provider = ChatProvider()
        manager.register(
            ProviderInfo("openai", ("test",), True),
            factory=lambda: provider,
        )
        model = manager.create_selected_agent_model()
        result = []
        caller = threading.Thread(target=lambda: result.append(model(
            messages=[{"role": "user", "content": "hello"}],
            tools=[], tool_choice="none",
        )))
        caller.start()
        self.assertTrue(provider.entered.wait(2))
        closer = threading.Thread(target=manager.close)
        closer.start()
        self.assertFalse(provider.closed.wait(0.05))
        provider.release.set()
        caller.join(2)
        closer.join(2)
        self.assertFalse(caller.is_alive())
        self.assertFalse(closer.is_alive())
        self.assertEqual(result[0]["text"], "ok")
        self.assertTrue(provider.closed.is_set())

    def test_selected_agent_stream_holds_lease_until_stream_is_consumed(self):
        import threading
        from yuki_providers import ProviderInfo

        class StreamingProvider:
            def __init__(self):
                self.closed = threading.Event()
            def generate(self, prompt):
                return "ok"
            def is_available(self):
                return True
            def generate_chat(self, **kwargs):
                return {"text": "ok", "tool_calls": {"tool_calls": []}}
            def generate_chat_stream(self, **kwargs):
                yield {"type": "token", "text": "hello"}
                yield {"type": "response", "response": {
                    "text": "hello", "tool_calls": {"tool_calls": []},
                }}
            def close(self):
                self.closed.set()

        manager = ProviderManager({"provider": "openai"}, environ={})
        provider = StreamingProvider()
        manager.register(
            ProviderInfo("openai", ("test",), True),
            factory=lambda: provider,
        )
        model = manager.create_selected_agent_model()
        self.assertTrue(model.supports_streaming)
        events = model.stream_model(
            messages=[{"role": "user", "content": "hello"}], tools=[],
        )
        self.assertEqual(next(events)["type"], "token")
        closer = threading.Thread(target=manager.close)
        closer.start()
        self.assertFalse(provider.closed.wait(0.05))
        terminal = next(events)
        self.assertEqual(terminal["type"], "response")
        with self.assertRaises(StopIteration):
            next(events)
        closer.join(2)
        self.assertFalse(closer.is_alive())
        self.assertTrue(provider.closed.is_set())

    def test_provider_selection_waits_for_active_lease_before_retiring_adapter(self):
        import threading
        from yuki_providers import ProviderInfo

        class CloseableProvider:
            def __init__(self):
                self.closed = threading.Event()
            def generate(self, prompt):
                return "ok"
            def is_available(self):
                return True
            def close(self):
                self.closed.set()

        manager = ProviderManager({"provider": "openai"}, environ={})
        original = CloseableProvider()
        replacement = CloseableProvider()
        manager.register(
            ProviderInfo("openai", ("test",), True), factory=lambda: original,
        )
        manager.register(
            ProviderInfo("ollama", ("test",), True), factory=lambda: replacement,
        )
        entered = threading.Event()
        release = threading.Event()
        switched = threading.Event()

        def active_call():
            with manager.lease_selected_adapter() as provider:
                self.assertIs(provider, original)
                entered.set()
                release.wait(3)

        caller = threading.Thread(target=active_call)
        caller.start()
        self.assertTrue(entered.wait(2))

        def switch_provider():
            manager.select("ollama")
            switched.set()

        switcher = threading.Thread(target=switch_provider)
        switcher.start()
        self.assertFalse(switched.wait(0.05))
        self.assertFalse(original.closed.is_set())
        release.set()
        caller.join(2)
        switcher.join(2)
        self.assertFalse(caller.is_alive())
        self.assertFalse(switcher.is_alive())
        self.assertTrue(switched.is_set())
        self.assertEqual(manager.current().name, "ollama")
        self.assertFalse(original.closed.is_set())
        manager.close()
        self.assertTrue(original.closed.is_set())
        self.assertTrue(replacement.closed.is_set())

    def test_routed_provider_lease_closes_ephemeral_adapter(self):
        from yuki_providers import ProviderInfo

        class CloseableProvider:
            def __init__(self):
                self.closed = False
            def generate(self, prompt):
                return "ok"
            def is_available(self):
                return True
            def close(self):
                self.closed = True

        manager = ProviderManager(
            {"provider": "openai", "openai_model": "test-model"},
            environ={"OPENAI_API_KEY": "test-key"},
        )
        provider = CloseableProvider()
        manager.register(
            ProviderInfo("openai", ("test",), True),
            factory=lambda: provider,
        )
        with manager.lease_routed_adapter(
            required=("text",), preference=("openai",), allow_cloud=True,
        ) as active:
            self.assertIs(active, provider)
            self.assertFalse(provider.closed)
        self.assertTrue(provider.closed)

    def test_unimplemented_provider_does_not_change_selection(self):
        manager = ProviderManager(environ={})
        message = manager.select("anthropic")
        self.assertIn("not implemented", message)
        self.assertEqual(manager.current().name, "openai")

    def test_custom_factory_must_return_provider_contract(self):
        manager = ProviderManager(environ={})
        manager.register(type(manager.current())("custom", (), True), factory=lambda: object())
        with self.assertRaisesRegex(TypeError, "generate"):
            manager._build_adapter("custom")

if __name__ == "__main__":
    unittest.main()

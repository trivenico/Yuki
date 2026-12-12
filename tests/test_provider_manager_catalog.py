import unittest
from yuki_providers import ProviderInfo, ProviderManager

class ProviderManagerCatalogTests(unittest.TestCase):
    def test_provider_probe_does_not_change_selected_adapter_and_closes_probe(self):
        class ProbeProvider:
            def __init__(self):
                self.closed = False
            def generate(self, prompt):
                return "ok"
            def is_available(self):
                return True
            def probe(self):
                return True
            def close(self):
                self.closed = True

        created = []
        def factory():
            provider = ProbeProvider()
            created.append(provider)
            return provider

        manager = ProviderManager(config={"provider": "test"})
        manager.register(ProviderInfo("test", (), True), factory=factory)
        self.assertIn("Selected provider: test", manager.select("test"))
        selected = manager.create_selected_adapter()
        self.assertTrue(manager.probe_provider("test"))
        self.assertIs(manager.create_selected_adapter(), selected)
        self.assertEqual(len(created), 2)
        self.assertFalse(selected.closed)
        self.assertTrue(created[1].closed)

    def test_manager_exposes_catalog_without_secrets(self):
        secret = "top-secret-key"
        manager = ProviderManager(config={"provider":"ollama","ollama_model":"qwen3"},
            environ={"YUKI_OLLAMA_MODEL":"qwen3","OPENAI_API_KEY":secret})
        catalog = manager.catalog()
        self.assertTrue(any(item["name"] == "ollama" and item["selected"] for item in catalog))
        self.assertNotIn(secret, repr(catalog))


    def test_close_retry_does_not_repeat_successful_adapter_close(self):
        class CloseAdapter:
            def __init__(self, fail_first=False):
                self.close_calls = 0
                self.fail_first = fail_first
            def generate(self, prompt):
                return "ok"
            def is_available(self):
                return True
            def close(self):
                self.close_calls += 1
                if self.fail_first and self.close_calls == 1:
                    raise RuntimeError("temporary close failure")

        successful = CloseAdapter()
        retryable = CloseAdapter(fail_first=True)
        manager = ProviderManager(config={"provider": "test"})
        manager.register(ProviderInfo("test", (), True), factory=lambda: successful)
        manager._selected_adapter = successful
        manager._retired_adapters.append(retryable)

        with self.assertRaisesRegex(RuntimeError, "shutdown_incomplete"):
            manager.close()
        self.assertEqual(successful.close_calls, 1)
        self.assertEqual(retryable.close_calls, 1)

        manager.close()
        self.assertEqual(successful.close_calls, 1)
        self.assertEqual(retryable.close_calls, 2)


    def test_routed_lease_preserves_handler_error_and_retries_failed_close(self):
        class RoutedProvider:
            def __init__(self):
                self.close_calls = 0
            def generate(self, prompt):
                return "ok"
            def is_available(self):
                return True
            def close(self):
                self.close_calls += 1
                if self.close_calls == 1:
                    raise RuntimeError("temporary close failure")

        provider = RoutedProvider()
        manager = ProviderManager(config={"provider": "ollama"})
        manager.create_routed_adapter = lambda **kwargs: provider
        handler_error = ValueError("specialist handler failed")

        with self.assertRaises(ValueError) as raised:
            with manager.lease_routed_adapter():
                raise handler_error

        self.assertIs(raised.exception, handler_error)
        cleanup_failures = getattr(handler_error, "yuki_cleanup_failures", ())
        self.assertEqual(len(cleanup_failures), 1)
        self.assertIsInstance(cleanup_failures[0], RuntimeError)
        self.assertEqual(provider.close_calls, 1)
        self.assertTrue(any(item is provider for item in manager._retired_adapters))

        manager.close()
        self.assertEqual(provider.close_calls, 2)

    def test_routed_lease_close_failure_is_retained_for_manager_shutdown(self):
        class RoutedProvider:
            def __init__(self):
                self.close_calls = 0
            def generate(self, prompt):
                return "ok"
            def is_available(self):
                return True
            def close(self):
                self.close_calls += 1
                raise RuntimeError("close failed")

        provider = RoutedProvider()
        manager = ProviderManager(config={"provider": "ollama"})
        manager.create_routed_adapter = lambda **kwargs: provider

        with self.assertRaisesRegex(RuntimeError, "close failed"):
            with manager.lease_routed_adapter():
                pass

        self.assertTrue(any(item is provider for item in manager._retired_adapters))
        with self.assertRaisesRegex(RuntimeError, "shutdown_incomplete"):
            manager.close()
        self.assertEqual(provider.close_calls, 2)

    def test_selected_adapter_leases_serialize_unknown_custom_providers(self):
        import threading
        class CustomProvider:
            def generate(self, prompt):
                return "ok"
            def is_available(self):
                return True

        manager = ProviderManager(config={"provider": "custom"})
        manager.register(ProviderInfo("custom", (), True), factory=CustomProvider)
        first_entered = threading.Event()
        release_first = threading.Event()
        second_entered = threading.Event()

        def first():
            with manager.lease_selected_adapter():
                first_entered.set()
                release_first.wait(2)

        def second():
            with manager.lease_selected_adapter():
                second_entered.set()

        one = threading.Thread(target=first)
        two = threading.Thread(target=second)
        one.start()
        self.assertTrue(first_entered.wait(1))
        two.start()
        self.assertFalse(second_entered.wait(0.05))
        release_first.set()
        one.join(1)
        two.join(1)
        self.assertFalse(one.is_alive())
        self.assertFalse(two.is_alive())
        self.assertTrue(second_entered.is_set())
        manager.close()

    def test_waiting_exclusive_lease_prevents_shared_lease_starvation(self):
        import threading
        class ToggleProvider:
            supports_concurrent_calls = True
            def generate(self, prompt):
                return "ok"
            def is_available(self):
                return True

        provider = ToggleProvider()
        manager = ProviderManager(config={"provider": "toggle"})
        manager.register(ProviderInfo("toggle", (), True), factory=lambda: provider)
        first_entered = threading.Event()
        release_first = threading.Event()
        exclusive_entered = threading.Event()
        release_exclusive = threading.Event()
        later_shared_entered = threading.Event()

        def first_shared():
            with manager.lease_selected_adapter():
                first_entered.set()
                release_first.wait(2)

        def exclusive():
            with manager.lease_selected_adapter():
                exclusive_entered.set()
                release_exclusive.wait(2)

        def later_shared():
            with manager.lease_selected_adapter():
                later_shared_entered.set()

        first = threading.Thread(target=first_shared)
        first.start()
        self.assertTrue(first_entered.wait(1))

        provider.supports_concurrent_calls = False
        exclusive_thread = threading.Thread(target=exclusive)
        exclusive_thread.start()
        with manager._condition:
            self.assertTrue(manager._condition.wait_for(
                lambda: manager._waiting_exclusive_selected_leases == 1,
                timeout=1,
            ))

        provider.supports_concurrent_calls = True
        later_thread = threading.Thread(target=later_shared)
        later_thread.start()
        self.assertFalse(later_shared_entered.wait(0.05))

        release_first.set()
        self.assertTrue(exclusive_entered.wait(1))
        self.assertFalse(later_shared_entered.is_set())
        release_exclusive.set()

        first.join(1)
        exclusive_thread.join(1)
        later_thread.join(1)
        self.assertFalse(first.is_alive())
        self.assertFalse(exclusive_thread.is_alive())
        self.assertFalse(later_thread.is_alive())
        self.assertTrue(later_shared_entered.is_set())
        manager.close()

    def test_selected_adapter_leases_allow_declared_concurrent_providers(self):
        import threading
        class ConcurrentProvider:
            supports_concurrent_calls = True
            def generate(self, prompt):
                return "ok"
            def is_available(self):
                return True

        manager = ProviderManager(config={"provider": "concurrent"})
        manager.register(ProviderInfo("concurrent", (), True), factory=ConcurrentProvider)
        first_entered = threading.Event()
        release_first = threading.Event()
        second_entered = threading.Event()

        def first():
            with manager.lease_selected_adapter():
                first_entered.set()
                release_first.wait(2)

        def second():
            with manager.lease_selected_adapter():
                second_entered.set()

        one = threading.Thread(target=first)
        two = threading.Thread(target=second)
        one.start()
        self.assertTrue(first_entered.wait(1))
        two.start()
        try:
            self.assertTrue(second_entered.wait(1))
        finally:
            release_first.set()
            one.join(1)
            two.join(1)
        self.assertFalse(one.is_alive())
        self.assertFalse(two.is_alive())
        manager.close()

    def test_unavailable_routed_adapter_close_failure_is_retained(self):
        from types import SimpleNamespace

        class RoutedProvider:
            def __init__(self):
                self.close_calls = 0
            def generate(self, prompt):
                return "ok"
            def is_available(self):
                return False
            def close(self):
                self.close_calls += 1
                if self.close_calls == 1:
                    raise RuntimeError("temporary route cleanup failure")

        provider = RoutedProvider()
        manager = ProviderManager(config={"provider": "ollama"})
        manager.routing_registry = lambda: SimpleNamespace(route=lambda **kwargs: SimpleNamespace(provider="test"))
        manager._build_adapter = lambda name: provider

        with self.assertRaisesRegex(RuntimeError, "not available") as raised:
            manager.create_routed_adapter()

        self.assertEqual(len(raised.exception.yuki_cleanup_failures), 1)
        self.assertIs(raised.exception.yuki_cleanup_failures[0].__class__, RuntimeError)
        self.assertTrue(any(item is provider for item in manager._retired_adapters))
        manager.close()
        self.assertEqual(provider.close_calls, 2)

    def test_probe_close_failure_is_retained_without_changing_probe_result(self):
        class ProbeProvider:
            def __init__(self):
                self.close_calls = 0
            def generate(self, prompt):
                return "ok"
            def is_available(self):
                return True
            def probe(self):
                return True
            def close(self):
                self.close_calls += 1
                if self.close_calls == 1:
                    raise RuntimeError("temporary probe cleanup failure")

        selected = ProbeProvider()
        probe = ProbeProvider()
        manager = ProviderManager(config={"provider": "test"})
        manager.register(ProviderInfo("test", (), True), factory=lambda: probe)
        manager._selected_adapter = selected

        self.assertTrue(manager.probe_provider("test"))
        self.assertEqual(probe.close_calls, 1)
        self.assertTrue(any(item is probe for item in manager._retired_adapters))
        manager.close()
        self.assertEqual(probe.close_calls, 2)
        self.assertEqual(selected.close_calls, 1)


if __name__ == "__main__":
    unittest.main()

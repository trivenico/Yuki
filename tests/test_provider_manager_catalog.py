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

if __name__ == "__main__":
    unittest.main()

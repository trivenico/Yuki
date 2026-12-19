import json
import tempfile
import unittest
from threading import Event, Thread
from pathlib import Path
from types import SimpleNamespace

from providers.runtime_manager import ProviderRuntimeManager


def _catalog(*, config, environ):
    return [
        {"name": "openai", "label": "OpenAI", "implemented": True, "ready": True,
         "privacy": "cloud_provider", "selected": config.get("provider") == "openai"},
        {"name": "ollama", "label": "Ollama", "implemented": True, "ready": bool(environ.get("YUKI_OLLAMA_MODEL")),
         "privacy": "local_runtime", "selected": config.get("provider") == "ollama"},
        {"name": "anthropic", "label": "Anthropic", "implemented": False, "ready": False,
         "privacy": "cloud_provider", "selected": config.get("provider") == "anthropic"},
    ]


class ProviderRuntimeManagerTests(unittest.TestCase):
    def test_selection_is_persisted_and_reloaded_without_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "provider-selection.json"
            config = {"provider": "openai"}
            adapter = SimpleNamespace(provider="initial")
            env = {"YUKI_OLLAMA_MODEL": "qwen3", "OPENAI_API_KEY": "never-persist"}
            factory = lambda cfg, environ: "provider:" + cfg["provider"]
            manager = ProviderRuntimeManager(
                config, adapter, path, environ=env,
                provider_factory=factory, catalog_factory=_catalog,
            )
            selected = manager.select("ollama")
            self.assertEqual(selected["name"], "ollama")
            self.assertEqual(adapter.provider, "provider:ollama")
            self.assertEqual(config["provider"], "ollama")
            self.assertEqual(json.loads(path.read_text()), {"schema_version": 1, "provider": "ollama"})
            self.assertNotIn("never-persist", path.read_text())
            restored_adapter = SimpleNamespace(provider="initial")
            restored = ProviderRuntimeManager(
                {"provider": "openai"}, restored_adapter, path, environ=env,
                provider_factory=factory, catalog_factory=_catalog,
            )
            self.assertEqual(restored_adapter.provider, "provider:ollama")
            self.assertEqual(restored.config["provider"], "ollama")
            self.assertEqual(restored.catalog()[1]["selected"], True)

    def test_unready_and_unimplemented_providers_are_rejected_without_mutation(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {"provider": "openai"}
            adapter = SimpleNamespace(provider="original")
            manager = ProviderRuntimeManager(
                config, adapter, Path(directory) / "selection.json",
                environ={}, provider_factory=lambda cfg, environ: "new",
                catalog_factory=_catalog,
            )
            for name, error in (("ollama", "provider_not_ready"), ("anthropic", "provider_not_implemented")):
                with self.assertRaisesRegex(ValueError, error):
                    manager.select(name)
            self.assertEqual(adapter.provider, "original")
            self.assertEqual(config["provider"], "openai")
            self.assertFalse((Path(directory) / "selection.json").exists())

    def test_corrupt_persisted_state_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "provider-selection.json"
            path.write_text('{"provider":"ollama","schema_version":99}')
            with self.assertRaisesRegex(RuntimeError, "unsupported schema"):
                ProviderRuntimeManager(
                    {"provider": "openai"}, SimpleNamespace(provider="initial"), path,
                    environ={}, provider_factory=lambda cfg, environ: "new",
                    catalog_factory=_catalog,
                )

    def test_all_manager_created_providers_are_closed_after_multiple_switches(self):
        class Provider:
            def __init__(self, name):
                self.name = name
                self.close_count = 0
            def close(self):
                self.close_count += 1

        with tempfile.TemporaryDirectory() as directory:
            created = []
            def factory(cfg, environ):
                provider = Provider(cfg["provider"])
                created.append(provider)
                return provider

            config = {"provider": "openai"}
            adapter = SimpleNamespace(provider=Provider("external"))
            manager = ProviderRuntimeManager(
                config, adapter, Path(directory) / "selection.json",
                environ={"YUKI_OLLAMA_MODEL": "qwen3"},
                provider_factory=factory, catalog_factory=_catalog,
            )
            manager.select("ollama")
            manager.select("openai")
            manager.close()
            manager.close()
            self.assertEqual([item.close_count for item in created], [1, 1])
            self.assertEqual(adapter.provider, created[-1])

    def test_failed_provider_close_is_retryable_without_reclosing_successes(self):
        class Provider:
            def __init__(self, fail=False):
                self.fail = fail
                self.close_count = 0
            def close(self):
                self.close_count += 1
                if self.fail and self.close_count == 1:
                    raise OSError("temporary close failure")

        with tempfile.TemporaryDirectory() as directory:
            providers = [Provider(), Provider(fail=True)]
            index = iter(providers)
            manager = ProviderRuntimeManager(
                {"provider": "openai"}, SimpleNamespace(provider=Provider()),
                Path(directory) / "selection.json",
                environ={"YUKI_OLLAMA_MODEL": "qwen3"},
                provider_factory=lambda cfg, environ: next(index),
                catalog_factory=_catalog,
            )
            manager.select("ollama")
            manager.select("openai")
            with self.assertRaisesRegex(RuntimeError, "cleanup can be retried"):
                manager.close()
            manager.close()
            self.assertEqual([item.close_count for item in providers], [1, 2])

    def test_provider_switch_waits_for_inflight_probe_and_generation(self):
        entered = Event()
        release = Event()
        switched = Event()
        class BlockingProvider:
            def probe(self):
                entered.set()
                return True
            def generate(self, prompt):
                if not release.wait(timeout=5):
                    raise TimeoutError("test generation timed out")
                return "completed:" + prompt
        class NextProvider:
            def probe(self):
                return True
            def generate(self, prompt):
                return "next:" + prompt

        with tempfile.TemporaryDirectory() as directory:
            manager = ProviderRuntimeManager(
                {"provider": "openai"}, SimpleNamespace(provider=BlockingProvider()),
                Path(directory) / "selection.json",
                environ={"YUKI_OLLAMA_MODEL": "qwen3"},
                provider_factory=lambda cfg, environ: NextProvider(),
                catalog_factory=_catalog,
            )
            selected = manager.create_selected_adapter(allow_cloud=True)
            generation_result = {}
            generation = Thread(
                target=lambda: generation_result.setdefault("value", selected.generate("work"))
            )
            generation.start()
            self.assertTrue(entered.wait(timeout=5))
            switch = Thread(target=lambda: (manager.select("ollama"), switched.set()))
            switch.start()
            self.assertFalse(switched.wait(timeout=0.05))
            release.set()
            generation.join(timeout=5)
            switch.join(timeout=5)
            self.assertFalse(generation.is_alive())
            self.assertFalse(switch.is_alive())
            self.assertEqual(generation_result["value"], "completed:work")
            self.assertTrue(switched.is_set())
            self.assertEqual(selected.generate("work"), "next:work")

    def test_selected_adapter_requires_explicit_cloud_opt_in(self):
        class Provider:
            def probe(self):
                return True
            def generate(self, prompt):
                return "cloud:" + prompt

        with tempfile.TemporaryDirectory() as directory:
            manager = ProviderRuntimeManager(
                {"provider": "openai"}, SimpleNamespace(provider=Provider()),
                Path(directory) / "selection.json", environ={},
                provider_factory=lambda cfg, environ: Provider(),
                catalog_factory=_catalog,
            )
            with self.assertRaisesRegex(LookupError, "explicit opt-in"):
                manager.create_selected_adapter()
            selected = manager.create_selected_adapter(allow_cloud=True)
            self.assertEqual(selected.generate("hello"), "cloud:hello")

    def test_selected_adapter_rechecks_privacy_after_admin_provider_switch(self):
        class Provider:
            def __init__(self, name):
                self.name = name
            def probe(self):
                return True
            def generate(self, prompt):
                return self.name + ":" + prompt

        with tempfile.TemporaryDirectory() as directory:
            config = {"provider": "ollama"}
            adapter = SimpleNamespace(provider=Provider("ollama"))
            manager = ProviderRuntimeManager(
                config, adapter, Path(directory) / "selection.json",
                environ={"YUKI_OLLAMA_MODEL": "qwen3"},
                provider_factory=lambda cfg, environ: Provider(cfg["provider"]),
                catalog_factory=_catalog,
            )
            selected = manager.create_selected_adapter(allow_cloud=False)
            self.assertEqual(selected.generate("local"), "ollama:local")
            manager.select("openai")
            with self.assertRaisesRegex(LookupError, "explicit opt-in"):
                selected.generate("must-not-route")

    def test_close_releases_active_provider_once_and_blocks_selection(self):
        class Provider:
            def __init__(self, name):
                self.name = name
                self.close_count = 0
            def close(self):
                self.close_count += 1

        with tempfile.TemporaryDirectory() as directory:
            original = Provider("original")
            active = Provider("active")
            config = {"provider": "openai"}
            manager = ProviderRuntimeManager(
                config, SimpleNamespace(provider=original),
                Path(directory) / "selection.json",
                environ={"YUKI_OLLAMA_MODEL": "qwen3"},
                provider_factory=lambda cfg, environ: active,
                catalog_factory=_catalog,
            )
            manager.select("ollama")
            manager.close()
            manager.close()
            self.assertEqual(original.close_count, 0)
            self.assertEqual(active.close_count, 1)
            with self.assertRaisesRegex(RuntimeError, "provider_runtime_closed"):
                manager.select("openai")
            with self.assertRaisesRegex(RuntimeError, "provider_runtime_closed"):
                manager.catalog()


    def test_selected_text_adapter_tracks_provider_switches_and_closes(self):
        class Provider:
            def __init__(self, name):
                self.name = name
            def is_available(self):
                return True
            def probe(self):
                return True
            def generate(self, prompt):
                return f"{self.name}:{prompt}"

        with tempfile.TemporaryDirectory() as directory:
            config = {"provider": "openai"}
            adapter = SimpleNamespace(provider=Provider("initial"))
            manager = ProviderRuntimeManager(
                config, adapter, Path(directory) / "selection.json",
                environ={"YUKI_OLLAMA_MODEL": "qwen3"},
                provider_factory=lambda cfg, environ: Provider(cfg["provider"]),
                catalog_factory=_catalog,
            )
            selected = manager.create_selected_adapter(allow_cloud=True)
            self.assertEqual(selected.provider_id, "openai")
            selected.begin_generation_observation()
            self.assertTrue(selected.probe())
            self.assertEqual(selected.generation_provider_id(), "openai")
            selected.begin_generation_observation()
            self.assertTrue(selected.is_available())
            self.assertEqual(selected.generate("hello"), "initial:hello")
            self.assertEqual(selected.generation_provider_id(), "openai")
            manager.select("ollama")
            # The completed generation retains its exact provider attribution
            # even though the administrator has already switched selection.
            self.assertEqual(selected.generation_provider_id(), "openai")
            self.assertEqual(selected.provider_id, "ollama")
            self.assertEqual(selected.generate("hello"), "ollama:hello")
            self.assertEqual(selected.generation_provider_id(), "ollama")
            selected.begin_generation_observation()
            self.assertIsNone(selected.generation_provider_id())
            manager.close()
            self.assertFalse(selected.is_available())
            with self.assertRaisesRegex(RuntimeError, "provider_runtime_closed"):
                selected.generate("hello")


if __name__ == "__main__":
    unittest.main()

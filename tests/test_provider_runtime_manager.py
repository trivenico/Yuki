import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from automation.specialist_worker import build_handlers_from_provider_manager
from providers.runtime_manager import ProviderRuntimeManager
from automation.provider_health import ProviderHealthStore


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

    def test_selected_adapter_resolves_provider_after_explicit_switch(self):
        with tempfile.TemporaryDirectory() as directory:
            config = {"provider": "openai"}
            adapter = SimpleNamespace(provider=SimpleNamespace(name="initial"))
            manager = ProviderRuntimeManager(
                config, adapter, Path(directory) / "selection.json",
                environ={"YUKI_OLLAMA_MODEL": "qwen3"},
                provider_factory=lambda cfg, environ: SimpleNamespace(name=cfg["provider"]),
                catalog_factory=_catalog,
            )
            selected = manager.create_selected_adapter()
            first = selected.resolve_provider()
            manager.select("ollama")
            second = selected.resolve_provider()
            self.assertEqual(first.name, "initial")
            self.assertIs(second, adapter.provider)
            self.assertEqual(second.name, "ollama")

    def test_selected_adapter_satisfies_specialist_handler_contract_across_switches(self):
        class Provider:
            def __init__(self, name):
                self.name = name

            def is_available(self):
                return True

            def generate(self, _prompt):
                return self.name

        with tempfile.TemporaryDirectory() as directory:
            initial = Provider("openai")
            manager = ProviderRuntimeManager(
                {"provider": "openai"},
                SimpleNamespace(provider=initial),
                Path(directory) / "selection.json",
                environ={"YUKI_OLLAMA_MODEL": "qwen3"},
                provider_factory=lambda cfg, environ: Provider(cfg["provider"]),
                catalog_factory=_catalog,
            )
            handlers = build_handlers_from_provider_manager(
                manager, {"research-specialist": "research"},
            )
            handler = handlers["research-specialist"]
            self.assertEqual(handler("first request"), "openai")

            manager.select("ollama")
            self.assertEqual(handler("second request"), "ollama")

            manager.close()
            with self.assertRaisesRegex(RuntimeError, "provider_runtime_closed"):
                handler("after shutdown")

    def test_selected_adapter_health_telemetry_tracks_provider_switches(self):
        class Provider:
            def __init__(self, name):
                self.name = name

            def is_available(self):
                return True

            def generate(self, prompt):
                return f"{self.name}:{prompt}"

            def close(self):
                pass

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            initial = Provider("openai")
            manager = ProviderRuntimeManager(
                {"provider": "openai"},
                SimpleNamespace(provider=initial),
                root / "selection.json",
                environ={"YUKI_OLLAMA_MODEL": "qwen3"},
                provider_factory=lambda cfg, environ: Provider(cfg["provider"]),
                catalog_factory=_catalog,
            )
            health = ProviderHealthStore(str(root / "provider-health.sqlite3"))
            handlers = build_handlers_from_provider_manager(
                manager, {"research-specialist": "research"},
                provider_health_store=health,
                provider_ids={"research-specialist": "configured-default"},
            )
            handler = handlers["research-specialist"]
            first_result = handler("first")
            self.assertTrue(first_result.startswith("openai:"))
            self.assertIn("first", first_result)
            manager.select("ollama")
            second_result = handler("second")
            self.assertTrue(second_result.startswith("ollama:"))
            self.assertIn("second", second_result)
            snapshots = {item["provider_id"]: item for item in health.snapshot()}
            self.assertEqual(snapshots["openai"]["outcome_count"], 1)
            self.assertEqual(snapshots["ollama"]["outcome_count"], 1)
            self.assertTrue(snapshots["openai"]["available"])
            self.assertTrue(snapshots["ollama"]["available"])
            manager.close()

    def test_selected_adapter_probe_failure_retains_pinned_provider_identity(self):
        from threading import Event, Thread

        entered = Event()
        release = Event()
        failures = []
        observed_provider_ids = []

        class BlockingFailureProvider:
            def is_available(self):
                entered.set()
                if not release.wait(timeout=5):
                    raise TimeoutError("test probe timed out")
                raise OSError("probe transport failed")

            def generate(self, _prompt):
                return "unused"

        class NextProvider:
            def is_available(self):
                return True

            def generate(self, _prompt):
                return "next"

        with tempfile.TemporaryDirectory() as directory:
            manager = ProviderRuntimeManager(
                {"provider": "openai"},
                SimpleNamespace(provider=BlockingFailureProvider()),
                Path(directory) / "selection.json",
                environ={"YUKI_OLLAMA_MODEL": "qwen3"},
                provider_factory=lambda cfg, environ: NextProvider(),
                catalog_factory=_catalog,
            )
            selected = manager.create_selected_adapter()

            def probe():
                try:
                    selected.probe()
                except Exception as exc:
                    failures.append(exc)
                finally:
                    observed_provider_ids.append(selected.probed_provider_id())

            thread = Thread(target=probe)
            thread.start()
            self.assertTrue(entered.wait(timeout=2))
            manager.select("ollama")
            release.set()
            thread.join(timeout=2)

            self.assertFalse(thread.is_alive())
            self.assertEqual(len(failures), 1)
            self.assertIsInstance(failures[0], OSError)
            self.assertEqual(observed_provider_ids, ["openai"])
            self.assertEqual(manager.current_selection()[0], "ollama")
            manager.close()

    def test_selected_adapter_rejects_non_boolean_availability_contract(self):
        class Provider:
            def is_available(self):
                return 1

            def generate(self, _prompt):
                return "ok"

        with tempfile.TemporaryDirectory() as directory:
            manager = ProviderRuntimeManager(
                {"provider": "openai"},
                SimpleNamespace(provider=Provider()),
                Path(directory) / "selection.json",
                environ={},
                provider_factory=lambda cfg, environ: Provider(),
                catalog_factory=_catalog,
            )
            selected = manager.create_selected_adapter()
            with self.assertRaisesRegex(
                RuntimeError, "selected_provider_availability_result_invalid"
            ):
                selected.is_available()

    def test_selected_adapter_rejects_non_text_generation_result(self):
        class Provider:
            def is_available(self):
                return True

            def generate(self, _prompt):
                return {"unexpected": "structured output"}

        with tempfile.TemporaryDirectory() as directory:
            manager = ProviderRuntimeManager(
                {"provider": "openai"},
                SimpleNamespace(provider=Provider()),
                Path(directory) / "selection.json",
                environ={},
                provider_factory=lambda cfg, environ: Provider(),
                catalog_factory=_catalog,
            )
            selected = manager.create_selected_adapter()
            with self.assertRaisesRegex(
                RuntimeError, "selected_provider_generation_result_invalid"
            ):
                selected.generate("hello")

    def test_current_selection_returns_provider_and_id_as_one_snapshot(self):
        with tempfile.TemporaryDirectory() as directory:
            initial = object()
            adapter = SimpleNamespace(provider=initial)
            config = {"provider": "openai"}
            manager = ProviderRuntimeManager(
                config, adapter, Path(directory) / "selection.json",
                environ={"YUKI_OLLAMA_MODEL": "qwen3"},
                provider_factory=lambda cfg, environ: (cfg["provider"], object()),
                catalog_factory=_catalog,
            )
            provider_id, provider = manager.current_selection()
            self.assertEqual(provider_id, "openai")
            self.assertIs(provider, initial)
            manager.select("ollama")
            provider_id, provider = manager.current_selection()
            self.assertEqual(provider_id, "ollama")
            self.assertIs(provider, adapter.provider)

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


    def test_manager_closes_owned_providers_once_and_rejects_new_use(self):
        class Provider:
            def __init__(self):
                self.close_count = 0
            def close(self):
                self.close_count += 1

        with tempfile.TemporaryDirectory() as directory:
            created = []
            def factory(cfg, environ):
                provider = Provider()
                created.append(provider)
                return provider
            adapter = SimpleNamespace(provider=Provider())
            manager = ProviderRuntimeManager(
                {"provider": "openai"}, adapter, Path(directory) / "selection.json",
                environ={"YUKI_OLLAMA_MODEL": "qwen3"},
                provider_factory=factory, catalog_factory=_catalog,
            )
            manager.select("ollama")
            manager.select("openai")
            manager.close()
            manager.close()
            self.assertEqual([item.close_count for item in created], [1, 1])
            with self.assertRaisesRegex(RuntimeError, "provider_runtime_closed"):
                manager.current_provider()
            with self.assertRaisesRegex(RuntimeError, "provider_runtime_closed"):
                manager.select("ollama")
            with self.assertRaisesRegex(RuntimeError, "provider_runtime_closed"):
                manager.create_selected_adapter()

    def test_failed_provider_close_can_be_retried_without_reclosing_successes(self):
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
            with self.assertRaisesRegex(RuntimeError, "provider_runtime_closed"):
                manager.current_provider()
            manager.close()
            self.assertEqual([item.close_count for item in providers], [1, 2])


    def test_provider_switch_does_not_block_inflight_generation(self):
        from threading import Event, Thread

        entered = Event()
        release = Event()
        switched = Event()

        class BlockingProvider:
            def generate(self, prompt):
                entered.set()
                if not release.wait(timeout=5):
                    raise TimeoutError("test generation timed out")
                return "completed:" + prompt

        class NextProvider:
            def generate(self, prompt):
                return "next:" + prompt

        with tempfile.TemporaryDirectory() as directory:
            initial = BlockingProvider()
            manager = ProviderRuntimeManager(
                {"provider": "openai"}, SimpleNamespace(provider=initial),
                Path(directory) / "selection.json",
                environ={"YUKI_OLLAMA_MODEL": "qwen3"},
                provider_factory=lambda cfg, environ: NextProvider(),
                catalog_factory=_catalog,
            )
            selected = manager.create_selected_adapter()
            results = []
            generation = Thread(target=lambda: results.append(selected.generate("hello")))
            generation.start()
            self.assertTrue(entered.wait(timeout=2))

            def switch():
                manager.select("ollama")
                switched.set()

            switching = Thread(target=switch)
            switching.start()
            self.assertTrue(switched.wait(timeout=2))
            self.assertEqual(selected.generate("new"), "next:new")
            release.set()
            generation.join(timeout=2)
            switching.join(timeout=2)
            self.assertFalse(generation.is_alive())
            self.assertFalse(switching.is_alive())
            self.assertEqual(results, ["completed:hello"])

    def test_provider_generations_run_concurrently(self):
        from threading import Barrier, Thread

        barrier = Barrier(2, timeout=3)

        class ConcurrentProvider:
            def generate(self, prompt):
                barrier.wait()
                return "done:" + prompt

        with tempfile.TemporaryDirectory() as directory:
            manager = ProviderRuntimeManager(
                {"provider": "openai"},
                SimpleNamespace(provider=ConcurrentProvider()),
                Path(directory) / "selection.json",
                environ={},
                provider_factory=lambda cfg, environ: ConcurrentProvider(),
                catalog_factory=_catalog,
            )
            selected = manager.create_selected_adapter()
            results = []
            threads = [
                Thread(target=lambda value=value: results.append(selected.generate(value)))
                for value in ("one", "two")
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=4)
            self.assertTrue(all(not thread.is_alive() for thread in threads))
            self.assertCountEqual(results, ["done:one", "done:two"])

    def test_shutdown_waits_for_pinned_generation_before_closing_provider(self):
        from threading import Event, Thread

        entered = Event()
        release = Event()

        class BlockingProvider:
            def __init__(self):
                self.closed = False

            def generate(self, prompt):
                entered.set()
                if not release.wait(timeout=5):
                    raise TimeoutError("test generation timed out")
                if self.closed:
                    raise AssertionError("provider closed during active generation")
                return "done:" + prompt

            def close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as directory:
            provider = BlockingProvider()
            state_path = Path(directory) / "selection.json"
            state_path.write_text('{"schema_version":1,"provider":"openai"}')
            manager = ProviderRuntimeManager(
                {"provider": "ollama"}, SimpleNamespace(provider=object()),
                state_path, environ={"YUKI_OLLAMA_MODEL": "qwen3"},
                provider_factory=lambda cfg, environ: provider,
                catalog_factory=_catalog,
            )
            selected = manager.create_selected_adapter()
            results = []
            generation = Thread(target=lambda: results.append(selected.generate("hello")))
            generation.start()
            self.assertTrue(entered.wait(timeout=2))
            closing = Thread(target=manager.close)
            closing.start()
            self.assertTrue(closing.is_alive())
            release.set()
            generation.join(timeout=2)
            closing.join(timeout=2)
            self.assertFalse(generation.is_alive())
            self.assertFalse(closing.is_alive())
            self.assertEqual(results, ["done:hello"])
            self.assertTrue(provider.closed)


if __name__ == "__main__":
    unittest.main()

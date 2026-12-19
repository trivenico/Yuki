import os
import tempfile
import unittest
from pathlib import Path

import yaml

from core.provider_setup import _contains_secret_field, run_provider_setup, save_provider_preferences


class ProviderSetupTests(unittest.TestCase):
    def test_saves_non_secret_preferences_and_preserves_other_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text("workspace: ./data\nvoice_enabled: false\n", encoding="utf-8")
            saved = save_provider_preferences(path, "openai", "gpt-4.1-mini")
            config = yaml.safe_load(saved.read_text(encoding="utf-8"))
            self.assertEqual(config["provider"], "openai")
            self.assertEqual(config["openai_model"], "gpt-4.1-mini")
            self.assertEqual(config["workspace"], "./data")
            self.assertNotIn("OPENAI_API_KEY", saved.read_text(encoding="utf-8"))
            if os.name == "posix":
                self.assertEqual(saved.stat().st_mode & 0o777, 0o600)

    def test_offline_setup_saves_without_model_or_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            answers = iter(["offline"])
            output = []
            result = run_provider_setup(
                input_fn=lambda _prompt: next(answers), output_fn=output.append, path=path,
            )
            self.assertEqual(result, 0)
            self.assertEqual(yaml.safe_load(path.read_text(encoding="utf-8"))["provider"], "offline")
            self.assertTrue(any("deterministic offline mode" in line for line in output))

    def test_saves_hybrid_provider_with_local_model_only(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            save_provider_preferences(path, "hybrid", "qwen2.5:7b")
            config = yaml.safe_load(path.read_text(encoding="utf-8"))
            self.assertEqual(config["provider"], "hybrid")
            self.assertEqual(config["ollama_model"], "qwen2.5:7b")
            self.assertNotIn("YUKI_CLOUD_TASKS", config)
            self.assertNotIn("OPENAI_API_KEY", path.read_text(encoding="utf-8"))

    def test_hybrid_setup_keeps_cloud_routes_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            answers = iter(["hybrid", "qwen2.5:7b"])
            output = []
            result = run_provider_setup(input_fn=lambda prompt: next(answers),
                                        output_fn=output.append, path=path)
            self.assertEqual(result, 0)
            config = yaml.safe_load(path.read_text(encoding="utf-8"))
            self.assertEqual(config["provider"], "hybrid")
            self.assertEqual(config["ollama_model"], "qwen2.5:7b")
            self.assertTrue(any("YUKI_CLOUD_TASKS" in line for line in output))
            self.assertFalse(any("OPENAI_API_KEY=" in line for line in output))

    @unittest.skipUnless(os.name == "posix", "POSIX permission semantics")
    def test_preserves_existing_parent_directory_permissions(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            parent.chmod(0o755)
            path = parent / "config.yaml"
            save_provider_preferences(path, "openai", "gpt-4.1-mini")
            self.assertEqual(parent.stat().st_mode & 0o777, 0o755)

    def test_rejects_source_checkout_configuration(self):
        with self.assertRaisesRegex(RuntimeError, "source checkout"):
            save_provider_preferences(Path(__file__).resolve().parents[1] / "config.yaml",
                                      "openai", "gpt-4.1-mini")

    def test_refuses_to_rewrite_existing_yaml_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            original = "provider: openai\nopenai_api_key: do-not-touch\n"
            path.write_text(original, encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "credential-like fields"):
                save_provider_preferences(path, "ollama", "local-model")
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_secret_detection_handles_recursive_yaml_aliases(self):
        recursive = yaml.safe_load("items: &items [*items]")
        self.assertFalse(_contains_secret_field(recursive))

        recursive_with_secret = yaml.safe_load(
            "items: &items [*items, {nested: {api_key: hidden}}]"
        )
        self.assertTrue(_contains_secret_field(recursive_with_secret))

    def test_invalid_provider_does_not_create_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            with self.assertRaises(ValueError):
                save_provider_preferences(path, "unknown", "model")
            self.assertFalse(path.exists())

    def test_setup_prompts_for_provider_and_model_without_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            answers = iter(["ollama", "qwen2.5:7b"])
            output = []
            result = run_provider_setup(input_fn=lambda prompt: next(answers),
                                        output_fn=output.append, path=path)
            self.assertEqual(result, 0)
            self.assertEqual(yaml.safe_load(path.read_text())["ollama_model"], "qwen2.5:7b")
            self.assertFalse(any("key" in line.lower() and "secret" in line.lower()
                                 for line in output))

    def test_saves_unsloth_model_without_secret_and_setup_explains_loopback(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            save_provider_preferences(path, "unsloth", "served-local-model")
            config = yaml.safe_load(path.read_text(encoding="utf-8"))
            self.assertEqual(config["provider"], "unsloth")
            self.assertEqual(config["unsloth_model"], "served-local-model")
            self.assertNotIn("YUKI_LOCAL_OPENAI_API_KEY", path.read_text(encoding="utf-8"))

    def test_unsloth_setup_prompt_never_collects_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            answers = iter(["unsloth", "served-local-model"])
            output = []
            result = run_provider_setup(
                input_fn=lambda _prompt: next(answers), output_fn=output.append, path=path,
            )
            self.assertEqual(result, 0)
            self.assertTrue(any("YUKI_LOCAL_OPENAI_API_KEY" in line for line in output))
            self.assertFalse(any("secret-value" in line for line in output))

    def test_llama_cpp_setup_saves_only_model_preference(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            answers = iter(["llama_cpp", "served-local-model"])
            output = []
            result = run_provider_setup(
                input_fn=lambda _prompt: next(answers), output_fn=output.append, path=path,
            )
            self.assertEqual(result, 0)
            config = yaml.safe_load(path.read_text(encoding="utf-8"))
            self.assertEqual(config["provider"], "llama_cpp")
            self.assertEqual(config["llama_cpp_model"], "served-local-model")
            self.assertNotIn("api_key", path.read_text(encoding="utf-8").lower())
            self.assertTrue(any("loopback IP" in line for line in output))

    def test_cancelled_setup_leaves_config_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.yaml"
            path.write_text("provider: openai\n", encoding="utf-8")
            before = path.read_bytes()
            output = []
            result = run_provider_setup(input_fn=lambda prompt: (_ for _ in ()).throw(KeyboardInterrupt()),
                                        output_fn=output.append, path=path)
            self.assertEqual(result, 2)
            self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()

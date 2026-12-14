"""Regression tests for explicit, installed-only Ollama model selection."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from yuki_cli import build_parser, run_cli


class OllamaModelSelectionCliTests(unittest.TestCase):
    def test_confirmation_is_required_before_loading_configuration(self):
        output = []
        result = run_cli(
            ["ollama-select-model", "qwen3:8b"],
            config_loader=lambda: (_ for _ in ()).throw(AssertionError("must not load config")),
            output_fn=output.append,
        )
        self.assertEqual(result, 2)
        payload = json.loads(output[0])
        self.assertEqual(payload["status"], "confirmation_required")
        self.assertFalse(payload["model_config_changed"])

    def test_uninstalled_model_does_not_write_configuration(self):
        class Provider:
            def list_models(self):
                return ["llama3.2:latest"]

        class Runtime:
            selected_provider_id = "ollama"
            adapter = SimpleNamespace(provider=Provider())
            def close(self):
                pass

        output = []
        with patch("yuki_cli.build_provider_application_runtime", return_value=Runtime()), \
             patch("yuki_cli.save_provider_preferences") as save:
            result = run_cli(
                ["ollama-select-model", "qwen3:8b", "--confirm"],
                config_loader=lambda: {"provider": "ollama", "workspace": "."},
                output_fn=output.append,
            )
        self.assertEqual(result, 2)
        self.assertEqual(json.loads(output[0])["status"], "model_not_installed")
        save.assert_not_called()

    def test_installed_model_saves_preference_and_requires_restart(self):
        class Provider:
            def list_models(self):
                return ["llama3.2:latest", "qwen3:8b"]

        class Runtime:
            selected_provider_id = "ollama"
            adapter = SimpleNamespace(provider=Provider())
            def __init__(self):
                self.closed = False
            def close(self):
                self.closed = True

        runtime = Runtime()
        output = []
        with tempfile.TemporaryDirectory() as directory, \
             patch("yuki_cli.build_provider_application_runtime", return_value=runtime), \
             patch("yuki_cli.config_path", return_value=Path(directory) / "config.yaml"), \
             patch("yuki_cli.save_provider_preferences", return_value=Path(directory) / "config.yaml") as save:
            result = run_cli(
                ["ollama-select-model", "qwen3:8b", "--confirm"],
                config_loader=lambda: {"provider": "ollama", "workspace": directory},
                output_fn=output.append,
            )
        self.assertEqual(result, 0)
        save.assert_called_once_with(Path(directory) / "config.yaml", "ollama", "qwen3:8b")
        payload = json.loads(output[0])
        self.assertTrue(payload["model_config_changed"])
        self.assertFalse(payload["selection_changed"])
        self.assertTrue(payload["restart_required"])
        self.assertFalse(payload["pull_performed"])
        self.assertTrue(runtime.closed)

    def test_model_selection_command_is_exposed(self):
        parsed = build_parser().parse_args(["ollama-select-model", "qwen3:8b", "--confirm"])
        self.assertEqual(parsed.model, "qwen3:8b")
        self.assertTrue(parsed.confirm)


if __name__ == "__main__":
    unittest.main()

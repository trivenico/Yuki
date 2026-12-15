"""Configuration regression tests for the opt-in local inference provider."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.config import load_config


class UnslothConfigTests(unittest.TestCase):
    def _load(self, text, env=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "config.yaml"
            config.write_text(text.replace("$WORKSPACE", str(root / "workspace")), encoding="utf-8")
            with patch.dict(os.environ, env or {}, clear=True):
                return load_config(config)

    def test_unsloth_provider_requires_explicit_model(self):
        with self.assertRaisesRegex(RuntimeError, "unsloth_model"):
            self._load("provider: unsloth\nworkspace: $WORKSPACE\n")

    def test_unsloth_provider_loads_safe_loopback_defaults(self):
        config = self._load(
            "provider: unsloth\nunsloth_model: test-model\nworkspace: $WORKSPACE\n"
        )
        self.assertEqual(config["provider"], "unsloth")
        self.assertEqual(config["unsloth_model"], "test-model")
        self.assertEqual(config["unsloth_base_url"], "http://127.0.0.1:30000/v1")

    def test_unsloth_provider_rejects_non_loopback_or_ambiguous_urls(self):
        for endpoint in (
            "http://localhost:30000/v1",
            "http://192.168.1.20:30000/v1",
            "https://example.com/v1",
            "http://127.0.0.1:30000/v1?key=value",
            "http://user:pass@127.0.0.1:30000/v1",
        ):
            with self.subTest(endpoint=endpoint):
                with self.assertRaisesRegex(RuntimeError, "unsloth_base_url"):
                    self._load(
                        "provider: unsloth\nunsloth_model: test-model\n"
                        "unsloth_base_url: " + endpoint + "\nworkspace: $WORKSPACE\n"
                    )

    def test_environment_overrides_model_and_loopback_endpoint(self):
        config = self._load(
            "provider: unsloth\nunsloth_model: file-model\nworkspace: $WORKSPACE\n",
            {
                "YUKI_UNSLOTH_MODEL": "env-model",
                "YUKI_UNSLOTH_BASE_URL": "http://[::1]:31000/v1",
            },
        )
        self.assertEqual(config["unsloth_model"], "env-model")
        self.assertEqual(config["unsloth_base_url"], "http://[::1]:31000/v1")


if __name__ == "__main__":
    unittest.main()

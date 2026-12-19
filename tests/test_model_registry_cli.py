"""CLI tests for provider-free local model artifact verification."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from yuki_cli import run_cli


class ModelRegistryCLITests(unittest.TestCase):
    def test_model_verify_checks_artifacts_without_provider_initialization(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "models"
            (root / "artifacts").mkdir(parents=True)
            artifacts = {}
            for name, payload in {
                "weights": b"weights", "tokenizer": b"tokenizer", "config": b"config",
            }.items():
                path = root / "artifacts" / f"{name}.bin"
                path.write_bytes(payload)
                artifacts[name] = {
                    "path": f"artifacts/{name}.bin",
                    "sha256": hashlib.sha256(payload).hexdigest(),
                }
            manifest = {
                "schema_version": 1, "model_id": "yuki-core", "version": "0.1.0",
                "family": "language", "architecture": "yuki_decoder_v1",
                "origin": "random_init", "license": "reviewed", "training_data": "dataset-1",
                "tasks": ["pretraining"], "artifacts": artifacts,
            }
            (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
            output = []
            status = run_cli(
                ["model-verify", "manifest.json"],
                config_loader=lambda: {"workspace": directory},
                provider_factory=lambda _config: (_ for _ in ()).throw(
                    AssertionError("model verification must not initialize a provider")
                ),
                output_fn=output.append,
            )
            self.assertEqual(status, 0)
            result = json.loads(output[-1])
            self.assertTrue(result["verified"])
            self.assertFalse(result["activation_enabled"])
            self.assertFalse(result["inference_loaded"])
            self.assertEqual(result["model_id"], "yuki-core")

    def test_model_verify_fails_closed_on_missing_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            output = []
            status = run_cli(
                ["model-verify", "../outside.json"],
                config_loader=lambda: {"workspace": directory},
                provider_factory=lambda _config: (_ for _ in ()).throw(
                    AssertionError("provider must not initialize")
                ),
                output_fn=output.append,
            )
            self.assertEqual(status, 4)
            self.assertIn("ModelRegistryError", output[-1])


if __name__ == "__main__":
    unittest.main()

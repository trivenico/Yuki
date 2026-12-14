"""Integrity and provenance tests for the local model artifact registry."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from core.model_registry import ModelRegistry, ModelRegistryError


class FirstPartyModelRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "artifacts").mkdir()
        self.payloads = {
            "weights": b"safe tensor placeholder",
            "tokenizer": b'{"name":"yuki_utf8_byte_v1"}',
            "config": b'{"architecture":"yuki_decoder_v1"}',
        }
        artifacts = {}
        for name, payload in self.payloads.items():
            path = self.root / "artifacts" / f"{name}.bin"
            path.write_bytes(payload)
            artifacts[name] = {
                "path": f"artifacts/{name}.bin",
                "sha256": hashlib.sha256(payload).hexdigest(),
            }
        self.manifest = {
            "schema_version": 1, "model_id": "yuki-core", "version": "0.1.0",
            "family": "language", "architecture": "yuki_decoder_v1",
            "origin": "random_init", "license": "Yuki-reviewed corpus license",
            "training_data": "manifest-yuki-001",
            "tasks": ["language_model_pretraining"], "artifacts": artifacts,
        }
        self.registry = ModelRegistry(self.root)

    def write(self, payload=None):
        (self.root / "yuki-core.json").write_text(
            json.dumps(self.manifest) if payload is None else payload, encoding="utf-8",
        )

    def test_valid_first_party_manifest_and_artifacts(self):
        self.write()
        loaded = self.registry.load("yuki-core.json")
        self.assertTrue(loaded["verified"])
        self.assertEqual(loaded["origin"], "random_init")
        self.assertEqual(set(loaded["artifacts"]), {"weights", "tokenizer", "config"})

    def test_accepts_third_party_checkpoint_only_with_https_lineage(self):
        self.manifest["origin"] = "third_party_checkpoint"
        self.manifest["lineage"] = {
            "source_repo": "example-org/model", "revision": "0123456789abcdef",
            "upstream_license": "Apache-2.0", "source_url": "https://example.org/model",
            "modifications": [],
        }
        self.write()
        self.assertEqual(self.registry.load("yuki-core.json")["lineage"]["source_repo"], "example-org/model")

    def test_rejects_missing_or_insecure_lineage(self):
        self.manifest["origin"] = "third_party_checkpoint"
        self.write()
        with self.assertRaisesRegex(ModelRegistryError, "lineage"):
            self.registry.load("yuki-core.json")
        self.manifest["lineage"] = {
            "source_repo": "example/model", "revision": "abc",
            "upstream_license": "Apache-2.0", "source_url": "http://example.org/model",
            "modifications": [],
        }
        self.write()
        with self.assertRaisesRegex(ModelRegistryError, "HTTPS"):
            self.registry.load("yuki-core.json")

    def test_rejects_lineage_for_first_party_origin(self):
        self.manifest["lineage"] = {"source_repo": "example/model"}
        self.write()
        with self.assertRaisesRegex(ModelRegistryError, "cannot declare"):
            self.registry.load("yuki-core.json")

    def test_rejects_tampered_artifact(self):
        (self.root / "artifacts" / "weights.bin").write_bytes(b"tampered")
        self.write()
        with self.assertRaisesRegex(ModelRegistryError, "integrity"):
            self.registry.load("yuki-core.json")

    def test_rejects_path_traversal_and_absolute_paths(self):
        for value in ("../outside.bin", "/tmp/outside.bin", "C:/outside.bin", "artifacts/../weights.bin"):
            self.manifest["artifacts"]["weights"]["path"] = value
            self.write()
            with self.assertRaises(ModelRegistryError):
                self.registry.load("yuki-core.json")

    def test_rejects_symlink_and_hardlink_artifacts(self):
        target = self.root / "artifacts" / "weights.bin"
        link = self.root / "artifacts" / "link.bin"
        try:
            link.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        self.manifest["artifacts"]["weights"]["path"] = "artifacts/link.bin"
        self.write()
        with self.assertRaises(ModelRegistryError):
            self.registry.load("yuki-core.json")
        self.manifest["artifacts"]["weights"]["path"] = "artifacts/hardlink.bin"
        (self.root / "artifacts" / "hardlink.bin").hardlink_to(target)
        self.write()
        with self.assertRaises(ModelRegistryError):
            self.registry.load("yuki-core.json")

    def test_rejects_duplicate_json_keys_and_unknown_fields(self):
        self.write('{"schema_version":1,"schema_version":1}')
        with self.assertRaisesRegex(ModelRegistryError, "duplicate"):
            self.registry.load("yuki-core.json")
        self.manifest["surprise"] = True
        self.write()
        with self.assertRaisesRegex(ModelRegistryError, "unsupported"):
            self.registry.load("yuki-core.json")

    def test_rejects_invalid_task_lists_and_artifact_schema(self):
        self.manifest["tasks"] = ["same", "same"]
        self.write()
        with self.assertRaisesRegex(ModelRegistryError, "tasks"):
            self.registry.load("yuki-core.json")
        self.manifest["tasks"] = ["valid"]
        self.manifest["artifacts"]["weights"]["sha256"] = "invalid"
        self.write()
        with self.assertRaisesRegex(ModelRegistryError, "SHA-256"):
            self.registry.load("yuki-core.json")


if __name__ == "__main__":
    unittest.main()

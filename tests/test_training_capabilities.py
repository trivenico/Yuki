import unittest
from importlib import metadata
from unittest.mock import patch

from training.capabilities import inspect_training_capabilities


class TrainingCapabilityTests(unittest.TestCase):
    def test_default_probe_reads_metadata_without_runtime_imports(self):
        installed = {
            "torch": "2.5.0",
            "transformers": "4.46.0",
            "peft": "0.13.0",
            "accelerate": "1.1.0",
        }

        def version(name):
            if name not in installed:
                raise metadata.PackageNotFoundError(name)
            return installed[name]

        with patch("training.capabilities.metadata.version", side_effect=version):
            with patch("training.capabilities.import_module") as importer:
                report = inspect_training_capabilities()
        self.assertTrue(report.lora_dependencies_present)
        self.assertFalse(report.qlora_dependencies_present)
        self.assertFalse(report.cuda_probe_performed)
        self.assertIsNone(report.cuda_available)
        importer.assert_not_called()

    def test_runtime_probe_is_explicit_and_does_not_claim_training(self):
        class FakeCuda:
            @staticmethod
            def is_available():
                return True

            @staticmethod
            def device_count():
                return 1

        class FakeTorch:
            cuda = FakeCuda()
            version = type("Version", (), {"cuda": "12.4"})()

        with patch("training.capabilities.metadata.version", return_value="1.0"):
            with patch("training.capabilities.platform.system", return_value="Linux"):
                with patch("training.capabilities.import_module", side_effect=lambda name: (
                    FakeTorch if name == "torch" else object()
                )):
                    report = inspect_training_capabilities(probe_runtime=True)
        self.assertTrue(report.cuda_probe_performed)
        self.assertTrue(report.cuda_available)
        self.assertTrue(report.bitsandbytes_importable)
        self.assertTrue(report.qlora_runtime_candidate)
        self.assertFalse(report.as_dict()["training_started"])

    def test_invalid_probe_flag_is_rejected(self):
        with self.assertRaises(TypeError):
            inspect_training_capabilities(probe_runtime=1)


if __name__ == "__main__":
    unittest.main()

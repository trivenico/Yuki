import unittest

from training.peft_config import PEFTTrainingSpec, TrainingConfigError, create_training_manifest


class PEFTTrainingSpecTests(unittest.TestCase):
    def spec(self, **overrides):
        values = {
            "owner_id": "owner-one",
            "idempotency_key": "job-001",
            "base_model_id": "org/model",
            "base_model_revision": "a" * 40,
            "dataset_manifest_sha256": "b" * 64,
            "evaluation_suite_sha256": "c" * 64,
            "method": "lora",
            "target_modules": ("q_proj", "v_proj"),
        }
        values.update(overrides)
        return PEFTTrainingSpec(**values)

    def test_lora_manifest_is_canonical_and_never_starts_training(self):
        first = create_training_manifest(self.spec())
        second = create_training_manifest(self.spec())
        self.assertEqual(first["manifest_sha256"], second["manifest_sha256"])
        self.assertTrue(first["requires_owner_approval"])
        self.assertFalse(first["training_started"])
        self.assertFalse(first["artifact_promoted"])

    def test_qlora_requires_explicit_supported_quantization(self):
        spec = self.spec(
            method="qlora", quantization_bits=4, quantization_type="nf4",
            compute_dtype="bfloat16",
        )
        manifest = create_training_manifest(spec)
        self.assertEqual(manifest["manifest"]["quantization_bits"], 4)
        self.assertEqual(manifest["manifest"]["quantization_type"], "nf4")

    def test_rejects_mutable_model_revision_and_unpinned_dataset(self):
        with self.assertRaises(TrainingConfigError):
            create_training_manifest(self.spec(base_model_revision="main"))
        with self.assertRaises(TrainingConfigError):
            create_training_manifest(self.spec(dataset_manifest_sha256="not-a-digest"))

    def test_rejects_invalid_resource_bounds_and_target_modules(self):
        with self.assertRaises(TrainingConfigError):
            create_training_manifest(self.spec(max_steps=100001))
        with self.assertRaises(TrainingConfigError):
            create_training_manifest(self.spec(target_modules=("q_proj", "q_proj")))

    def test_rejects_qlora_without_4_bit_quantization(self):
        with self.assertRaises(TrainingConfigError):
            create_training_manifest(self.spec(method="qlora", quantization_bits=8))


if __name__ == "__main__":
    unittest.main()

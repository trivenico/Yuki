"""Tests for the host-controlled model resource policy registry."""
import unittest

from core.model_resource_policy import (
    ModelResourcePolicyError,
    ModelResourcePolicyRegistry,
)


def policy(**overrides):
    value = {
        "memory_bytes": 2 * 1024**3,
        "cpu_millicores": 1500,
        "gpu_memory_bytes": 0,
        "require_gpu": False,
    }
    value.update(overrides)
    return value


class ModelResourcePolicyRegistryTests(unittest.TestCase):
    def test_resolves_only_host_defined_requirements(self):
        registry = ModelResourcePolicyRegistry(
            version="host-v1",
            policies={"org/model": policy()},
        )
        resolved = registry.resolve("org/model")
        self.assertEqual(resolved.requirements.model_id, "org/model")
        self.assertEqual(resolved.requirements.memory_bytes, 2 * 1024**3)
        self.assertEqual(resolved.requirements.cpu_millicores, 1500)
        self.assertEqual(resolved.policy_version, "host-v1")
        self.assertEqual(len(resolved.policy_digest), 64)

    def test_unknown_models_fail_closed(self):
        registry = ModelResourcePolicyRegistry(
            version="v1", policies={"approved/model": policy()}
        )
        with self.assertRaisesRegex(ModelResourcePolicyError, "policy_not_found"):
            registry.resolve("unlisted/model")

    def test_invalid_model_identifiers_fail_closed(self):
        registry = ModelResourcePolicyRegistry(
            version="v1", policies={"approved/model": policy()}
        )
        for model_id in ("../model", "", None, 7):
            with self.subTest(model_id=model_id):
                with self.assertRaises(ModelResourcePolicyError):
                    registry.resolve(model_id)

    def test_digest_is_stable_across_mapping_order(self):
        first = ModelResourcePolicyRegistry(
            version="v1",
            policies={"b/model": policy(), "a/model": policy(memory_bytes=4096)},
        )
        second = ModelResourcePolicyRegistry(
            version="v1",
            policies={"a/model": policy(memory_bytes=4096), "b/model": policy()},
        )
        self.assertEqual(first.digest, second.digest)

    def test_digest_changes_when_policy_or_version_changes(self):
        baseline = ModelResourcePolicyRegistry(
            version="v1", policies={"org/model": policy()}
        )
        changed_requirement = ModelResourcePolicyRegistry(
            version="v1", policies={"org/model": policy(memory_bytes=4096)}
        )
        changed_version = ModelResourcePolicyRegistry(
            version="v2", policies={"org/model": policy()}
        )
        self.assertNotEqual(baseline.digest, changed_requirement.digest)
        self.assertNotEqual(baseline.digest, changed_version.digest)

    def test_gpu_policy_requires_positive_gpu_memory(self):
        with self.assertRaisesRegex(ModelResourcePolicyError, "gpu_memory_required"):
            ModelResourcePolicyRegistry(
                version="v1",
                policies={"org/model": policy(require_gpu=True)},
            )
        registry = ModelResourcePolicyRegistry(
            version="v1",
            policies={"org/model": policy(gpu_memory_bytes=1024, require_gpu=True)},
        )
        self.assertTrue(registry.resolve("org/model").requirements.require_gpu)

    def test_policy_fields_and_values_are_strict(self):
        invalid_entries = [
            policy(extra="untrusted"),
            policy(memory_bytes=True),
            policy(memory_bytes=0),
            policy(cpu_millicores=False),
            policy(cpu_millicores=4_096_001),
            policy(gpu_memory_bytes=-1),
            policy(require_gpu=1),
        ]
        for entry in invalid_entries:
            with self.subTest(entry=entry):
                with self.assertRaises(ModelResourcePolicyError):
                    ModelResourcePolicyRegistry(
                        version="v1", policies={"org/model": entry}
                    )

    def test_policy_catalog_and_version_are_bounded(self):
        with self.assertRaisesRegex(ModelResourcePolicyError, "invalid_policy_version"):
            ModelResourcePolicyRegistry(version="../v1", policies={"org/model": policy()})
        with self.assertRaisesRegex(ModelResourcePolicyError, "invalid_policy_catalog"):
            ModelResourcePolicyRegistry(version="v1", policies={})
        too_many = {f"org/model-{index}": policy() for index in range(513)}
        with self.assertRaisesRegex(ModelResourcePolicyError, "invalid_policy_catalog"):
            ModelResourcePolicyRegistry(version="v1", policies=too_many)

    def test_internal_policy_mappings_are_read_only(self):
        registry = ModelResourcePolicyRegistry(
            version="v1", policies={"org/model": policy()}
        )
        digest = registry.digest
        with self.assertRaises(TypeError):
            registry._policies["org/model"]["memory_bytes"] = 1
        with self.assertRaises(TypeError):
            registry._policies["other/model"] = policy()
        self.assertEqual(registry.resolve("org/model").requirements.memory_bytes, 2 * 1024**3)
        self.assertEqual(registry.digest, digest)

    def test_caller_mutation_cannot_change_resolved_policy_or_digest(self):
        entry = policy()
        policies = {"org/model": entry}
        registry = ModelResourcePolicyRegistry(version="v1", policies=policies)
        original_digest = registry.digest
        entry["memory_bytes"] = 1
        policies["other/model"] = policy()
        resolved = registry.resolve("org/model")
        self.assertEqual(resolved.requirements.memory_bytes, 2 * 1024**3)
        self.assertEqual(registry.digest, original_digest)
        with self.assertRaises(ModelResourcePolicyError):
            registry.resolve("other/model")


if __name__ == "__main__":
    unittest.main()

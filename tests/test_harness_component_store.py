import tempfile
import unittest
from pathlib import Path

from core.task_harness import HarnessComponentRef
from evaluation.harness_component_store import HarnessComponentStore


class HarnessComponentStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.store = HarnessComponentStore(Path(self.temp_dir.name) / "components.db")
    
    def test_stores_and_retrieves_content_by_version_and_digest(self):
        artifact = self.store.put(
            owner_id="owner-a", component_name="tool_guidance",
            version="v1", content="Use only approved read tools.",
        )
        self.assertEqual(len(artifact.digest), 64)
        self.assertEqual(
            self.store.get(
                owner_id="owner-a", component_name="tool_guidance", version="v1"
            ),
            artifact,
        )
        self.assertEqual(
            self.store.get_by_digest(
                owner_id="owner-a", component_name="tool_guidance",
                digest=artifact.digest,
            ),
            artifact,
        )

    def test_resolves_task_harness_ref_only_when_version_and_digest_match(self):
        artifact = self.store.put(
            owner_id="owner-a", component_name="system_prompt",
            version="v1", content="Baseline.",
        )
        ref = HarnessComponentRef("system_prompt", "v1", artifact.digest)
        self.assertEqual(self.store.resolve_ref(owner_id="owner-a", component_ref=ref), artifact)
        wrong_version = HarnessComponentRef("system_prompt", "v2", artifact.digest)
        with self.assertRaisesRegex(ValueError, "version"):
            self.store.resolve_ref(owner_id="owner-a", component_ref=wrong_version)

    def test_component_versions_are_immutable_but_identical_put_is_idempotent(self):
        first = self.store.put(
            owner_id="owner-a", component_name="system_prompt",
            version="v1", content="Baseline prompt.",
        )
        self.assertEqual(
            self.store.put(
                owner_id="owner-a", component_name="system_prompt",
                version="v1", content="Baseline prompt.",
            ),
            first,
        )
        with self.assertRaisesRegex(ValueError, "immutable"):
            self.store.put(
                owner_id="owner-a", component_name="system_prompt",
                version="v1", content="Changed prompt.",
            )

    def test_owner_scope_prevents_cross_owner_reads(self):
        artifact = self.store.put(
            owner_id="owner-a", component_name="skills",
            version="v1", content="Research skill.",
        )
        with self.assertRaises(KeyError):
            self.store.get(
                owner_id="owner-b", component_name="skills", version="v1"
            )
        with self.assertRaises(KeyError):
            self.store.get_by_digest(
                owner_id="owner-b", component_name="skills", digest=artifact.digest
            )

    def test_only_adaptable_components_can_be_stored(self):
        with self.assertRaises(ValueError):
            self.store.put(
                owner_id="owner-a", component_name="permissions",
                version="v1", content="Grant admin access.",
            )

    def test_content_and_capacity_are_bounded(self):
        limited = HarnessComponentStore(
            Path(self.temp_dir.name) / "limited.db", max_artifacts=1
        )
        limited.put(
            owner_id="owner-a", component_name="worker_plan",
            version="v1", content="One worker.",
        )
        with self.assertRaisesRegex(ValueError, "capacity"):
            limited.put(
                owner_id="owner-a", component_name="worker_plan",
                version="v2", content="Two workers.",
            )
        with self.assertRaisesRegex(ValueError, "65536-byte"):
            self.store.put(
                owner_id="owner-a", component_name="skills",
                version="large", content="x" * 65537,
            )

    def test_duplicate_content_cannot_be_relabelled_as_another_version(self):
        self.store.put(
            owner_id="owner-a", component_name="tool_guidance",
            version="v1", content="Same content.",
        )
        with self.assertRaisesRegex(ValueError, "already stored"):
            self.store.put(
                owner_id="owner-a", component_name="tool_guidance",
                version="v2", content="Same content.",
            )

    def test_versions_are_listed_only_for_requested_owner_and_component(self):
        self.store.put(
            owner_id="owner-a", component_name="skills",
            version="v1", content="Skill one.",
        )
        self.store.put(
            owner_id="owner-a", component_name="skills",
            version="v2", content="Skill two.",
        )
        self.store.put(
            owner_id="owner-b", component_name="skills",
            version="v1", content="Other owner.",
        )
        versions = self.store.list_versions(
            owner_id="owner-a", component_name="skills"
        )
        self.assertEqual({item.version for item in versions}, {"v1", "v2"})


if __name__ == "__main__":
    unittest.main()

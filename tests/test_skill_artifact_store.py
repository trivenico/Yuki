"""Tests for immutable content-addressed skill artifact staging."""
from __future__ import annotations

import hashlib
from pathlib import Path
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

from core.skill_artifact_store import ImmutableSkillArtifactStore, SkillArtifactStoreError


class ImmutableSkillArtifactStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "artifacts"
        self.store = ImmutableSkillArtifactStore(self.root)

    def test_stage_is_content_addressed_and_round_trips(self):
        data = b"candidate artifact bytes"
        result = self.store.stage(data)
        self.assertEqual(result["artifact_id"], hashlib.sha256(data).hexdigest())
        self.assertEqual(self.store.read(result["artifact_id"]), data)
        self.assertEqual(self.store.stage(data), result)

    def test_rejects_mutable_or_oversized_input(self):
        with self.assertRaises(SkillArtifactStoreError):
            self.store.stage(bytearray(b"not immutable input"))
        with self.assertRaises(SkillArtifactStoreError):
            self.store.stage(b"x" * (2 * 1024 * 1024 + 1))

    def test_rejects_invalid_digest(self):
        for value in ("../escape", "A" * 64, "f" * 63):
            with self.subTest(value=value), self.assertRaises(SkillArtifactStoreError):
                self.store.read(value)

    def test_detects_on_disk_tampering(self):
        data = b"original"
        digest = self.store.stage(data)["artifact_id"]
        path = self.root / digest[:2] / digest[2:]
        path.chmod(0o600)
        path.write_bytes(b"tampered")
        with self.assertRaisesRegex(SkillArtifactStoreError, "digest_mismatch"):
            self.store.read(digest)

    def test_rejects_symlink_artifact(self):
        data = b"artifact"
        digest = self.store.stage(data)["artifact_id"]
        target = self.root / digest[:2] / digest[2:]
        replacement = target.with_name(target.name + ".real")
        target.rename(replacement)
        try:
            target.symlink_to(replacement)
        except (OSError, NotImplementedError):
            replacement.rename(target)
            self.skipTest("symlink creation unavailable on this platform")
        with self.assertRaises(SkillArtifactStoreError):
            self.store.read(digest)

    def test_concurrent_duplicate_staging_is_idempotent(self):
        data = b"same concurrent artifact"
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(self.store.stage, [data] * 16))
        self.assertEqual({item["artifact_id"] for item in results}, {hashlib.sha256(data).hexdigest()})
        self.assertEqual(self.store.read(results[0]["artifact_id"]), data)


if __name__ == "__main__":
    unittest.main()

import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from core.external_skill_catalog import ExternalSkillCatalog


class ExternalSkillCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "SKILL.md"
        self.source.write_text(
            "---\nname: test-research\ndescription: Research guidance\n"
            "version: \"1.2.0\"\nlicense: Apache-2.0\n"
            "metadata:\n  category: Research\n  tags: [search, analysis]\n"
            "---\nUse reliable sources and cite evidence.\n",
            encoding="utf-8",
        )
        self.catalog = ExternalSkillCatalog(self.root / "catalog", owner_id="local-test-owner")

    def stage(self):
        return self.catalog.stage(
            self.source, skill_id="google.test-research",
            repository="google/skills",
            source_path="skills/research/test-research/SKILL.md",
            commit="a" * 40, license_id="Apache-2.0",
        )

    def test_stage_parses_the_exact_bytes_read_from_the_open_source_descriptor(self):
        from core.skill_packs import read_skill_pack_bytes

        original = self.source.read_bytes()
        with patch(
            "core.external_skill_catalog.read_skill_pack_bytes",
            wraps=read_skill_pack_bytes,
        ) as parser:
            self.stage()
        parser.assert_called_once_with(original, ".md")

    def test_stage_quarantines_and_preserves_metadata_and_provenance(self):
        record = self.stage()
        self.assertEqual(record["trust_state"], "quarantined")
        self.assertEqual(record["upstream_metadata"]["category"], "Research")
        self.assertEqual(record["source"]["repository"], "google/skills")
        self.assertEqual(record["source"]["commit"], "a" * 40)
        self.assertEqual(len(record["source"]["content_sha256"]), 64)
        self.assertIsNone(record["review"])
        self.assertNotIn("instructions", self.catalog.list()[0])

    def test_stage_persists_bounded_dependency_manifest_assessment(self):
        inventory = {
            "status": "partial",
            "assessment": {
                "schema_version": 1,
                "declarations": [{"ecosystem": "python", "name": "requests", "specifier": ">=2.0"}],
                "execution_performed": False,
            },
        }
        record = self.catalog.stage(
            self.source, skill_id="google.test-research",
            repository="google/skills", source_path="skills/research/test-research/SKILL.md",
            commit="a" * 40, license_id="Apache-2.0", dependency_manifest_inventory=inventory,
        )
        self.assertEqual(record["source"]["dependency_manifest_inventory"], inventory)
        self.assertEqual(self.catalog.get("google.test-research")["source"]["dependency_manifest_inventory"], inventory)

    def test_stage_is_idempotent_for_same_digest_and_rejects_changed_content(self):
        first = self.stage()
        second = self.stage()
        self.assertEqual(first["source"]["content_sha256"], second["source"]["content_sha256"])
        self.source.write_text(self.source.read_text() + "\nChanged.\n", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            self.stage()

    def test_quarantine_requires_explicit_security_and_license_review(self):
        self.stage()
        with self.assertRaises(PermissionError):
            self.catalog.review("google.test-research", reviewer="owner",
                                security_reviewed=True, license_reviewed=True,
                                note="Reviewed", confirm=False)
        with self.assertRaises(PermissionError):
            self.catalog.review("google.test-research", reviewer="owner",
                                security_reviewed=True, license_reviewed=False,
                                note="Reviewed", confirm=True)

    def test_only_reviewed_skill_can_be_enabled(self):
        self.stage()
        with self.assertRaises(PermissionError):
            self.catalog.enable("google.test-research", actor="owner", confirm=True)
        self.catalog.review("google.test-research", reviewer="owner",
                            security_reviewed=True, license_reviewed=True,
                            note="Static review complete", confirm=True)
        with self.assertRaises(PermissionError):
            self.catalog.enable("google.test-research", actor="owner", confirm=False)
        enabled = self.catalog.enable("google.test-research", actor="owner", confirm=True)
        self.assertEqual(enabled["trust_state"], "enabled")
        self.assertEqual([a["action"] for a in enabled["audit"]],
                         ["staged", "reviewed", "enabled"])

    def test_disable_and_revoke_are_audited(self):
        self.stage()
        self.catalog.review("google.test-research", reviewer="owner",
                            security_reviewed=True, license_reviewed=True,
                            note="Reviewed", confirm=True)
        self.catalog.enable("google.test-research", actor="owner", confirm=True)
        disabled = self.catalog.disable("google.test-research", actor="owner", confirm=True)
        self.assertEqual(disabled["trust_state"], "disabled")
        revoked = self.catalog.revoke("google.test-research", actor="owner", confirm=True)
        self.assertEqual(revoked["trust_state"], "revoked")


    def test_update_preserves_digest_history_and_resets_trust_to_quarantine(self):
        original = self.stage()
        self.catalog.review(
            "google.test-research", reviewer="owner", security_reviewed=True,
            license_reviewed=True, note="Reviewed v1", confirm=True,
        )
        self.catalog.enable("google.test-research", actor="owner", confirm=True)
        self.source.write_text(
            "---\nname: test-research\ndescription: Updated guidance\n---\nUpdated instructions.\n",
            encoding="utf-8",
        )
        with self.assertRaises(PermissionError):
            self.catalog.update(
                self.source, skill_id="google.test-research", repository="google/skills",
                source_path="skills/research/test-research/SKILL.md",
                commit="b" * 40, license_id="Apache-2.0", confirm=False, actor="owner",
            )
        updated = self.catalog.update(
            self.source, skill_id="google.test-research", repository="google/skills",
            source_path="skills/research/test-research/SKILL.md",
            commit="b" * 40, license_id="Apache-2.0", confirm=True, actor="owner",
        )
        self.assertEqual(updated["trust_state"], "quarantined")
        self.assertIsNone(updated["review"])
        self.assertNotEqual(updated["source"]["content_sha256"], original["source"]["content_sha256"])
        self.assertEqual(updated["previous_versions"][0]["content_sha256"], original["source"]["content_sha256"])
        self.assertIn("updated", [event["action"] for event in updated["audit"]])
        updated_event = next(event for event in updated["audit"] if event["action"] == "updated")
        self.assertEqual(updated_event["actor"], "owner")


    def test_update_requires_an_existing_catalog_record(self):
        with self.assertRaises(FileNotFoundError):
            self.catalog.update(
                self.source, skill_id="google.missing",
                repository="google/skills",
                source_path="skills/research/test-research/SKILL.md",
                commit="a" * 40, license_id="Apache-2.0",
                confirm=True, actor="owner",
            )

    def test_remove_tombstones_record_and_erases_imported_instructions(self):
        self.stage()
        with self.assertRaises(PermissionError):
            self.catalog.remove("google.test-research", actor="owner", confirm=False)
        removed = self.catalog.remove("google.test-research", actor="owner", confirm=True)
        self.assertEqual(removed["trust_state"], "removed")
        self.assertEqual(removed["instructions"], "")
        self.assertEqual(self.catalog.list(trust_state="removed")[0]["trust_state"], "removed")
        self.assertEqual(self.catalog.get("google.test-research")["instructions"], "")

    def test_unpinned_or_unsafe_source_metadata_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "immutable_git_sha"):
            self.catalog.stage(
                self.source, skill_id="google.test-research",
                repository="google/skills", source_path="SKILL.md",
                commit="main", license_id="Apache-2.0",
            )
        with self.assertRaisesRegex(ValueError, "contained"):
            self.catalog.stage(
                self.source, skill_id="google.test-research",
                repository="google/skills", source_path="../SKILL.md",
                commit="a" * 40, license_id="Apache-2.0",
            )

    def test_duplicate_json_keys_in_catalog_are_rejected(self):
        self.stage()
        path = next((self.catalog.directory).glob("*.json"))
        path.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
        self.assertEqual(self.catalog.list(), [])
        with self.assertRaisesRegex(ValueError, "invalid"):
            self.catalog.get("google.test-research")



    def test_catalog_rejects_windows_reparse_point_record(self):
        from types import SimpleNamespace
        import os

        self.stage()
        record = next((self.catalog.directory).glob("*.json"))
        actual = os.lstat(record)
        reparse = SimpleNamespace(
            st_mode=actual.st_mode,
            st_dev=actual.st_dev,
            st_ino=actual.st_ino,
            st_file_attributes=0x400,
        )
        with patch("core.external_skill_catalog.os.lstat", return_value=reparse):
            with self.assertRaisesRegex(ValueError, "invalid"):
                self.catalog.get("google.test-research")

    def test_catalog_rejects_symlinked_record(self):
        import os
        if not hasattr(os, "symlink"):
            self.skipTest("symlinks are unavailable")
        self.stage()
        record = next((self.catalog.directory).glob("*.json"))
        target = self.catalog.directory / "other.json"
        target.write_text(record.read_text(encoding="utf-8"), encoding="utf-8")
        record.unlink()
        try:
            record.symlink_to(target)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is not permitted")
        self.assertEqual(self.catalog.list(), [])
        with self.assertRaisesRegex(ValueError, "invalid"):
            self.catalog.get("google.test-research")

    def test_catalog_rejects_record_identity_tampering(self):
        self.stage()
        record = next((self.catalog.directory).glob("*.json"))
        payload = json.loads(record.read_text(encoding="utf-8"))
        payload["skill_id"] = "google.other-skill"
        record.write_text(json.dumps(payload), encoding="utf-8")
        self.assertEqual(self.catalog.list(), [])
        with self.assertRaisesRegex(ValueError, "identity_mismatch"):
            self.catalog.get("google.test-research")

    def test_catalog_rejects_hard_linked_record(self):
        import os
        if not hasattr(os, "link"):
            self.skipTest("hard links are unavailable")
        self.stage()
        record = next((self.catalog.directory).glob("*.json"))
        alias = self.root / "record-alias.json"
        try:
            os.link(record, alias)
        except OSError:
            self.skipTest("hard-link creation is not permitted")
        with self.assertRaisesRegex(ValueError, "invalid"):
            self.catalog.get("google.test-research")

    def test_stage_rejects_hard_linked_source(self):
        import os
        if not hasattr(os, "link"):
            self.skipTest("hard links are unavailable")
        alias = self.root / "source-alias.md"
        try:
            os.link(self.source, alias)
        except OSError:
            self.skipTest("hard-link creation is not permitted")
        with self.assertRaisesRegex(ValueError, "private_regular"):
            self.catalog.stage(
                alias, skill_id="google.test-research",
                repository="google/skills",
                source_path="skills/research/test-research/SKILL.md",
                commit="a" * 40, license_id="Apache-2.0",
            )


    def test_catalog_rejects_symlinked_owner_namespace(self):
        import hashlib
        import os
        if not hasattr(os, "symlink"):
            self.skipTest("symlinks are unavailable")
        base = self.root / "catalog-root"
        base.mkdir()
        owner = "symlink-owner"
        digest = hashlib.sha256(
            b"YUKI_EXTERNAL_SKILL_CATALOG_OWNER_V1:" + owner.encode("utf-8")
        ).hexdigest()
        target = self.root / "outside"
        target.mkdir()
        namespace = base / digest
        try:
            namespace.symlink_to(target, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("directory symlink creation is not permitted")
        with self.assertRaisesRegex(ValueError, "directory_unsafe"):
            ExternalSkillCatalog(base, owner_id=owner)

    def test_catalog_directory_is_private_on_posix(self):
        import os
        if os.name != "posix":
            self.skipTest("POSIX permissions only")
        self.assertEqual((self.catalog.directory).stat().st_mode & 0o777, 0o700)


if __name__ == "__main__":
    unittest.main()

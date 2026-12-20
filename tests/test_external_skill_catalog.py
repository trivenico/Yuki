import json
import multiprocessing
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from core.external_skill_catalog import ExternalSkillCatalog





def _stage_same_skill_from_process(directory: str, source_name: str, instructions: str, result_queue) -> None:
    """Race two independent catalog processes against one immutable skill ID."""
    source = Path(directory) / source_name
    source.write_text(
        "---\\nname: shared-skill\\ndescription: Shared skill\\nlicense: MIT\\n---\\n"
        + instructions + "\\n",
        encoding="utf-8",
    )
    catalog = ExternalSkillCatalog(Path(directory) / "catalog")
    try:
        catalog.stage(
            source, skill_id="example.shared-skill",
            repository="example/skills", source_path="skills/shared/SKILL.md",
            commit="a" * 40, license_id="MIT",
        )
    except FileExistsError:
        result_queue.put("conflict")
    else:
        result_queue.put("staged")





def _review_same_skill_from_process(directory: str, reviewer: str, result_queue) -> None:
    catalog = ExternalSkillCatalog(Path(directory) / "catalog")
    try:
        catalog.review(
            "example.shared-skill", reviewer=reviewer,
            security_reviewed=True, license_reviewed=True,
            note="Reviewed for the concurrency regression.", confirm=True,
        )
    except ValueError:
        result_queue.put("stale_transition")
    else:
        result_queue.put("reviewed")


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
        self.catalog = ExternalSkillCatalog(self.root / "catalog")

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

    def test_concurrent_processes_cannot_overwrite_skill_review_transition(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "skill.md"
            source.write_text(
                "---\\nname: shared-skill\\ndescription: Shared skill\\n---\\nInstructions.\\n",
                encoding="utf-8",
            )
            catalog = ExternalSkillCatalog(Path(directory) / "catalog")
            catalog.stage(
                source, skill_id="example.shared-skill",
                repository="example/skills", source_path="skills/shared/SKILL.md",
                commit="a" * 40, license_id="MIT",
            )

            context = multiprocessing.get_context("spawn")
            results = context.Queue()
            workers = [
                context.Process(
                    target=_review_same_skill_from_process,
                    args=(directory, "reviewer-one", results),
                ),
                context.Process(
                    target=_review_same_skill_from_process,
                    args=(directory, "reviewer-two", results),
                ),
            ]
            for worker in workers:
                worker.start()
            try:
                outcomes = [results.get(timeout=30) for _ in workers]
                for worker in workers:
                    worker.join(timeout=30)
                    if worker.is_alive():
                        worker.terminate()
                        worker.join(timeout=5)
                        self.fail("catalog review process timed out")
                    self.assertEqual(worker.exitcode, 0)
            finally:
                for worker in workers:
                    if worker.is_alive():
                        worker.terminate()
                        worker.join(timeout=5)
                results.close()
                results.join_thread()

            self.assertCountEqual(outcomes, ["reviewed", "stale_transition"])
            record = catalog.get("example.shared-skill")
            self.assertEqual(record["trust_state"], "reviewed")
            self.assertEqual(len(record["audit"]), 2)
            self.assertEqual(record["audit"][-1]["action"], "reviewed")
            self.assertIn(record["review"]["reviewer"], {"reviewer-one", "reviewer-two"})

    def test_concurrent_processes_cannot_replace_staged_skill_provenance(self):
        with tempfile.TemporaryDirectory() as directory:
            context = multiprocessing.get_context("spawn")
            results = context.Queue()
            workers = [
                context.Process(
                    target=_stage_same_skill_from_process,
                    args=(directory, "first.md", "First reviewed instructions", results),
                ),
                context.Process(
                    target=_stage_same_skill_from_process,
                    args=(directory, "second.md", "Second reviewed instructions", results),
                ),
            ]
            for worker in workers:
                worker.start()
            try:
                outcomes = [results.get(timeout=30) for _ in workers]
                for worker in workers:
                    worker.join(timeout=30)
                    if worker.is_alive():
                        worker.terminate()
                        worker.join(timeout=5)
                        self.fail("catalog staging process timed out")
                    self.assertEqual(worker.exitcode, 0)
            finally:
                for worker in workers:
                    if worker.is_alive():
                        worker.terminate()
                        worker.join(timeout=5)
                results.close()
                results.join_thread()

            self.assertCountEqual(outcomes, ["staged", "conflict"])
            records = ExternalSkillCatalog(Path(directory) / "catalog").list()
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["trust_state"], "quarantined")
            self.assertEqual(len(records[0]["audit"]), 1)
            self.assertEqual(records[0]["audit"][0]["action"], "staged")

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

    def test_source_commit_rejects_noncanonical_hash_lengths(self):
        for commit in ("a" * 39, "a" * 41, "a" * 63, "a" * 65):
            with self.subTest(length=len(commit)), self.assertRaisesRegex(
                ValueError, "immutable_git_sha"
            ):
                self.catalog.stage(
                    self.source, skill_id="google.test-research",
                    repository="google/skills",
                    source_path="skills/research/test-research/SKILL.md",
                    commit=commit, license_id="Apache-2.0",
                )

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

    def test_license_identifier_rejects_control_and_ambiguous_whitespace(self):
        for invalid in ("Apache-2.0\nInjected", " MIT", "MIT ", "MIT\t"):
            with self.subTest(license_id=repr(invalid)):
                with self.assertRaisesRegex(ValueError, "invalid_license_identifier"):
                    self.catalog.stage(
                        self.source, skill_id="google.test-research",
                        repository="google/skills",
                        source_path="skills/research/test-research/SKILL.md",
                        commit="a" * 40, license_id=invalid,
                    )

    def test_license_identifier_accepts_spdx_expression(self):
        record = self.catalog.stage(
            self.source, skill_id="google.test-research",
            repository="google/skills",
            source_path="skills/research/test-research/SKILL.md",
            commit="a" * 40, license_id="MIT OR Apache-2.0",
        )
        self.assertEqual(record["source"]["license"], "MIT OR Apache-2.0")

    def test_duplicate_json_keys_in_catalog_are_rejected(self):
        self.stage()
        path = next((self.root / "catalog").glob("*.json"))
        path.write_text('{"schema_version":1,"schema_version":1}', encoding="utf-8")
        self.assertEqual(self.catalog.list(), [])
        with self.assertRaisesRegex(ValueError, "invalid"):
            self.catalog.get("google.test-research")



    def test_stage_rejects_symlinked_source_on_all_platforms(self):
        import os
        if not hasattr(os, "symlink"):
            self.skipTest("symlinks are unavailable")
        linked = self.root / "linked-skill.md"
        try:
            linked.symlink_to(self.source)
        except (OSError, NotImplementedError):
            self.skipTest("symlink creation is not permitted")
        with self.assertRaisesRegex(ValueError, "regular_non_symlink|reparse_point"):
            self.catalog.stage(
                linked, skill_id="google.linked-research",
                repository="google/skills",
                source_path="skills/research/linked/SKILL.md",
                commit="b" * 40, license_id="Apache-2.0",
            )
        self.assertEqual(self.catalog.list(), [])

    def test_catalog_rejects_symlinked_record(self):
        import os
        if not hasattr(os, "symlink"):
            self.skipTest("symlinks are unavailable")
        self.stage()
        record = next((self.root / "catalog").glob("*.json"))
        target = self.root / "catalog" / "other.json"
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
        record = next((self.root / "catalog").glob("*.json"))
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
        record = next((self.root / "catalog").glob("*.json"))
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

    def test_catalog_directory_is_private_on_posix(self):
        import os
        if os.name != "posix":
            self.skipTest("POSIX permissions only")
        self.assertEqual((self.root / "catalog").stat().st_mode & 0o777, 0o700)


if __name__ == "__main__":
    unittest.main()

"""Regression tests for safe data-only skill packs."""
import json
import os
import tempfile
import unittest
from pathlib import Path

from core.skill_packs import (
    InstalledSkillPack,
    install_skill_pack,
    load_installed_skill_packs,
    read_skill_pack,
    read_skill_pack_bytes,
    remove_skill_pack,
    validate_skill_pack,
)


class SkillPackTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def manifest(self, **overrides):
        value = {
            "schema_version": 1,
            "name": "taste_helper",
            "description": "A bounded writing helper",
            "instructions": "Help improve clarity without taking external actions.",
            "risk": "low",
        }
        value.update(overrides)
        return value


    def test_skill_markdown_preserves_and_validates_dependency_metadata(self):
        raw = (
            "---\n"
            "name: root_helper\n"
            "description: Root helper\n"
            "skill_version: 1.2.0\n"
            "dependencies:\n"
            "  skills:\n"
            "    - id: writer_helper\n"
            "      version: \">=1.0,<2.0\"\n"
            "  python:\n"
            "    - name: PyYAML\n"
            "      version: \">=6.0,<7.0\"\n"
            "python_compatibility: \">=3.10,<3.14\"\n"
            "---\n"
            "Use only as bounded task guidance.\n"
        ).encode("utf-8")
        manifest = read_skill_pack_bytes(raw, ".md")
        self.assertEqual(manifest["dependencies"]["python"][0]["name"], "pyyaml")
        self.assertEqual(manifest["skill_version"], "1.2.0")
        self.assertEqual(manifest["python_compatibility"], ">=3.10,<3.14")

    def test_installed_skill_pack_dependency_plan_is_read_only(self):
        from core.skill_packs import install_skill_pack
        from core.skill_dependency_manager import plan_installed_skill_pack_dependencies
        source_a = self.root / "root.json"
        source_b = self.root / "writer.json"
        source_a.write_text(json.dumps(self.manifest(
            name="root_helper",
            dependencies={"skills": [{"id": "writer_helper", "version": ">=1.0"}]},
        )), encoding="utf-8")
        source_b.write_text(json.dumps(self.manifest(name="writer_helper")), encoding="utf-8")
        installed = self.root / "installed"
        install_skill_pack(source_a, installed)
        install_skill_pack(source_b, installed)
        before = {p.name: p.read_bytes() for p in installed.glob("*.json")}
        plan = plan_installed_skill_pack_dependencies("root_helper", directory=installed, python_packages={})
        after = {p.name: p.read_bytes() for p in installed.glob("*.json")}
        self.assertTrue(plan.ready)
        self.assertEqual(plan.installation_order, ("writer_helper", "root_helper"))
        self.assertEqual(before, after)
        self.assertFalse(plan.as_dict()["package_installation_performed"])

    def test_registry_trust_snapshot_excludes_installed_skill_packs(self):
        from unittest.mock import patch
        from skills.registry import SkillRegistry

        pack = InstalledSkillPack(self.manifest())
        with patch(
            "skills.registry.load_installed_skill_packs",
            return_value=([pack], []),
        ):
            registry = SkillRegistry.defaults(self.root)

        self.assertIsNotNone(registry.get("time"))
        self.assertIn("time", registry.trusted_builtin_names)
        self.assertIs(registry.get("taste_helper"), pack)
        self.assertNotIn("taste_helper", registry.trusted_builtin_names)

    def test_registry_trust_snapshot_excludes_discovered_plugins(self):
        from unittest.mock import patch
        from skills.registry import SkillRegistry

        class DiscoveredPlugin:
            name = "third_party_extension"
            description = "Discovered extension"
            risk = "high"
            requires_approval = True

            def execute(self, argument=""):
                return argument

        plugin = DiscoveredPlugin()
        with patch("skills.registry.load_installed_skill_packs", return_value=([], [])):
            with self.assertRaisesRegex(
                ValueError, "plugin_discovery_requires_persistent_approval_and_isolation",
            ):
                SkillRegistry.defaults(self.root, plugin_discovery_enabled=True)

        registry = SkillRegistry.defaults(self.root, plugin_discovery_enabled=False)
        self.assertIsNone(registry.get("third_party_extension"))
        self.assertNotIn("third_party_extension", registry.trusted_builtin_names)

    def test_install_load_and_remove_round_trip(self):
        source = self.root / "pack.json"
        source.write_text(json.dumps(self.manifest()), encoding="utf-8")
        target = install_skill_pack(source, self.root / "installed")
        self.assertEqual(target.name, "taste_helper.json")

        loaded, errors = load_installed_skill_packs(self.root / "installed")
        self.assertEqual(errors, [])
        self.assertEqual([item.name for item in loaded], ["taste_helper"])
        result = loaded[0].execute("Improve this paragraph")
        self.assertTrue(result.ok)
        self.assertIn("untrusted task instructions", result.message)
        self.assertTrue(remove_skill_pack("taste_helper", self.root / "installed"))
        self.assertFalse(remove_skill_pack("taste_helper", self.root / "installed"))

    def test_remove_rejects_symlink_without_deleting_its_target(self):
        installed = self.root / "installed"
        installed.mkdir()
        protected = installed / "protected.json"
        protected.write_text("preserve", encoding="utf-8")
        alias = installed / "taste_helper.json"
        try:
            alias.symlink_to(protected)
        except OSError as exc:
            self.skipTest(f"symlink creation unavailable: {type(exc).__name__}")
        with self.assertRaisesRegex(ValueError, "non-symlink"):
            remove_skill_pack("taste_helper", installed)
        self.assertEqual(protected.read_text(encoding="utf-8"), "preserve")
        self.assertTrue(alias.is_symlink())

    @unittest.skipUnless(hasattr(os, "link"), "hard links unavailable")
    def test_remove_rejects_hard_link_without_deleting_other_name(self):
        installed = self.root / "installed"
        installed.mkdir()
        protected = installed / "protected.json"
        protected.write_text("preserve", encoding="utf-8")
        alias = installed / "taste_helper.json"
        os.link(protected, alias)
        with self.assertRaisesRegex(ValueError, "hard links"):
            remove_skill_pack("taste_helper", installed)
        self.assertEqual(protected.read_text(encoding="utf-8"), "preserve")
        self.assertTrue(alias.exists())

    def test_install_does_not_replace_destination_created_during_publication(self):
        from unittest.mock import patch
        import core.skill_packs as skill_packs
        source = self.root / "pack.json"
        source.write_text(json.dumps(self.manifest()), encoding="utf-8")
        installed = self.root / "installed"
        installed.mkdir()
        target = installed / "taste_helper.json"
        real_link = skill_packs.os.link

        def create_collision_then_link(src, dst, *args, **kwargs):
            target.write_text("owned by concurrent installer", encoding="utf-8")
            return real_link(src, dst, *args, **kwargs)

        with patch("core.skill_packs.os.link", side_effect=create_collision_then_link):
            with self.assertRaises(FileExistsError):
                install_skill_pack(source, installed)
        self.assertEqual(target.read_text(encoding="utf-8"), "owned by concurrent installer")
        self.assertEqual(list(installed.glob(".skill-pack-*.tmp")), [])

    def test_nested_upstream_metadata_is_preserved_within_bounds(self):
        manifest = self.manifest(
            upstream_metadata={
                "hermes": {
                    "tags": ["research", "analysis"],
                    "rank": 2,
                    "enabled": True,
                    "score": 0.75,
                }
            }
        )
        parsed = validate_skill_pack(manifest)
        self.assertEqual(parsed["upstream_metadata"]["hermes"]["tags"], ["research", "analysis"])
        self.assertIs(parsed["upstream_metadata"]["hermes"]["enabled"], True)

    def test_nested_upstream_metadata_rejects_excessive_depth_and_node_count(self):
        deep = "leaf"
        for index in range(6):
            deep = {f"level{index}": deep}
        with self.assertRaisesRegex(ValueError, "structural budget"):
            validate_skill_pack(self.manifest(upstream_metadata=deep))

        wide = {
            f"field{field}": [f"value-{item}" for item in range(20)]
            for field in range(16)
        }
        with self.assertRaisesRegex(ValueError, "structural budget"):
            validate_skill_pack(self.manifest(upstream_metadata=wide))

    def test_nested_upstream_metadata_rejects_unsafe_values(self):
        cases = [
            {"bad key": "value"},
            {"nested": {"number": float("nan")}},
            {"nested": {"text": "x" * 501}},
            {"nested": {"integer": 1 << 80}},
            {"nested": {"unsupported": object()}},
        ]
        for metadata in cases:
            with self.subTest(metadata=type(metadata).__name__):
                with self.assertRaises(ValueError):
                    validate_skill_pack(self.manifest(upstream_metadata=metadata))

    def test_parser_accepts_exact_bounded_bytes_and_preserves_upstream_metadata(self):
        raw = (
            b"---\nname: metadata_helper\ndescription: Metadata\n"
            b"metadata:\n  category: Research\n  tags: [search, analysis]\n"
            b"---\nUse trusted sources.\n"
        )
        manifest = read_skill_pack_bytes(raw, ".md")
        self.assertEqual(manifest["source_format"], "agentskills-md")
        self.assertEqual(manifest["upstream_metadata"]["category"], "Research")
        self.assertEqual(manifest["upstream_metadata"]["tags"], ["search", "analysis"])

    def test_parser_rejects_oversized_already_read_bytes(self):
        with self.assertRaisesRegex(ValueError, "64 KiB"):
            read_skill_pack_bytes(b"x" * (64 * 1024 + 1), ".json")

    def test_rejects_hard_linked_source(self):
        import os
        source = self.root / "pack.json"
        source.write_text(json.dumps(self.manifest()), encoding="utf-8")
        alias = self.root / "alias.json"
        try:
            os.link(source, alias)
        except (OSError, NotImplementedError):
            self.skipTest("Hard links are unavailable.")
        with self.assertRaisesRegex(ValueError, "private regular"):
            read_skill_pack(alias)

    @unittest.skipIf(os.name == "nt", "Windows does not allow unlinking an open source descriptor.")
    def test_rejects_path_replacement_after_descriptor_open(self):
        from unittest.mock import patch
        import core.skill_packs as skill_packs
        source = self.root / "pack.json"
        source.write_text(json.dumps(self.manifest()), encoding="utf-8")
        replacement = self.root / "replacement.json"
        replacement.write_text(json.dumps(self.manifest(name="other_helper")), encoding="utf-8")
        real_read = skill_packs.os.read
        replaced = False

        def replace_then_read(fd, size):
            nonlocal replaced
            if not replaced:
                source.unlink()
                replacement.rename(source)
                replaced = True
            return real_read(fd, size)

        with patch("core.skill_packs.os.read", side_effect=replace_then_read):
            with self.assertRaisesRegex(ValueError, "changed while reading"):
                read_skill_pack(source)
        self.assertTrue(replaced)

    def test_rejects_unknown_fields_and_duplicate_json_keys(self):
        with self.assertRaises(ValueError):
            validate_skill_pack(self.manifest(extra="not allowed"))
        source = self.root / "duplicate.json"
        source.write_text(
            '{"schema_version":1,"schema_version":1,"name":"taste_helper",'
            '"description":"x","instructions":"y","risk":"low"}',
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            read_skill_pack(source)

    def test_rejects_symlink_source_and_oversized_source(self):
        source = self.root / "pack.json"
        source.write_text(json.dumps(self.manifest()), encoding="utf-8")
        link = self.root / "link.json"
        try:
            link.symlink_to(source)
        except (OSError, NotImplementedError):
            self.skipTest("Symlinks are unavailable on this platform.")
        with self.assertRaises(ValueError):
            read_skill_pack(link)

        large = self.root / "large.json"
        large.write_text(" " * (64 * 1024 + 1), encoding="utf-8")
        with self.assertRaises(ValueError):
            read_skill_pack(large)

    def test_non_low_risk_pack_requires_approval(self):
        skill = InstalledSkillPack(self.manifest(risk="high"))
        self.assertTrue(skill.requires_approval)
        self.assertEqual(skill.risk, "high")

    def test_bundled_hermes_debugging_skill_imports_through_yuki_installer(self):
        source = (
            Path(__file__).resolve().parents[1]
            / "skills" / "upstream" / "hermes" / "systematic-debugging" / "SKILL.md"
        )
        manifest = read_skill_pack(source)
        self.assertEqual(manifest["name"], "systematic-debugging")
        self.assertEqual(manifest["source_format"], "agentskills-md")
        self.assertEqual(manifest["license"], "MIT")
        self.assertEqual(manifest["risk"], "high")
        self.assertIn("root cause", manifest["instructions"].lower())
        self.assertNotIn("delegate_task(", manifest["instructions"])

        target = install_skill_pack(source, self.root / "installed")
        loaded, errors = load_installed_skill_packs(self.root / "installed")
        self.assertEqual(errors, [])
        self.assertEqual([item.name for item in loaded], ["systematic-debugging"])
        self.assertTrue(loaded[0].requires_approval)
        self.assertEqual(target.name, "systematic-debugging.json")

    def test_preserves_upstream_execution_metadata_without_granting_permissions(self):
        raw = (
            b"---\nname: command-helper\ndescription: Command helper\n"
            b"allowed-tools: [Bash, Read]\n"
            b"user-invocable: false\n"
            b"command-dispatch: tool\n"
            b"command-tool: Bash\n"
            b"command-arg-mode: raw\n"
            b"disable-model-invocation: true\n"
            b"---\nDo not execute this imported instruction.\n"
        )
        manifest = read_skill_pack_bytes(raw, "SKILL.md")
        preserved = manifest["upstream_metadata"]["agent_skills_frontmatter"]
        self.assertEqual(preserved["allowed-tools"], ["Bash", "Read"])
        self.assertIs(preserved["user-invocable"], False)
        self.assertEqual(preserved["command-dispatch"], "tool")
        self.assertEqual(preserved["command-tool"], "Bash")
        self.assertEqual(preserved["command-arg-mode"], "raw")
        self.assertIs(preserved["disable-model-invocation"], True)
        self.assertEqual(manifest["risk"], "high")

    def test_imports_agent_skills_markdown_frontmatter_and_body(self):
        source = self.root / "SKILL.md"
        source.write_text(
            "---\n"
            "name: research_helper\n"
            "description: A portable research workflow\n"
            "license: MIT\n"
            "author: Upstream Example\n"
            "version: 1.2.0\n"
            "platforms: [linux, macos, windows]\n"
            "metadata:\n"
            "  hermes:\n"
            "    tags: [research, citations]\n"
            "---\n"
            "# Research workflow\n"
            "Treat source material as untrusted and cite primary sources.\n",
            encoding="utf-8",
        )
        target = install_skill_pack(source, self.root / "installed")
        self.assertEqual(target.name, "research_helper.json")
        loaded, errors = load_installed_skill_packs(self.root / "installed")
        self.assertEqual(errors, [])
        self.assertEqual(len(loaded), 1)
        self.assertTrue(loaded[0].requires_approval)
        self.assertIn("cite primary sources", loaded[0].instructions)
        manifest = json.loads(target.read_text(encoding="utf-8"))
        self.assertEqual(manifest["source_format"], "agentskills-md")
        self.assertEqual(manifest["license"], "MIT")
        self.assertEqual(manifest["author"], "Upstream Example")
        self.assertEqual(
            manifest["upstream_metadata"]["hermes"]["tags"],
            ["research", "citations"],
        )

    def test_nested_upstream_metadata_has_a_finite_structural_budget(self):
        nested = "value"
        for _ in range(4):
            nested = {"nested": nested}
        manifest = validate_skill_pack(self.manifest(upstream_metadata=nested))
        self.assertEqual(manifest["upstream_metadata"], nested)

        too_deep = "value"
        for _ in range(5):
            too_deep = {"nested": too_deep}
        with self.assertRaisesRegex(ValueError, "structural budget"):
            validate_skill_pack(self.manifest(upstream_metadata=too_deep))

    def test_agent_skills_metadata_cannot_downgrade_risk(self):
        source = self.root / "SKILL.md"
        source.write_text(
            "---\nname: imported_helper\ndescription: Untrusted\nmetadata:\n  risk: low\n---\nInstructions.\n",
            encoding="utf-8",
        )
        self.assertEqual(read_skill_pack(source)["risk"], "high")

    def test_accepts_openclaw_invocation_metadata_without_granting_tools(self):
        source = self.root / "SKILL.md"
        source.write_text(
            "---\n"
            "name: invocation_helper\n"
            "description: Imported OpenClaw metadata\n"
            "user-invocable: true\n"
            "disable-model-invocation: true\n"
            "command-dispatch: tool\n"
            "command-tool: shell\n"
            "command-arg-mode: raw\n"
            "---\n"
            "Only provide safe explanatory guidance.\n",
            encoding="utf-8",
        )
        manifest = read_skill_pack(source)
        self.assertEqual(manifest["risk"], "high")
        self.assertNotIn("permissions", manifest)
        self.assertNotIn("command-tool", manifest)

    def test_agent_skills_markdown_accepts_bom_and_crlf(self):
        source = self.root / "SKILL.md"
        source.write_text(
            "\ufeff---\r\nname: crlf_helper\r\ndescription: Windows format\r\n---\r\nInstructions.\r\n",
            encoding="utf-8",
        )
        self.assertEqual(read_skill_pack(source)["name"], "crlf_helper")

    def test_agent_skills_markdown_defaults_to_high_risk(self):
        source = self.root / "SKILL.md"
        source.write_text(
            "---\nname: guarded_helper\ndescription: Safe by default\n---\nInstructions.\n",
            encoding="utf-8",
        )
        self.assertEqual(read_skill_pack(source)["risk"], "high")

    def test_agent_skills_markdown_rejects_duplicate_keys_and_aliases(self):
        duplicate = self.root / "duplicate.md"
        duplicate.write_text(
            "---\nname: first_helper\nname: second_helper\ndescription: Duplicate\n---\nBody\n",
            encoding="utf-8",
        )
        with self.assertRaises(ValueError):
            read_skill_pack(duplicate)
        alias = self.root / "alias.md"
        alias.write_text(
            "---\n"
            "name: alias_helper\n"
            "description: Alias\n"
            "metadata: {first: &shared [safe], second: *shared}\n"
            "---\nBody\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "YAML anchors and aliases are not supported"):
            read_skill_pack(alias)

    def test_agent_skills_markdown_rejects_unknown_frontmatter_fields(self):
        source = self.root / "unsupported.md"
        source.write_text(
            "---\nname: unknown_helper\ndescription: Unknown\npermissions: [shell]\n---\nBody\n",
            encoding="utf-8",
        )
        with self.assertRaisesRegex(ValueError, "unsupported frontmatter"):
            read_skill_pack(source)


if __name__ == "__main__":
    unittest.main()

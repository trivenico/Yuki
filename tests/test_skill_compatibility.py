import unittest
from importlib.metadata import PackageNotFoundError

from core.skill_compatibility import build_skill_compatibility_report
from core.skill_packs import read_skill_pack_bytes
from yuki_cli import build_parser


class SkillCompatibilityReportTests(unittest.TestCase):
    def test_cli_exposes_read_only_compatibility_command(self):
        args = build_parser().parse_args(["skills", "external", "compatibility", "owner.research"])
        self.assertEqual(args.command, "skills")
        self.assertEqual(args.skill_command, "external")
        self.assertEqual(args.external_command, "compatibility")
        self.assertEqual(args.skill_id, "owner.research")

    def test_imported_manifest_inventory_prevents_false_compatible_result(self):
        report = build_skill_compatibility_report({
            "source": {
                "dependency_manifest_inventory": {
                    "status": "partial",
                    "detail": "Only direct requirement lines were inspected.",
                }
            }
        })
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"][0]["kind"], "dependency_manifest_inventory")
        self.assertEqual(report["checks"][0]["status"], "unknown")

    def test_explicit_null_manifest_inventory_is_unknown_not_omitted(self):
        report = build_skill_compatibility_report({
            "runtime_requirements": {"python": ">=3.10"},
            "source": {"dependency_manifest_inventory": None},
        }, python_version=(3, 12, 1))
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(
            [(item["kind"], item["status"]) for item in report["checks"]],
            [("python", "compatible"), ("dependency_manifest_inventory", "unknown")],
        )
        self.assertIn("Dependency manifest assessment is malformed.", report["checks"][1]["detail"])
        self.assertFalse(report["execution_performed"])
        self.assertFalse(report["dependency_installation_performed"])

    def test_partial_manifest_inventory_assesses_direct_python_packages(self):
        inventory = {
            "status": "partial",
            "detail": "Lockfile and transitive dependencies remain unresolved.",
            "declarations": [
                {"ecosystem": "python", "name": "requests", "specifier": ">=2.0"},
                {"ecosystem": "python", "name": "missing-package", "specifier": ">=1.0"},
                {"ecosystem": "npm", "name": "left-pad", "specifier": "^1.0.0"},
            ],
        }
        def installed(name):
            if name == "requests":
                return "2.31.0"
            raise PackageNotFoundError

        report = build_skill_compatibility_report(
            {"source": {"dependency_manifest_inventory": inventory}},
            package_version=installed,
        )
        checks = [item for item in report["checks"] if item["kind"] != "dependency_manifest_inventory"]
        self.assertEqual(
            [(item["kind"], item["name"], item["status"]) for item in checks],
            [
                ("manifest_package", "requests", "compatible"),
                ("manifest_package", "missing-package", "incompatible"),
                ("manifest_dependency", "left-pad", "unknown"),
            ],
        )
        self.assertEqual(report["overall"], "incompatible")
        self.assertFalse(report["execution_performed"])
        self.assertFalse(report["dependency_installation_performed"])

    def test_nested_importer_assessment_checks_pep508_python_declarations(self):
        inventory = {
            "status": "partial",
            "detail": "Pinned repository inventory.",
            "assessment": {
                "schema_version": 1,
                "status": "partial",
                "detail": "PEP 508 markers and transitive dependencies remain unresolved.",
                "declarations": [
                    {"ecosystem": "python-pep508", "name": "PyYAML", "specifier": ">=6.0"},
                    {"ecosystem": "python-pep508", "name": "missing-dist", "specifier": ">=1.0"},
                ],
                "execution_performed": False,
                "dependency_installation_performed": False,
            },
        }
        def installed(name):
            if name.lower() == "pyyaml":
                return "6.0.2"
            raise PackageNotFoundError

        report = build_skill_compatibility_report(
            {"source": {"dependency_manifest_inventory": inventory}},
            package_version=installed,
        )
        checks = [item for item in report["checks"] if item["kind"] == "manifest_package"]
        self.assertEqual(
            [(item["name"], item["status"]) for item in checks],
            [("PyYAML", "compatible"), ("missing-dist", "incompatible")],
        )
        self.assertEqual(report["overall"], "incompatible")
        self.assertFalse(report["execution_performed"])
        self.assertFalse(report["dependency_installation_performed"])

    def test_malformed_nested_assessment_does_not_fall_back_to_outer_declarations(self):
        report = build_skill_compatibility_report({
            "source": {"dependency_manifest_inventory": {
                "status": "partial",
                "assessment": None,
                "declarations": [
                    {"ecosystem": "python", "name": "missing-dist", "specifier": ">=1.0"}
                ],
            }}
        }, package_version=lambda _name: (_ for _ in ()).throw(PackageNotFoundError()))
        self.assertEqual(report["overall"], "unknown")
        self.assertFalse(any(item["kind"] == "manifest_package" for item in report["checks"]))

    def test_partial_manifest_inventory_caps_declaration_assessment(self):
        inventory = {
            "status": "partial",
            "declarations": [
                {"ecosystem": "python", "name": "requests", "specifier": ""}
                for _ in range(33)
            ],
        }
        report = build_skill_compatibility_report(
            {"source": {"dependency_manifest_inventory": inventory}},
            package_version=lambda _name: "2.31.0",
        )
        self.assertIn(
            "Too many dependency declarations; only the first 32 were assessed.",
            [item["detail"] for item in report["checks"]],
        )
        self.assertEqual(report["overall"], "unknown")

    def test_manifest_overflow_keeps_known_incompatibilities_visible(self):
        declarations = [
            {"ecosystem": "python", "name": "missing-package", "specifier": ">=1.0"}
        ] + [
            {"ecosystem": "python", "name": "requests", "specifier": ""}
            for _ in range(32)
        ]
        def installed(name):
            if name == "missing-package":
                raise PackageNotFoundError
            return "2.31.0"
        report = build_skill_compatibility_report(
            {"source": {"dependency_manifest_inventory": {
                "status": "partial", "declarations": declarations,
            }}},
            package_version=installed,
        )
        self.assertEqual(report["overall"], "incompatible")
        self.assertTrue(any(
            item["kind"] == "manifest_package"
            and item["name"] == "missing-package"
            and item["status"] == "incompatible"
            for item in report["checks"]
        ))
        self.assertTrue(any(
            item["kind"] == "dependency_manifest_declarations"
            and item["status"] == "unknown"
            for item in report["checks"]
        ))

    def test_manifest_package_without_numeric_version_is_unknown(self):
        report = build_skill_compatibility_report(
            {"source": {"dependency_manifest_inventory": {
                "status": "partial",
                "declarations": [
                    {"ecosystem": "python", "name": "requests", "specifier": ""}
                ],
            }}},
            package_version=lambda _name: "2.31.0rc1",
        )
        check = next(item for item in report["checks"] if item["kind"] == "manifest_package")
        self.assertEqual(check["status"], "unknown")
        self.assertEqual(check["detail"], "installed_version_not_numeric")

    def test_missing_declaration_is_not_misreported_as_compatible(self):
        report = build_skill_compatibility_report({})
        self.assertEqual(report["overall"], "not_declared")
        self.assertFalse(report["execution_performed"])
        self.assertFalse(report["dependency_installation_performed"])

    def test_assesses_python_platform_package_and_command_without_running_them(self):
        versions = {"requests": "2.31.0"}
        report = build_skill_compatibility_report(
            {"runtime_requirements": {
                "python": ">=3.10,<3.13",
                "platforms": ["linux", "windows"],
                "packages": {"requests": ">=2.20,<3"},
                "commands": ["git"],
            }},
            python_version=(3, 12, 1),
            system="Linux",
            package_version=lambda name: versions[name],
            command_exists=lambda name: name == "git",
        )
        self.assertEqual(report["overall"], "compatible")
        self.assertEqual({item["status"] for item in report["checks"]}, {"compatible"})
        self.assertFalse(report["execution_performed"])
        self.assertFalse(report["dependency_installation_performed"])

    def test_explicit_empty_python_version_is_unknown_not_host_fallback(self):
        report = build_skill_compatibility_report(
            {"runtime_requirements": {"python": ">=3.10"}},
            python_version=(),
        )
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"][0]["status"], "unknown")
        self.assertEqual(report["checks"][0]["detail"], "installed_version_not_numeric")

    def test_malformed_python_version_input_is_unknown_without_crashing(self):
        for invalid in ((True, 12, 1), (3, "12", 1), (3,), (3, 12, 1, 0), [3, 12, 1], (3, 1000, 1)):
            with self.subTest(python_version=invalid):
                report = build_skill_compatibility_report(
                    {"runtime_requirements": {"python": ">=3.10"}},
                    python_version=invalid,
                )
                self.assertEqual(report["overall"], "unknown")
                self.assertEqual(report["environment"]["python"], "unknown")
                self.assertEqual(report["checks"][0]["status"], "unknown")
                self.assertEqual(report["checks"][0]["detail"], "installed_version_not_numeric")

    def test_reports_missing_package_and_platform_as_incompatible(self):
        def missing(_name):
            raise PackageNotFoundError

        report = build_skill_compatibility_report(
            {"runtime_requirements": {
                "platforms": ["windows"],
                "packages": {"missing-package": ">=1.0"},
            }},
            system="Linux",
            package_version=missing,
        )
        self.assertEqual(report["overall"], "incompatible")
        self.assertEqual(
            [item["status"] for item in report["checks"]],
            ["incompatible", "incompatible"],
        )

    def test_untrusted_installed_version_metadata_is_bounded_and_unknown(self):
        report = build_skill_compatibility_report(
            {"runtime_requirements": {"packages": {"example": ">=1.0"}}},
            package_version=lambda _name: "9" * 5000,
        )
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"][0]["status"], "unknown")
        self.assertIsNone(report["checks"][0]["installed"])
        self.assertEqual(report["checks"][0]["detail"], "installed_version_not_numeric")

    def test_oversized_requirement_text_is_not_echoed_into_report(self):
        oversized = "x" * 5000
        python_report = build_skill_compatibility_report(
            {"runtime_requirements": {"python": oversized}},
            python_version=(3, 11, 0),
        )
        self.assertEqual(python_report["checks"][0]["status"], "unknown")
        self.assertIsNone(python_report["checks"][0]["declared"])

        package_report = build_skill_compatibility_report(
            {"runtime_requirements": {"packages": {"example": oversized}}},
            package_version=lambda _name: "1.0",
        )
        self.assertEqual(package_report["checks"][0]["status"], "unknown")
        self.assertIsNone(package_report["checks"][0]["declared"])

    def test_unknown_requirement_fields_are_bounded_and_truncated(self):
        long_key = "untrusted-" + ("x" * 5000)
        report = build_skill_compatibility_report(
            {"runtime_requirements": {long_key: "ignored"}},
            system="Linux",
        )
        self.assertEqual(report["overall"], "unknown")
        detail = report["checks"][0]["detail"]
        self.assertLessEqual(len(detail), 100)
        self.assertNotIn("x" * 100, detail)

    def test_excessive_requirement_field_count_is_not_enumerated(self):
        requirements = {f"unknown_{index}": "ignored" for index in range(1000)}
        report = build_skill_compatibility_report(
            {"runtime_requirements": requirements},
            system="Linux",
        )
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"][0], {
            "kind": "metadata",
            "status": "unknown",
            "detail": "runtime_requirements contains too many fields; unsupported metadata was not fully enumerated.",
        })

    def test_unsupported_pep440_syntax_is_unknown_not_guessed(self):
        report = build_skill_compatibility_report(
            {"runtime_requirements": {"python": "~=3.10"}},
            python_version=(3, 11, 0),
        )
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"][0]["status"], "unknown")

    def test_malformed_requirement_sections_fail_closed_to_unknown(self):
        report = build_skill_compatibility_report(
            {"runtime_requirements": {"platforms": ["plan9"]}},
            system="Linux",
        )
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"][0]["status"], "unknown")

    def test_incompatible_requirement_takes_precedence_over_unknown(self):
        report = build_skill_compatibility_report(
            {"runtime_requirements": {
                "python": ">=99.0",
                "packages": {"requests": "~=2.0"},
            }},
            python_version=(3, 12, 0),
            package_version=lambda _name: "2.31.0",
        )
        self.assertEqual(report["overall"], "incompatible")
        self.assertEqual(report["checks"][0]["status"], "incompatible")
        self.assertEqual(report["checks"][1]["status"], "unknown")


    def test_explicit_null_top_level_requirement_metadata_is_not_treated_as_omitted(self):
        cases = (
            ({"runtime_requirements": None}, "runtime_requirements"),
            ({"platforms": None}, "platform"),
            ({"compatibility": None}, "compatibility_note"),
        )
        for metadata, expected_kind in cases:
            with self.subTest(metadata=metadata):
                report = build_skill_compatibility_report(metadata)
                self.assertEqual(report["overall"], "unknown")
                self.assertEqual(report["checks"][0]["kind"], expected_kind)
                self.assertEqual(report["checks"][0]["status"], "unknown")

    def test_explicit_null_direct_metadata_does_not_fall_back_to_upstream(self):
        report = build_skill_compatibility_report({
            "runtime_requirements": None,
            "upstream_metadata": {
                "runtime_requirements": {"python": ">=3.10"},
            },
        })
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"][0]["kind"], "runtime_requirements")

    def test_explicit_null_requirement_sections_are_reported_unknown(self):
        for requirements, expected_kind in (
            ({"python": None}, "python"),
            ({"platforms": None}, "platform"),
            ({"packages": None}, "packages"),
            ({"commands": None}, "commands"),
        ):
            with self.subTest(requirements=requirements):
                report = build_skill_compatibility_report({
                    "runtime_requirements": requirements,
                })
                self.assertEqual(report["overall"], "unknown")
                self.assertEqual(report["checks"][0]["kind"], expected_kind)
                self.assertEqual(report["checks"][0]["status"], "unknown")

    def test_explicit_null_runtime_platforms_do_not_fall_back_to_top_level(self):
        report = build_skill_compatibility_report(
            {
                "platforms": ["linux"],
                "runtime_requirements": {"platforms": None},
            },
            system="Linux",
        )
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"], [{
            "kind": "platform",
            "status": "unknown",
            "detail": "Platform declaration is malformed or contains unsupported values.",
        }])

    def test_explicit_empty_platform_is_unknown_not_host_fallback(self):
        report = build_skill_compatibility_report(
            {"runtime_requirements": {"platforms": ["linux", "windows"]}},
            system="",
        )
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"][0]["status"], "unknown")

    def test_malformed_platform_input_is_reported_unknown(self):
        report = build_skill_compatibility_report(
            {"runtime_requirements": {"platforms": ["linux"]}},
            system=[],
        )
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"][0]["status"], "unknown")

    def test_unknown_host_platform_is_not_misreported_as_incompatible(self):
        report = build_skill_compatibility_report(
            {"runtime_requirements": {"platforms": ["linux", "windows"]}},
            system="Plan9",
        )
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"], [{
            "kind": "platform",
            "declared": ["linux", "windows"],
            "status": "unknown",
            "detail": "Current platform could not be identified safely.",
        }])

    def test_omitted_optional_commands_do_not_create_unknown_check(self):
        report = build_skill_compatibility_report(
            {"runtime_requirements": {"python": ">=3.10"}},
            python_version=(3, 12, 1),
        )
        self.assertEqual(report["overall"], "compatible")
        self.assertEqual(
            [(item["kind"], item["status"]) for item in report["checks"]],
            [("python", "compatible")],
        )

    def test_command_lookup_failure_is_reported_unknown(self):
        def unavailable(_name):
            raise OSError("PATH lookup failed")

        report = build_skill_compatibility_report(
            {"runtime_requirements": {"commands": ["git"]}},
            command_exists=unavailable,
        )
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"], [{
            "kind": "command",
            "name": "git",
            "status": "unknown",
            "detail": "Command availability could not be assessed.",
        }])
        self.assertFalse(report["execution_performed"])
        self.assertFalse(report["dependency_installation_performed"])

    def test_skill_markdown_platforms_are_preserved_and_assessed(self):
        raw = (
            b"---\nname: platform-helper\ndescription: Platform helper\n"
            b"platforms:\n  - linux\n  - windows\n---\n"
            b"Use the platform-specific workflow.\n"
        )
        pack = read_skill_pack_bytes(raw, "SKILL.md")
        self.assertEqual(pack["platforms"], ["linux", "windows"])
        report = build_skill_compatibility_report(pack, system="Linux")
        self.assertEqual(report["overall"], "compatible")
        self.assertEqual(report["checks"][0]["kind"], "platform")
        self.assertEqual(report["checks"][0]["status"], "compatible")

    def test_unsupported_agent_skills_invocation_metadata_is_incomplete(self):
        report = build_skill_compatibility_report({
            "upstream_metadata": {
                "agent_skills_frontmatter": {
                    "allowed-tools": ["Bash", "Read"],
                    "user-invocable": False,
                    "command-dispatch": "tool",
                    "command-tool": "Bash",
                    "command-arg-mode": "raw",
                    "disable-model-invocation": True,
                },
            },
        })
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"], [{
            "kind": "agent_skills_frontmatter",
            "status": "unknown",
            "detail": (
                "The skill declares upstream tool or invocation semantics that "
                "Yuki does not yet enforce; compatibility is incomplete."
            ),
        }])
        self.assertFalse(report["execution_performed"])
        self.assertFalse(report["dependency_installation_performed"])

    def test_free_form_compatibility_note_is_not_claimed_as_verified(self):
        report = build_skill_compatibility_report(
            {"compatibility": "Requires a browser with a logged-in session."},
            system="Linux",
        )
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"][0]["kind"], "compatibility_note")
        self.assertEqual(report["checks"][0]["status"], "unknown")

    def test_direct_skill_markdown_runtime_requirements_are_preserved_and_assessed(self):
        raw = (
            b'---\nname: runtime-helper\ndescription: Runtime helper\n'
            b'runtime_requirements:\n  python: ">=3.10,<3.13"\n'
            b'  platforms:\n    - linux\n    - windows\n'
            b'  packages:\n    requests: ">=2.20,<3"\n'
            b'  commands:\n    - git\n---\n'
            b'Use the declared runtime requirements.\n'
        )
        pack = read_skill_pack_bytes(raw, "SKILL.md")
        self.assertEqual(pack["runtime_requirements"]["python"], ">=3.10,<3.13")
        report = build_skill_compatibility_report(
            pack,
            python_version=(3, 12, 1),
            system="Linux",
            package_version=lambda _name: "2.31.0",
            command_exists=lambda _name: True,
        )
        self.assertEqual(report["overall"], "compatible")
        self.assertEqual(
            {item["kind"] for item in report["checks"]},
            {"python", "platform", "package", "command"},
        )
        self.assertFalse(report["execution_performed"])
        self.assertFalse(report["dependency_installation_performed"])

    def test_malformed_direct_runtime_requirements_are_rejected_at_import(self):
        raw = (
            b'---\nname: runtime-helper\ndescription: Runtime helper\n'
            b'runtime_requirements: ["not-a-mapping"]\n---\n'
            b'Use the declared runtime requirements.\n'
        )
        with self.assertRaisesRegex(ValueError, "runtime requirements"):
            read_skill_pack_bytes(raw, "SKILL.md")

    def test_node_runtime_requirement_is_assessed_only_from_trusted_host_version(self):
        metadata = {"runtime_requirements": {"node": ">=20.0,<23.0"}}
        unknown = build_skill_compatibility_report(metadata)
        self.assertEqual(unknown["overall"], "unknown")
        self.assertEqual(unknown["checks"][0]["kind"], "node")
        self.assertEqual(unknown["checks"][0]["status"], "unknown")

        compatible = build_skill_compatibility_report(metadata, node_version=(22, 12, 0))
        self.assertEqual(compatible["overall"], "compatible")
        self.assertEqual(compatible["environment"]["node"], "22.12.0")
        self.assertEqual(compatible["checks"][0]["status"], "compatible")

        incompatible = build_skill_compatibility_report(metadata, node_version=(23, 0, 0))
        self.assertEqual(incompatible["overall"], "incompatible")
        self.assertEqual(incompatible["checks"][0]["status"], "incompatible")
        self.assertFalse(compatible["execution_performed"])
        self.assertFalse(compatible["dependency_installation_performed"])

    def test_node_runtime_accepts_common_whitespace_conjunctions(self):
        report = build_skill_compatibility_report(
            {"runtime_requirements": {"node": ">=20 <23"}},
            node_version=(22, 1, 0),
        )
        self.assertEqual(report["overall"], "compatible")
        self.assertEqual(report["checks"][0]["status"], "compatible")

    def test_manifest_node_runtime_uses_numeric_constraints_and_unknown_for_npm_semver(self):
        report = build_skill_compatibility_report(
            {"source": {"dependency_manifest_inventory": {
                "status": "partial",
                "declarations": [
                    {"ecosystem": "node-runtime", "name": "node", "specifier": ">=20.0,<23.0"},
                    {"ecosystem": "node-runtime", "name": "node", "specifier": "^20.0.0"},
                ],
            }}},
            node_version=(22, 1, 0),
        )
        runtime_checks = [item for item in report["checks"] if item["kind"] == "manifest_runtime"]
        self.assertEqual([item["status"] for item in runtime_checks], ["compatible", "unknown"])
        self.assertFalse(report["execution_performed"])
        self.assertFalse(report["dependency_installation_performed"])

    def test_unsupported_runtime_marker_ecosystems_remain_unknown(self):
        report = build_skill_compatibility_report(
            {"source": {"dependency_manifest_inventory": {
                "status": "partial",
                "declarations": [
                    {"ecosystem": "ruby-runtime", "name": "ruby", "specifier": "==3.3.1"},
                    {"ecosystem": "java-runtime", "name": "java", "specifier": "==21.0.2"},
                    {"ecosystem": "go-runtime", "name": "go", "specifier": "==1.23.4"},
                ],
            }}},
        )
        checks = [item for item in report["checks"] if item["kind"] == "manifest_dependency"]
        self.assertEqual([item["status"] for item in checks], ["unknown", "unknown", "unknown"])
        self.assertEqual(report["overall"], "unknown")
        self.assertFalse(report["execution_performed"])
        self.assertFalse(report["dependency_installation_performed"])

    def test_runtime_requirements_in_upstream_metadata_are_assessed(self):
        report = build_skill_compatibility_report(
            {"upstream_metadata": {
                "runtime_requirements": {"python": ">=3.10"},
            }},
            python_version=(3, 12, 1),
        )
        self.assertEqual(report["overall"], "compatible")
        self.assertEqual(report["checks"][0]["kind"], "python")

    def test_unknown_declared_platform_is_unknown_not_compatible(self):
        report = build_skill_compatibility_report(
            {"platforms": ["plan9"]},
            system="Plan9",
        )
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"][0]["status"], "unknown")

    def test_invalid_package_name_is_not_queried(self):
        def should_not_run(_name):
            self.fail("invalid package name must not be queried")
        report = build_skill_compatibility_report(
            {"runtime_requirements": {"packages": {"../bad": ">=1.0"}}},
            package_version=should_not_run,
        )
        self.assertEqual(report["overall"], "unknown")


    def test_oversized_invalid_dependency_names_are_bounded_in_report(self):
        oversized = "bad name " + ("x" * 5000)
        report = build_skill_compatibility_report(
            {"runtime_requirements": {
                "packages": {oversized: ">=1.0"},
                "commands": [oversized],
            }},
            package_version=lambda _name: "1.0",
        )
        self.assertEqual(report["overall"], "unknown")
        for item in report["checks"]:
            self.assertEqual(item["status"], "unknown")
            self.assertLessEqual(len(item["name"]), 128)

    def test_non_string_requirement_names_are_never_stringified(self):
        class HostileKey:
            def __str__(self):
                raise AssertionError("untrusted metadata must not be stringified")

        hostile = HostileKey()
        report = build_skill_compatibility_report(
            {"runtime_requirements": {
                "packages": {hostile: ">=1.0", "requests": ">=2.0"},
                "commands": [hostile],
            }},
            package_version=lambda _name: "2.31.0",
        )
        self.assertEqual(report["overall"], "unknown")
        package_checks = [item for item in report["checks"] if item["kind"] == "package"]
        command_checks = [item for item in report["checks"] if item["kind"] == "command"]
        self.assertEqual(package_checks[0]["name"], "<non-string>")
        self.assertEqual(package_checks[0]["status"], "unknown")
        self.assertEqual(command_checks[0]["name"], "<non-string>")
        self.assertEqual(command_checks[0]["status"], "unknown")



    def test_explicit_null_metadata_does_not_fall_back_to_upstream_declarations(self):
        report = build_skill_compatibility_report(
            {
                "platforms": None,
                "compatibility": None,
                "runtime_requirements": {"platforms": None},
                "upstream_metadata": {
                    "platforms": ["linux"],
                    "compatibility": "Requires a supported browser.",
                    "runtime_requirements": {
                        "platforms": ["linux", "windows"],
                    },
                },
            },
            system="Linux",
        )
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(
            [(item["kind"], item["status"]) for item in report["checks"]],
            [("platform", "unknown"), ("compatibility_note", "unknown")],
        )

    def test_explicit_empty_platform_declaration_does_not_fall_back(self):
        report = build_skill_compatibility_report(
            {
                "platforms": [],
                "upstream_metadata": {"platforms": ["linux"]},
            },
            system="Linux",
        )
        self.assertEqual(report["overall"], "unknown")
        self.assertEqual(report["checks"][0]["status"], "unknown")



    def test_manifest_python_runtime_constraint_is_assessed_conservatively(self):
        def report_for(specifier, version=(3, 12, 1)):
            return build_skill_compatibility_report(
                {"source": {"dependency_manifest_inventory": {
                    "status": "unknown",
                    "declarations": [{
                        "ecosystem": "python-runtime",
                        "name": "python",
                        "specifier": specifier,
                    }],
                }}},
                python_version=version,
            )

        compatible = report_for(">=3.10,<3.13")
        check = next(item for item in compatible["checks"] if item["kind"] == "manifest_runtime")
        self.assertEqual(check["status"], "compatible")
        self.assertEqual(check["installed"], "3.12.1")

        incompatible = report_for(">=3.13")
        check = next(item for item in incompatible["checks"] if item["kind"] == "manifest_runtime")
        self.assertEqual(check["status"], "incompatible")
        self.assertEqual(incompatible["overall"], "incompatible")

        unsupported = report_for("~=3.10")
        check = next(item for item in unsupported["checks"] if item["kind"] == "manifest_runtime")
        self.assertEqual(check["status"], "unknown")
        self.assertEqual(check["detail"], "unsupported_version_specifier")

    def test_manifest_python_runtime_with_unknown_host_version_stays_unknown(self):
        report = build_skill_compatibility_report(
            {"source": {"dependency_manifest_inventory": {
                "status": "unknown",
                "declarations": [{
                    "ecosystem": "python-runtime",
                    "name": "python",
                    "specifier": ">=3.10",
                }],
            }}},
            python_version=(),
        )
        check = next(item for item in report["checks"] if item["kind"] == "manifest_runtime")
        self.assertEqual(check["status"], "unknown")
        self.assertEqual(check["detail"], "installed_version_not_numeric")

if __name__ == "__main__":
    unittest.main()

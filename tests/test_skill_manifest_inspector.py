"""Security tests for bounded, read-only dependency manifest inspection."""
import hashlib
import json
import unittest
from core.skill_manifest_inspector import inspect_dependency_manifests


def entry(path, raw, mode="100644", kind="blob"):
    sha = hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest()
    return {"path": path, "type": kind, "mode": mode, "sha": sha, "size": len(raw)}, sha


class SkillManifestInspectorTests(unittest.TestCase):
    def inspect(self, entries, blobs):
        calls = []
        def fetch(sha, size):
            calls.append(sha)
            raw = blobs[sha]
            self.assertEqual(len(raw), size)
            return raw
        return inspect_dependency_manifests(entries, skill_directory="skills/demo", fetch_blob=fetch), calls

    def test_simple_python_requirements_and_blob_provenance(self):
        raw = b"requests>=2.30,<3\nPyYAML==6.0.3\n"
        item, sha = entry("skills/demo/requirements.txt", raw)
        result, calls = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "partial")
        self.assertEqual([x["name"] for x in result["declarations"]], ["requests", "PyYAML"])
        self.assertTrue(all(x["blob_sha"] == sha for x in result["declarations"]))
        self.assertEqual(calls, [sha])
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

    def test_requirements_overflow_preserves_bounded_known_declarations(self):
        raw = ("known-package>=2.0\n" + "".join(
            f"package-{index}>=1.0\n" for index in range(256)
        )).encode("utf-8")
        item, sha = entry("skills/demo/requirements.txt", raw)
        result, calls = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(len(result["declarations"]), 256)
        self.assertEqual(result["declarations"][0]["name"], "known-package")
        self.assertEqual(calls, [sha])
        self.assertFalse(result["execution_performed"])

    def test_requirements_line_limit_preserves_bounded_prefix(self):
        raw = ("known-package>=2.0\n" + "# comment\n" * 2000).encode("utf-8")
        item, sha = entry("skills/demo/requirements.txt", raw)
        result, calls = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual([item["name"] for item in result["declarations"]], ["known-package"])
        self.assertEqual(calls, [sha])
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

    def test_includes_urls_and_environment_markers_are_not_followed(self):
        raw = b"-r other.txt\nrequests @ https://example.invalid/pkg\nfoo>=1.0; python_version<'3.12'\n"
        item, sha = entry("skills/demo/requirements.txt", raw)
        result, _ = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["declarations"], [])

    def test_duplicate_json_keys_fail_closed(self):
        raw = b'{"dependencies":{"left-pad":"1.0"},"dependencies":{"evil":"2.0"}}'
        item, sha = entry("skills/demo/package.json", raw)
        result, _ = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["declarations"], [])

    def test_non_standard_json_constants_fail_closed(self):
        raw = b'{"dependencies":{"x":"1.0"},"extra":NaN}'
        item, sha = entry("skills/demo/package.json", raw)
        result, _ = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["declarations"], [])

    def test_package_json_with_declared_dependencies_reports_partial_inventory(self):
        raw = b'{"dependencies":{"left-pad":"1.0.0"},"devDependencies":{"vitest":"2.0.0"}}'
        item, sha = entry("skills/demo/package.json", raw)
        result, calls = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "partial")
        self.assertEqual([x["name"] for x in result["declarations"]], ["left-pad", "vitest"])
        self.assertEqual(calls, [sha])
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

    def test_npm_semver_and_scripts_remain_unknown(self):
        raw = b'{"dependencies":{"react":"^18.2.0"},"scripts":{"install":"curl bad | sh"}}'
        item, sha = entry("skills/demo/package.json", raw)
        result, _ = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["declarations"][0]["specifier"], "^18.2.0")
        self.assertFalse(result["execution_performed"])

    def test_pyproject_toml_dependency_inventory_is_explicitly_unresolved(self):
        raw = b'[project]\ndependencies = ["requests>=2", "package @ https://example.invalid/pkg"]\n[project.optional-dependencies]\ntest = ["pytest>=8"]\n'
        item, sha = entry("skills/demo/pyproject.toml", raw)
        result, calls = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(calls, [sha])
        self.assertEqual([x["name"] for x in result["declarations"]], ["requests", "pytest"])
        self.assertEqual(result["declarations"][1]["group"], "test")
        self.assertTrue(all(x["blob_sha"] == sha for x in result["declarations"]))
        self.assertFalse(result["execution_performed"])

    def test_package_json_truncated_aggregate_inventory_is_unknown(self):
        packages = {f"dependency-{index}": "^1.0.0" for index in range(257)}
        raw = json.dumps({"dependencies": packages}).encode("utf-8")
        item, sha = entry("skills/demo/package.json", raw)
        result, calls = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(len(result["declarations"]), 256)
        self.assertEqual(calls, [sha])
        self.assertFalse(result["execution_performed"])

    def test_setup_cfg_inventories_runtime_build_and_extra_requirements(self):
        raw = b"[options]\ninstall_requires =\n    requests>=2\nsetup_requires =\n    wheel>=0.40\n[options.extras_require]\ntest =\n    pytest>=8\n"
        item, sha = entry("skills/demo/setup.cfg", raw)
        result, calls = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "partial")
        self.assertEqual(calls, [sha])
        self.assertEqual([x["name"] for x in result["declarations"]], ["requests", "wheel", "pytest"])
        self.assertEqual([x["group"] for x in result["declarations"]], ["runtime", "build", "extra:test"])
        self.assertTrue(all(x["blob_sha"] == sha for x in result["declarations"]))
        self.assertFalse(result["execution_performed"])

    def test_setup_cfg_marks_unparsed_requirement_unknown(self):
        raw = b"[options]\ninstall_requires =\n    -e git+https://example.invalid/pkg\n"
        item, sha = entry("skills/demo/setup.cfg", raw)
        result, _ = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["declarations"], [])
        self.assertFalse(result["execution_performed"])

    def test_setup_cfg_direct_urls_and_markers_are_unknown(self):
        raw = b"[options]\ninstall_requires =\n    package @ https://example.invalid/pkg\n    requests>=2; python_version<'3.12'\n"
        item, sha = entry("skills/demo/setup.cfg", raw)
        result, calls = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["declarations"], [])
        self.assertEqual(calls, [sha])
        self.assertFalse(result["execution_performed"])

    def test_pyproject_markers_and_direct_urls_are_unknown(self):
        raw = b"[project]\ndependencies=['requests>=2; python_version<3.12', 'package @ https://example.invalid/pkg']\n"
        item, sha = entry("skills/demo/pyproject.toml", raw)
        result, calls = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["declarations"], [])
        self.assertEqual(calls, [sha])
        self.assertFalse(result["execution_performed"])

    def test_malformed_or_duplicate_setup_cfg_fails_closed(self):
        for raw in (b"[options\ninstall_requires = requests", b"[options]\ninstall_requires = requests\ninstall_requires = evil"):
            item, sha = entry("skills/demo/setup.cfg", raw)
            result, _ = self.inspect([item], {sha: raw})
            self.assertEqual(result["status"], "unknown")
            self.assertEqual(result["declarations"], [])

    def test_pyproject_unparseable_requirement_fails_closed(self):
        raw = b"[project]\nname='demo'\nversion='1.0'\ndependencies=['https://example.invalid/pkg.whl']\n"
        item, sha = entry("skills/demo/pyproject.toml", raw)
        result, calls = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["declarations"], [])
        self.assertEqual(calls, [sha])
        self.assertFalse(result["execution_performed"])

    def test_malformed_or_duplicate_pyproject_toml_fails_closed(self):
        for raw in (b"[project\ndependencies=[]", b"[project]\ndependencies=[]\ndependencies=[]"):
            item, sha = entry("skills/demo/pyproject.toml", raw)
            result, _ = self.inspect([item], {sha: raw})
            self.assertEqual(result["status"], "unknown")
            self.assertEqual(result["declarations"], [])

    def test_unsafe_and_out_of_scope_paths_are_ignored(self):
        unsafe, _ = entry("skills/demo/../requirements.txt", b"x==1.0")
        other, _ = entry("skills/other/requirements.txt", b"y==1.0")
        result, calls = self.inspect([unsafe, other], {})
        self.assertEqual(result["status"], "not_detected")
        self.assertEqual(calls, [])

    def test_manifest_count_is_bounded(self):
        entries, blobs = [], {}
        for index in range(33):
            raw = b"pkg==1.0"
            item, sha = entry(f"skills/demo/requirements-{index}.txt", raw)
            entries.append(item)
            blobs[sha] = raw
        result, calls = self.inspect(entries, blobs)
        self.assertEqual(len(calls), 32)
        self.assertEqual(result["status"], "unknown")
        self.assertTrue(any(x["reason"] == "manifest_count_limit" for x in result["unresolved"]))

    def test_invalid_blob_metadata_is_rejected_without_fetch(self):
        calls = []
        entries = [
            {"path": "skills/demo/requirements.txt", "type": "blob", "mode": "100644",
             "sha": "A" * 40, "size": 10},
            {"path": "skills/demo/package.json", "type": "blob", "mode": "100644",
             "sha": "b" * 40, "size": True},
        ]
        result = inspect_dependency_manifests(
            entries, skill_directory="skills/demo",
            fetch_blob=lambda sha, size: calls.append((sha, size)) or b"x" * size,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(calls, [])
        self.assertEqual(
            {item["reason"] for item in result["unresolved"]},
            {"invalid_blob_metadata"},
        )

    def test_blob_size_mismatch_fails_closed(self):
        item, _sha = entry("skills/demo/requirements.txt", b"requests>=2")
        result = inspect_dependency_manifests(
            [item], skill_directory="skills/demo",
            fetch_blob=lambda _sha, _size: b"short",
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["manifests"], [])
        self.assertEqual(result["declarations"], [])
        self.assertEqual(
            result["unresolved"][0]["reason"],
            "blob_fetch_or_verification_failed",
        )
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

    def test_aggregate_manifest_byte_limit_stops_further_fetches(self):
        raw = b"requests>=2"
        first, first_sha = entry("skills/demo/requirements-a.txt", raw)
        second, second_sha = entry("skills/demo/requirements-b.txt", raw)
        # Keep the public per-file limit intact while exercising aggregate
        # accounting without allocating a multi-megabyte test fixture.
        from unittest.mock import patch
        from core import skill_manifest_inspector
        with patch.object(skill_manifest_inspector, "MAX_TOTAL_BYTES", len(raw)):
            calls = []
            blobs = {first_sha: raw, second_sha: raw}
            result = inspect_dependency_manifests(
                [second, first], skill_directory="skills/demo",
                fetch_blob=lambda sha, size: calls.append(sha) or blobs[sha],
            )
        self.assertEqual(calls, [first_sha])
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["bytes_inspected"], len(raw))
        self.assertEqual(result["unresolved"][0]["reason"], "aggregate_size_limit")

    def test_executable_and_symlink_entries_are_not_fetched(self):
        executable, _ = entry("skills/demo/requirements.txt", b"x==1.0", mode="100755")
        symlink, _ = entry("skills/demo/vendor/requirements-dev.txt", b"x==1.0", mode="120000")
        result, calls = self.inspect([executable, symlink], {})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(calls, [])


    def test_pyproject_preserves_python_runtime_and_build_requirements_as_unresolved(self):
        raw = (
            b'[build-system]\nrequires = ["setuptools>=69", "wheel>=0.43"]\n'
            b'build-backend = "setuptools.build_meta"\n'
            b'[project]\nrequires-python = ">=3.10,<4"\n'
            b'dependencies = ["requests>=2"]\n'
        )
        item, sha = entry("skills/demo/pyproject.toml", raw)
        result, calls = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(calls, [sha])
        runtime = [x for x in result["declarations"] if x["ecosystem"] == "python-runtime"]
        self.assertEqual(runtime, [{
            "ecosystem": "python-runtime", "name": "python",
            "specifier": ">=3.10,<4", "group": "runtime",
            "source_path": item["path"], "blob_sha": sha,
        }])
        build = [x for x in result["declarations"] if x["group"] == "build-system"]
        self.assertEqual([x["name"] for x in build], ["setuptools", "wheel"])
        self.assertTrue(all(x["blob_sha"] == sha for x in result["declarations"]))
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

    def test_package_json_node_engine_is_assessable_without_npm_engine_semantics(self):
        raw = b'{"engines":{"node":">=20 <23"}}'
        item, sha = entry("skills/demo/package.json", raw)
        result, calls = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["declarations"], [{
            "ecosystem": "node-runtime", "name": "node",
            "specifier": ">=20 <23", "group": "engines",
            "source_path": item["path"], "blob_sha": sha,
        }])
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

    def test_package_json_preserves_node_engines_and_package_manager_as_unresolved(self):
        raw = (
            b'{"engines":{"node":">=20 <23","npm":">=10"},'
            b'"packageManager":"pnpm@9.1.0",'
            b'"dependencies":{"react":"^18.2.0"}}'
        )
        item, sha = entry("skills/demo/package.json", raw)
        result, calls = self.inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(calls, [sha])
        declarations = result["declarations"]
        self.assertIn({
            "ecosystem": "node-runtime", "name": "node",
            "specifier": ">=20 <23", "group": "engines",
            "source_path": item["path"], "blob_sha": sha,
        }, declarations)
        self.assertIn({
            "ecosystem": "npm-runtime", "name": "npm",
            "specifier": ">=10", "group": "engines",
            "source_path": item["path"], "blob_sha": sha,
        }, declarations)
        self.assertIn({
            "ecosystem": "javascript-package-manager", "name": "packageManager",
            "specifier": "pnpm@9.1.0", "group": "package-manager",
            "source_path": item["path"], "blob_sha": sha,
        }, declarations)
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])


if __name__ == "__main__":
    unittest.main()


class RuntimeMarkerInspectionTests(unittest.TestCase):
    def test_runtime_markers_inventory_exact_pins_and_leave_container_files_unknown(self):
        markers = {
            "skills/demo/.python-version": b"3.12.1\n",
            "skills/demo/.nvmrc": b"v20.10.0\n",
            "skills/demo/.tool-versions": b"python 3.12.1\nnodejs 20.11.0\n",
            "skills/demo/Dockerfile.production": b"FROM python:3.12-slim\n",
            "skills/demo/compose.yaml": b"services: {}\n",
            "skills/demo/runtime.txt": b"python-3.12.1\n",
        }
        entries, blobs = [], {}
        for path, raw in markers.items():
            item, sha = entry(path, raw)
            entries.append(item)
            blobs[sha] = raw
        calls = []
        def fetch(sha, size):
            calls.append(sha)
            return blobs[sha]
        result = inspect_dependency_manifests(
            entries, skill_directory="skills/demo", fetch_blob=fetch,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(len(calls), 3)
        self.assertEqual(
            {item["path"] for item in result["unresolved"]},
            {"skills/demo/Dockerfile.production", "skills/demo/compose.yaml", "skills/demo/runtime.txt"},
        )
        self.assertEqual(
            {(item["ecosystem"], item["specifier"]) for item in result["declarations"]},
            {
                ("python-runtime", "==3.12.1"),
                ("node-runtime", "==20.10.0"),
                ("node-runtime", "==20.11.0"),
                ("python-runtime", "==3.12.1"),
            },
        )
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

    def test_ruby_java_and_go_runtime_markers_are_preserved_but_not_claimed_compatible(self):
        markers = {
            "skills/demo/.ruby-version": b"3.3.1\n",
            "skills/demo/.java-version": b"21.0.2\n",
            "skills/demo/.go-version": b"v1.23.4\n",
            "skills/demo/.tool-versions": b"ruby 3.3.1\njava 21.0.2\ngolang 1.23.4\n",
        }
        entries, blobs = [], {}
        for path, raw in markers.items():
            item, sha = entry(path, raw)
            entries.append(item)
            blobs[sha] = raw
        result, calls = SkillManifestInspectorTests().inspect(entries, blobs)
        self.assertEqual(len(calls), 4)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(
            {(item["ecosystem"], item["specifier"]) for item in result["declarations"]},
            {
                ("ruby-runtime", "==3.3.1"),
                ("java-runtime", "==21.0.2"),
                ("go-runtime", "==1.23.4"),
                ("ruby-runtime", "==3.3.1"),
                ("java-runtime", "==21.0.2"),
                ("go-runtime", "==1.23.4"),
            },
        )
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

    def test_tool_versions_conflicting_runtime_pins_remain_unknown(self):
        raw = b"ruby 3.3.1\nruby 3.2.0\njava 21.0.2\n"
        item, sha = entry("skills/demo/.tool-versions", raw)
        result, calls = SkillManifestInspectorTests().inspect([item], {sha: raw})
        self.assertEqual(calls, [sha])
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(
            [item["specifier"] for item in result["declarations"] if item["ecosystem"] == "ruby-runtime"],
            ["==3.3.1", "==3.2.0"],
        )
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

    def test_conflicting_pins_across_runtime_marker_files_remain_unknown(self):
        markers = {
            "skills/demo/.nvmrc": b"20.10.0\n",
            "skills/demo/.node-version": b"20.11.0\n",
        }
        entries, blobs = [], {}
        for path, raw in markers.items():
            item, sha = entry(path, raw)
            entries.append(item)
            blobs[sha] = raw
        result, calls = SkillManifestInspectorTests().inspect(entries, blobs)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["status"], "unknown")
        self.assertTrue(any(
            item["reason"] == "conflicting_runtime_pins" and item["runtime"] == "node"
            for item in result["unresolved"]
        ))
        self.assertEqual(
            {item["specifier"] for item in result["declarations"]},
            {"==20.10.0", "==20.11.0"},
        )
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

    def test_runtime_marker_aliases_and_ranges_remain_unknown(self):
        markers = {
            "skills/demo/.nvmrc": b"lts/*\n",
            "skills/demo/.python-version": b"3.12\n3.11\n",
        }
        entries, blobs = [], {}
        for path, raw in markers.items():
            item, sha = entry(path, raw)
            entries.append(item)
            blobs[sha] = raw
        result, calls = SkillManifestInspectorTests().inspect(entries, blobs)
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["declarations"], [])
        self.assertTrue(all(item["status"] == "unknown" for item in result["manifests"]))
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])


class DynamicProjectMetadataTests(unittest.TestCase):
    def test_pyproject_pep735_simple_requirements_are_preserved_as_metadata(self):
        raw = b"""
[project]
name = "demo"

[dependency-groups]
dev = ["pytest>=8", "ruff==0.9.0"]
test = ["coverage>=7"]
"""
        item, sha = entry("skills/demo/pyproject.toml", raw)
        result = inspect_dependency_manifests(
            [item], skill_directory="skills/demo",
            fetch_blob=lambda _sha, _size: raw,
        )
        self.assertEqual(result["status"], "partial")
        self.assertEqual(
            {(d["name"], d["specifier"], d["group"]) for d in result["declarations"]},
            {
                ("pytest", ">=8", "dependency-group:dev"),
                ("ruff", "==0.9.0", "dependency-group:dev"),
                ("coverage", ">=7", "dependency-group:test"),
            },
        )
        self.assertEqual(result["declarations"][0]["blob_sha"], sha)
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

    def test_pyproject_pep735_include_group_reference_remains_unresolved(self):
        raw = b"""
[project]
name = "demo"

[dependency-groups]
dev = ["pytest>=8", {include-group = "test"}]
test = ["coverage>=7"]
"""
        item, _sha = entry("skills/demo/pyproject.toml", raw)
        result = inspect_dependency_manifests(
            [item], skill_directory="skills/demo",
            fetch_blob=lambda _sha, _size: raw,
        )
        self.assertEqual(result["status"], "partial")
        self.assertIn("pytest", {d["name"] for d in result["declarations"]})
        self.assertIn("coverage", {d["name"] for d in result["declarations"]})
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

    def test_pyproject_pep735_cycles_and_missing_groups_remain_unknown(self):
        cases = (
            b'[dependency-groups]\na = ["pytest>=8", {include-group = "b"}]\nb = [{include-group = "a"}]\n',
            b'[dependency-groups]\na = ["pytest>=8", {include-group = "missing"}]\n',
        )
        for raw in cases:
            with self.subTest(raw=raw):
                item, _sha = entry("skills/demo/pyproject.toml", raw)
                result = inspect_dependency_manifests(
                    [item], skill_directory="skills/demo",
                    fetch_blob=lambda _sha, _size: raw,
                )
                self.assertEqual(result["status"], "unknown")
                self.assertIn("pytest", {d["name"] for d in result["declarations"]})
                self.assertFalse(result["execution_performed"])
                self.assertFalse(result["dependency_installation_performed"])

    def test_pyproject_pep735_dependency_groups_are_reported_unknown(self):
        raw = b"""
[project]
name = "demo"

[dependency-groups]
dev = ["pytest>=8"]
test = ["coverage>=7"]
"""
        item, _sha = entry("skills/demo/pyproject.toml", raw)
        result = inspect_dependency_manifests(
            [item], skill_directory="skills/demo",
            fetch_blob=lambda _sha, _size: raw,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["manifests"][0]["status"], "unknown")
        self.assertIn(
            {"path": "skills/demo/pyproject.toml", "blob_sha": item["sha"],
             "reason": "unsupported_or_malformed_contents"},
            result["unresolved"],
        )
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

    def test_pyproject_poetry_dependency_tables_are_reported_unknown(self):
        raw = b"""
[tool.poetry]
name = "demo"

[tool.poetry.dependencies]
python = "^3.11"
requests = "^2.31"

[tool.poetry.group.dev.dependencies]
pytest = "^8"
"""
        item, _sha = entry("skills/demo/pyproject.toml", raw)
        result = inspect_dependency_manifests(
            [item], skill_directory="skills/demo",
            fetch_blob=lambda _sha, _size: raw,
        )
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["manifests"][0]["status"], "unknown")
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

    def test_pyproject_dynamic_dependency_metadata_is_reported_unknown(self):
        raw = (
            b'[build-system]\nrequires = ["setuptools>=69"]\n'
            b'build-backend = "setuptools.build_meta"\n'
            b'[project]\nname = "dynamic-demo"\n'
            b'dynamic = ["dependencies", "optional-dependencies"]\n'
            b'[tool.example]\n'
        )
        item, sha = entry("skills/demo/pyproject.toml", raw)
        result, calls = SkillManifestInspectorTests().inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(calls, [sha])
        self.assertTrue(any(item["group"] == "build-system" for item in result["declarations"]))
        self.assertEqual(result["manifests"][0]["status"], "unknown")
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

    def test_malformed_pyproject_dynamic_field_is_reported_unknown(self):
        raw = b'[project]\nname = "dynamic-demo"\ndynamic = "dependencies"\n'
        item, sha = entry("skills/demo/pyproject.toml", raw)
        result, _ = SkillManifestInspectorTests().inspect([item], {sha: raw})
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["declarations"], [])


class RequirementsInputDiscoveryTests(unittest.TestCase):
    def test_requirements_and_constraints_inputs_are_all_inspected(self):
        sources = {
            "skills/demo/requirements.in": b"requests>=2.30\\n-r shared.txt\\n",
            "skills/demo/constraints-prod.txt": b"urllib3==2.2.0\\n",
        }
        entries, blobs = [], {}
        for path, raw in sources.items():
            item, sha = entry(path, raw)
            entries.append(item)
            blobs[sha] = raw

        result, calls = SkillManifestInspectorTests().inspect(entries, blobs)

        self.assertEqual(len(calls), 2)
        self.assertEqual(
            {item["path"] for item in result["manifests"]},
            set(sources),
        )
        self.assertEqual(
            [item["name"] for item in result["declarations"]],
            ["requests", "urllib3"],
        )
        self.assertEqual(result["status"], "unknown")
        self.assertTrue(any(
            item["reason"] == "unsupported_or_malformed_contents"
            and item["path"] == "skills/demo/requirements.in"
            for item in result["unresolved"]
        ))
        self.assertFalse(result["execution_performed"])
        self.assertFalse(result["dependency_installation_performed"])

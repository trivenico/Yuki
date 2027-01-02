"""Read-only bounded inspection of pinned skill dependency manifests."""
from __future__ import annotations
import configparser
import json
import re

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    try:
        import tomli as tomllib
    except ModuleNotFoundError:  # Fail closed if packaging is incomplete.
        tomllib = None
from typing import Any, Callable

MAX_FILES = 32
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 1024 * 1024
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_SPEC = re.compile(r"^(?:(?:==|!=|>=|<=|>|<)\d+(?:\.\d+){0,5})(?:,(?:==|!=|>=|<=|>|<)\d+(?:\.\d+){0,5})*$")
_RECOGNIZED = {"requirements.txt", "package.json", "pyproject.toml", "setup.cfg", "setup.py", "Pipfile", "Pipfile.lock", "poetry.lock", "uv.lock", "environment.yml", "environment.yaml", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "Cargo.toml", "Cargo.lock", "go.mod", "go.sum", "Gemfile", "Gemfile.lock", "composer.json", "pom.xml", "build.gradle", "build.gradle.kts", "gradle.properties", ".python-version", ".node-version", ".nvmrc", ".ruby-version", ".java-version", ".go-version", ".tool-versions", "runtime.txt", "Dockerfile", "docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml", "tox.ini", "Makefile", "justfile"}


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate_json_key")
        result[key] = value
    return result


def _safe_path(path: Any, prefix: str) -> bool:
    if not isinstance(path, str) or not path or len(path) > 500 or path.startswith("/") or "\\" in path:
        return False
    parts = path.split("/")
    return not any(part in {"", ".", ".."} for part in parts) and path.startswith(prefix) and len(path) > len(prefix)


def _parse_requirements(raw: bytes) -> dict[str, Any]:
    try:
        lines = raw.decode("utf-8").splitlines()
    except UnicodeError:
        return {"status": "unknown", "declarations": [], "detail": "requirements file is not UTF-8"}
    unknown = len(lines) > 2000
    # Retain useful findings from the bounded prefix instead of discarding the
    # entire inventory when an untrusted manifest exceeds either cap.
    lines = lines[:2000]
    declarations = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9_.-]{0,127})(.*)", line)
        if not match or len(line) > 512 or line.startswith("-") or any(x in line for x in ("@", ";", "#")):
            unknown = True
            continue
        name, spec = match.groups()
        if not _NAME.fullmatch(name) or (spec and not _SPEC.fullmatch(spec)):
            unknown = True
            continue
        if len(declarations) >= 256:
            unknown = True
            break
        declarations.append({"ecosystem": "python", "name": name, "specifier": spec})
    return {"status": "unknown" if unknown or not declarations else "partial", "declarations": declarations, "detail": "simple numeric Python constraints only; includes, markers, transitive and native requirements are unresolved"}


def _simple_pep508_requirement(raw: str) -> tuple[str, str] | None:
    """Accept only a package name plus the inspector's narrow numeric specifier."""
    if not isinstance(raw, str) or not raw or len(raw) > 512:
        return None
    match = re.fullmatch(r"([A-Za-z0-9][A-Za-z0-9_.-]{0,127})(.*)", raw)
    if not match:
        return None
    name, specifier = match.groups()
    if not _NAME.fullmatch(name) or (specifier and not _SPEC.fullmatch(specifier)):
        return None
    return name, specifier


def _reject_json_constant(value: str) -> None:
    raise ValueError("non_standard_json_constant")


def _parse_package_json(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_pairs,
            parse_constant=_reject_json_constant,
        )
    except (UnicodeError, json.JSONDecodeError, ValueError, RecursionError):
        return {"status": "unknown", "declarations": [], "detail": "malformed JSON or duplicate keys"}
    if not isinstance(value, dict):
        return {"status": "unknown", "declarations": [], "detail": "package.json root must be an object"}
    declarations, unknown = [], bool(value.get("scripts")) or bool(value.get("workspaces"))
    engines = value.get("engines")
    if engines is not None:
        if not isinstance(engines, dict) or len(engines) > 16:
            unknown = True
        else:
            for runtime, specifier in sorted(engines.items()):
                if (not isinstance(runtime, str) or runtime not in {"node", "npm", "pnpm", "yarn"}
                        or not isinstance(specifier, str) or not specifier or len(specifier) > 160):
                    unknown = True
                    continue
                declarations.append({
                    "ecosystem": runtime + "-runtime",
                    "name": runtime,
                    "specifier": specifier,
                    "group": "engines",
                })
                # Only the Node.js runtime's numeric comparison subset is
                # assessed downstream. npm/pnpm/yarn engines use npm semver
                # semantics and therefore remain unresolved here.
                if runtime != "node" or not re.fullmatch(
                    r"\s*(?:(?:>=|<=|==|!=|>|<)\s*\d+(?:\.\d+){0,5})"
                    r"(?:\s*,?\s*(?:(?:>=|<=|==|!=|>|<)\s*\d+(?:\.\d+){0,5}))*\s*",
                    specifier,
                ):
                    unknown = True
    package_manager = value.get("packageManager")
    if package_manager is not None:
        if not isinstance(package_manager, str) or not package_manager or len(package_manager) > 160:
            unknown = True
        else:
            declarations.append({
                "ecosystem": "javascript-package-manager",
                "name": "packageManager",
                "specifier": package_manager,
                "group": "package-manager",
            })
            unknown = True
    for section in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        packages = value.get(section, {})
        if not isinstance(packages, dict):
            unknown = True
            continue
        if len(packages) > 256:
            # Preserve a bounded, useful inventory while making the overall
            # assessment unknown: never discard every declaration merely
            # because the source exceeds the per-section reporting cap.
            unknown = True
        for index, (name, spec) in enumerate(packages.items()):
            if index >= 256:
                break
            if not isinstance(name, str) or not _NAME.fullmatch(name) or not isinstance(spec, str) or not spec or len(spec) > 160:
                unknown = True
                continue
            declarations.append({"ecosystem": "npm", "name": name, "specifier": spec})
    if len(declarations) > 256:
        unknown = True
    return {"status": "unknown" if unknown else "partial", "declarations": declarations[:256], "detail": "npm semver, scripts, workspaces, engines and transitive dependencies are unresolved"}



def _parse_runtime_marker(name: str, raw: bytes) -> dict[str, Any]:
    """Inventory exact runtime pins from common version marker files only."""
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        return {"status": "unknown", "declarations": [], "detail": "runtime marker is not UTF-8"}
    if len(text) > 4096:
        return {"status": "unknown", "declarations": [], "detail": "runtime marker exceeds size limit"}
    declarations = []
    unknown = False

    def add(runtime: str, version: str) -> None:
        nonlocal unknown
        if version.startswith("v") and runtime in {"node", "go"}:
            version = version[1:]
        if not re.fullmatch(r"\d+(?:\.\d+){0,5}", version) or len(version) > 64:
            unknown = True
            return
        declarations.append({
            "ecosystem": runtime + "-runtime",
            "name": runtime,
            "specifier": "==" + version,
            "group": "runtime-marker",
        })

    single_file_runtimes = {
        ".nvmrc": "node", ".node-version": "node",
        ".python-version": "python", ".ruby-version": "ruby",
        ".java-version": "java", ".go-version": "go",
    }
    if name in single_file_runtimes:
        lines = [line.strip() for line in text.splitlines() if line.strip() and not line.lstrip().startswith("#")]
        if len(lines) != 1:
            unknown = True
        else:
            add(single_file_runtimes[name], lines[0])
    elif name == ".tool-versions":
        lines = text.splitlines()
        if len(lines) > 64:
            unknown = True
        runtime_names = {
            "nodejs": "node", "python": "python", "ruby": "ruby",
            "java": "java", "golang": "go", "go": "go",
        }
        seen_versions = {}
        for line in lines[:64]:
            parts = line.split()
            if not parts or line.lstrip().startswith("#"):
                continue
            if len(parts) != 2 or parts[0] not in runtime_names:
                unknown = True
                continue
            runtime = runtime_names[parts[0]]
            version = parts[1][1:] if parts[1].startswith("v") and runtime in {"node", "go"} else parts[1]
            previous = seen_versions.get(runtime)
            if previous is not None and previous != version:
                unknown = True
            else:
                seen_versions[runtime] = version
            add(runtime, parts[1])
    else:
        return {"status": "unknown", "declarations": [], "detail": "unsupported runtime marker"}
    if not declarations:
        unknown = True
    return {
        "status": "unknown" if unknown else "partial",
        "declarations": declarations[:64],
        "detail": "exact numeric runtime pins only; aliases, ranges and tool-specific version syntax are unresolved; only Python and Node.js are assessed for compatibility",
    }


def _parse_setup_cfg(raw: bytes) -> dict[str, Any]:
    """Inventory setuptools requirements without evaluating setup code."""
    parser = configparser.ConfigParser(interpolation=None, strict=True, delimiters=("=",), empty_lines_in_values=False)
    try:
        parser.read_string(raw.decode("utf-8"))
    except (UnicodeError, configparser.Error, ValueError, RecursionError):
        return {"status": "unknown", "declarations": [], "detail": "malformed setup.cfg or duplicate options"}
    if not parser.has_section("options"):
        return {"status": "unknown", "declarations": [], "detail": "setuptools options section is absent"}
    declarations, unknown = [], False
    for option, group in (("install_requires", "runtime"), ("setup_requires", "build")):
        if parser.has_option("options", option):
            lines = [line.strip() for line in parser.get("options", option, raw=True).splitlines() if line.strip()]
            if len(lines) > 256:
                unknown = True
            for requirement in lines[:256]:
                if len(requirement) > 512:
                    unknown = True
                    continue
                parsed = _simple_pep508_requirement(requirement)
                if parsed is None:
                    unknown = True
                    continue
                package_name, specifier = parsed
                declarations.append({"ecosystem": "python-pep508", "name": package_name, "specifier": specifier, "group": group})
    if parser.has_section("options.extras_require"):
        for group, value in parser.items("options.extras_require", raw=True):
            lines = [line.strip() for line in value.splitlines() if line.strip()]
            if len(group) > 128 or len(lines) > 256:
                unknown = True
                continue
            for requirement in lines:
                if len(requirement) > 512:
                    unknown = True
                    continue
                parsed = _simple_pep508_requirement(requirement)
                if parsed is None:
                    unknown = True
                    continue
                package_name, specifier = parsed
                declarations.append({"ecosystem": "python-pep508", "name": package_name, "specifier": specifier, "group": "extra:" + group})
    if len(declarations) > 256:
        unknown = True
    return {"status": "unknown" if unknown or not declarations else "partial", "declarations": declarations[:256], "detail": "setuptools requirement strings are inventoried only; PEP 508 markers, direct URLs, dynamic setup.py metadata and resolution are not evaluated"}


def _parse_pep735_dependency_groups(value: Any) -> tuple[list[dict[str, Any]], bool]:
    """Expand bounded PEP 735 groups without executing or resolving packages."""
    if not isinstance(value, dict) or len(value) > 64:
        return [], True
    for name, requirements in value.items():
        if (not isinstance(name, str) or not name or len(name) > 128
                or not isinstance(requirements, list) or len(requirements) > 256):
            return [], True

    declarations: list[dict[str, Any]] = []
    unresolved = False
    expanded_count = 0

    def expand(group_name: str, root_name: str, stack: tuple[str, ...], depth: int) -> None:
        nonlocal unresolved, expanded_count
        if depth > 16 or group_name in stack or group_name not in value:
            unresolved = True
            return
        requirements = value[group_name]
        next_stack = stack + (group_name,)
        for requirement in requirements:
            expanded_count += 1
            if expanded_count > 256:
                unresolved = True
                return
            if isinstance(requirement, dict):
                if (len(requirement) == 1
                        and isinstance(requirement.get("include-group"), str)
                        and requirement["include-group"]
                        and len(requirement["include-group"]) <= 128):
                    expand(requirement["include-group"], root_name, next_stack, depth + 1)
                else:
                    unresolved = True
                continue
            parsed = _simple_pep508_requirement(requirement)
            if parsed is None:
                unresolved = True
                continue
            package_name, specifier = parsed
            declarations.append({
                "ecosystem": "python-pep508",
                "name": package_name,
                "specifier": specifier,
                "group": "dependency-group:" + root_name,
            })

    for root_name in sorted(value):
        expand(root_name, root_name, (), 0)
    return declarations, unresolved


def _parse_pyproject_toml(raw: bytes) -> dict[str, Any]:
    """Inventory PEP 621 dependency strings without pretending to resolve them."""
    if tomllib is None:
        return {"status": "unknown", "declarations": [], "detail": "TOML parser is unavailable on this supported Python runtime"}
    try:
        value = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError):
        return {"status": "unknown", "declarations": [], "detail": "malformed TOML or duplicate keys"}
    if not isinstance(value, dict):
        return {"status": "unknown", "declarations": [], "detail": "TOML root must be a table"}
    project = value.get("project", {})
    if not isinstance(project, dict):
        return {"status": "unknown", "declarations": [], "detail": "project metadata must be a table"}
    declarations = []
    dependency_groups = value.get("dependency-groups")
    if dependency_groups is not None:
        group_declarations, group_unresolved = _parse_pep735_dependency_groups(
            dependency_groups
        )
        declarations.extend(group_declarations)
        unknown_dependency_sources = group_unresolved
    else:
        unknown_dependency_sources = False
    tool = value.get("tool", {})
    if tool is not None and not isinstance(tool, dict):
        unknown_dependency_sources = True
    poetry = tool.get("poetry") if isinstance(tool, dict) else None
    if poetry is not None and not isinstance(poetry, dict):
        unknown_dependency_sources = True
    if isinstance(poetry, dict) and any(
        key in poetry for key in ("dependencies", "group", "dev-dependencies")
    ):
        # Poetry's caret/range/source semantics are not PEP 508 and are
        # deliberately left unresolved by this parser.
        unknown_dependency_sources = True
    # PEP 621 allows build backends to provide dependency metadata dynamically.
    # A static scan cannot safely infer those requirements, so retain any
    # discoverable declarations but never classify this manifest as complete.
    dynamic = project.get("dynamic", [])
    unknown = unknown_dependency_sources or (
        not isinstance(dynamic, list)
        or len(dynamic) > 32
        or any(not isinstance(field, str) or not field or len(field) > 64 for field in dynamic)
        or bool(dynamic)
    )
    requires_python = project.get("requires-python")
    if requires_python is not None:
        if not isinstance(requires_python, str) or not requires_python or len(requires_python) > 160:
            unknown = True
        else:
            # PEP 440 is richer than the deliberately narrow numeric comparator.
            # Preserve the requirement but never report it as evaluated.
            declarations.append({
                "ecosystem": "python-runtime",
                "name": "python",
                "specifier": requires_python,
                "group": "runtime",
            })
            unknown = True
    build_system = value.get("build-system", {})
    if not isinstance(build_system, dict):
        unknown = True
    else:
        build_requires = build_system.get("requires", [])
        if not isinstance(build_requires, list) or len(build_requires) > 256:
            unknown = True
        else:
            for requirement in build_requires:
                if not isinstance(requirement, str) or len(requirement) > 512:
                    unknown = True
                    continue
                parsed = _simple_pep508_requirement(requirement)
                if parsed is None:
                    unknown = True
                    continue
                package_name, specifier = parsed
                declarations.append({
                    "ecosystem": "python-pep508",
                    "name": package_name,
                    "specifier": specifier,
                    "group": "build-system",
                })
    groups = [("dependencies", project.get("dependencies", []))]
    optional = project.get("optional-dependencies", {})
    if not isinstance(optional, dict):
        unknown = True
    else:
        for group, values in optional.items():
            if not isinstance(group, str) or len(group) > 128:
                unknown = True
                continue
            groups.append((group, values))
    for group, values in groups:
        if not isinstance(values, list) or len(values) > 256:
            unknown = True
            continue
        for raw_requirement in values:
            if not isinstance(raw_requirement, str) or not raw_requirement or len(raw_requirement) > 512:
                unknown = True
                continue
            parsed = _simple_pep508_requirement(raw_requirement)
            if parsed is None:
                unknown = True
                continue
            package_name, specifier = parsed
            declarations.append({
                "ecosystem": "python-pep508",
                "name": package_name,
                "specifier": specifier,
                "group": group,
            })
    if len(declarations) > 256:
        unknown = True
    return {
        "status": "unknown" if unknown else "partial",
        "declarations": declarations[:256],
        "detail": "PEP 440 Python runtime constraints, PEP 508 markers, direct URLs, dynamic metadata, backend hooks and dependency resolution are not evaluated",
    }

def _is_requirements_manifest(name: str) -> bool:
    """Recognize common pip requirements and constraints input files."""
    return (
        name in {"requirements.txt", "requirements.in", "constraints.txt", "constraints.in"}
        or (
            (name.startswith("requirements-") or name.startswith("constraints-"))
            and name.endswith((".txt", ".in"))
        )
    )


def inspect_dependency_manifests(entries: list[dict[str, Any]], *, skill_directory: str, fetch_blob: Callable[[str, int], bytes]) -> dict[str, Any]:
    """Inspect regular manifest blobs under a pinned skill directory, without execution."""
    prefix = skill_directory + "/" if skill_directory else ""
    candidates = []
    for item in entries:
        if not isinstance(item, dict):
            continue
        path = item.get("path")
        if not _safe_path(path, prefix):
            continue
        name = path.rsplit("/", 1)[-1]
        if name in _RECOGNIZED or name.startswith("Dockerfile.") or _is_requirements_manifest(name):
            candidates.append(item)
    candidates.sort(key=lambda item: item["path"])
    unresolved, manifests, declarations = [], [], []
    total = 0
    if len(candidates) > MAX_FILES:
        unresolved.append({"reason": "manifest_count_limit", "count": len(candidates)})
    for item in candidates[:MAX_FILES]:
        path, name = item["path"], item["path"].rsplit("/", 1)[-1]
        if item.get("type") != "blob" or item.get("mode") != "100644":
            unresolved.append({"path": path, "reason": "not_regular_non_executable_blob"})
            continue
        sha, size = item.get("sha"), item.get("size")
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{40}", sha) or type(size) is not int or not 1 <= size <= MAX_FILE_BYTES:
            unresolved.append({"path": path, "reason": "invalid_blob_metadata"})
            continue
        if total + size > MAX_TOTAL_BYTES:
            unresolved.append({"path": path, "reason": "aggregate_size_limit"})
            break
        total += size
        runtime_marker = name in {".nvmrc", ".node-version", ".python-version", ".ruby-version", ".java-version", ".go-version", ".tool-versions"}
        if not runtime_marker and name not in {"package.json", "pyproject.toml", "setup.cfg"} and not _is_requirements_manifest(name):
            unresolved.append({"path": path, "blob_sha": sha, "reason": "unsupported_manifest_format"})
            continue
        try:
            raw = fetch_blob(sha, size)
            if not isinstance(raw, bytes) or len(raw) != size:
                raise ValueError("blob_size_mismatch")
        except Exception:
            unresolved.append({"path": path, "blob_sha": sha, "reason": "blob_fetch_or_verification_failed"})
            continue
        parsed = (
            _parse_runtime_marker(name, raw) if runtime_marker
            else _parse_requirements(raw) if _is_requirements_manifest(name)
            else _parse_package_json(raw) if name == "package.json"
            else _parse_pyproject_toml(raw) if name == "pyproject.toml"
            else _parse_setup_cfg(raw)
        )
        for declaration in parsed["declarations"]:
            declarations.append({**declaration, "source_path": path, "blob_sha": sha})
        manifests.append({"path": path, "blob_sha": sha, "format": name, "status": parsed["status"], "detail": parsed["detail"]})
        if parsed["status"] == "unknown":
            unresolved.append({"path": path, "blob_sha": sha, "reason": "unsupported_or_malformed_contents"})
    runtime_pins: dict[str, dict[str, set[str]]] = {}
    for declaration in declarations:
        ecosystem = declaration.get("ecosystem")
        if not isinstance(ecosystem, str) or not ecosystem.endswith("-runtime"):
            continue
        runtime = ecosystem.removesuffix("-runtime")
        specifier = declaration.get("specifier")
        source_path = declaration.get("source_path")
        if isinstance(specifier, str) and isinstance(source_path, str):
            runtime_pins.setdefault(runtime, {}).setdefault(specifier, set()).add(source_path)
    for runtime, versions in sorted(runtime_pins.items()):
        if len(versions) > 1:
            unresolved.append({
                "reason": "conflicting_runtime_pins",
                "runtime": runtime,
                "sources": sorted({path for paths in versions.values() for path in paths})[:MAX_FILES],
            })
    status = "unknown" if unresolved or any(x["status"] == "unknown" for x in manifests) else "partial" if manifests else "not_detected"
    return {"schema_version": 1, "status": status, "manifests": manifests, "declarations": declarations[:256], "unresolved": unresolved[:MAX_FILES + 1], "bytes_inspected": total, "execution_performed": False, "dependency_installation_performed": False}

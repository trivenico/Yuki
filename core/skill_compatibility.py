"""Conservative, read-only compatibility assessment for untrusted skill metadata.

This module never installs packages, launches commands, imports skill code, or
changes catalog trust state. Unsupported version syntax is reported as unknown.
"""
from __future__ import annotations

import importlib.metadata
from itertools import islice
import platform
import re
import shutil
import sys
from typing import Any, Callable, Mapping

_VERSION_RE = re.compile(r"^\d+(?:\.\d+){0,5}$")
_REQUIREMENT_RE = re.compile(r"^(>=|<=|==|!=|>|<)(\d+(?:\.\d+){0,5})$")
_PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_COMMAND_RE = re.compile(r"^[A-Za-z0-9_.+-]{1,128}$")
_PLATFORMS = {"linux", "windows", "macos"}


def _display_untrusted_name(value: Any) -> str:
    """Bound diagnostic echoes of names originating in untrusted metadata."""
    return value[:128] if isinstance(value, str) else "<non-string>"


def _version(value: str) -> tuple[int, ...] | None:
    if not isinstance(value, str) or len(value) > 64 or not _VERSION_RE.fullmatch(value):
        return None
    parts = value.split(".")
    if any(len(part) > 12 for part in parts):
        return None
    return tuple(int(part) for part in parts)


def _matches_spec(version_value: str, spec: str) -> tuple[bool | None, str]:
    if not isinstance(spec, str) or not spec.strip() or len(spec) > 160:
        return None, "unsupported_version_specifier"
    actual = _version(version_value)
    if actual is None:
        return None, "installed_version_not_numeric"
    # Node.js engines commonly use whitespace-separated conjunctions
    # (for example, ">=20 <23"); Python-style declarations use commas.
    clauses = [
        part.strip()
        for part in re.split(r",|\\s+(?=(?:>=|<=|==|!=|>|<))", spec.strip())
    ]
    if not clauses or len(clauses) > 8:
        return None, "unsupported_version_specifier"
    for clause in clauses:
        match = _REQUIREMENT_RE.fullmatch(clause)
        if not match:
            return None, "unsupported_version_specifier"
        operator, raw_expected = match.groups()
        expected = _version(raw_expected)
        if expected is None:
            return None, "unsupported_version_specifier"
        width = max(len(actual), len(expected))
        left = actual + (0,) * (width - len(actual))
        right = expected + (0,) * (width - len(expected))
        valid = {
            ">=": left >= right,
            "<=": left <= right,
            "==": left == right,
            "!=": left != right,
            ">": left > right,
            "<": left < right,
        }[operator]
        if not valid:
            return False, "version_outside_declared_range"
    return True, "version_satisfies_declared_range"


def _current_platform(system: str) -> str:
    if not isinstance(system, str) or not system:
        return "unknown"
    lowered = system.lower()
    if lowered.startswith("win"):
        return "windows"
    if lowered in {"darwin", "macos"}:
        return "macos"
    if lowered.startswith("linux"):
        return "linux"
    return "unknown"


def build_skill_compatibility_report(
    metadata: Mapping[str, Any] | None,
    *,
    python_version: tuple[int, ...] | None = None,
    node_version: tuple[int, ...] | None = None,
    system: str | None = None,
    package_version: Callable[[str], str] | None = None,
    command_exists: Callable[[str], bool] | None = None,
) -> dict[str, Any]:
    """Assess explicitly declared requirements without executing third-party code."""
    source = metadata if isinstance(metadata, Mapping) else {}
    upstream = source.get("upstream_metadata")
    upstream = upstream if isinstance(upstream, Mapping) else {}
    if "runtime_requirements" in source:
        requirements = source["runtime_requirements"]
        requirements_declared = True
    elif "runtime_requirements" in upstream:
        requirements = upstream["runtime_requirements"]
        requirements_declared = True
    else:
        requirements = None
        requirements_declared = False
    candidate_python = tuple(sys.version_info[:3]) if python_version is None else python_version
    # Treat caller-supplied runtime metadata as untrusted. A malformed tuple
    # must produce an explicit unknown result rather than crashing report
    # generation or being coerced into a plausible version string.
    if (
        isinstance(candidate_python, tuple)
        and len(candidate_python) in {2, 3}
        and all(type(part) is int and 0 <= part <= 999 for part in candidate_python)
    ):
        environment_python_text = ".".join(str(part) for part in candidate_python)
    else:
        environment_python_text = "unknown"
    candidate_node = node_version
    if (
        isinstance(candidate_node, tuple)
        and 2 <= len(candidate_node) <= 3
        and all(type(part) is int and 0 <= part <= 999 for part in candidate_node)
    ):
        environment_node_text = ".".join(str(part) for part in candidate_node)
    else:
        environment_node_text = "unknown"
    environment_platform = _current_platform(
        platform.system() if system is None else system
    )
    package_version = package_version or importlib.metadata.version
    command_exists = command_exists or (lambda name: shutil.which(name) is not None)

    report: dict[str, Any] = {
        "schema_version": 1,
        "mode": "read_only_metadata_assessment",
        "execution_performed": False,
        "dependency_installation_performed": False,
        "environment": {
            "python": environment_python_text,
            "node": environment_node_text,
            "platform": environment_platform,
        },
        "checks": [],
        "overall": "not_declared",
        "limitations": [
            "Only structured requirements and explicit platform metadata are assessed; free-form compatibility notes remain unverified.",
            "Version comparison supports numeric dotted versions and simple comparison clauses only.",
            "A compatible report does not establish that a skill is safe or authorized to execute.",
        ],
    }
    if "platforms" in source:
        declared_platforms = source["platforms"]
        platforms_declared = True
    elif "platforms" in upstream:
        declared_platforms = upstream["platforms"]
        platforms_declared = True
    else:
        declared_platforms = None
        platforms_declared = False
    if "compatibility" in source:
        compatibility_note = source["compatibility"]
        compatibility_declared = True
    elif "compatibility" in upstream:
        compatibility_note = upstream["compatibility"]
        compatibility_declared = True
    else:
        compatibility_note = None
        compatibility_declared = False
    agent_frontmatter = upstream.get("agent_skills_frontmatter")
    if not isinstance(agent_frontmatter, Mapping):
        agent_frontmatter = {}
    unsupported_agent_fields = {
        "allowed-tools", "user-invocable", "disable-model-invocation",
        "command-dispatch", "command-tool", "command-arg-mode",
    }.intersection(agent_frontmatter)
    record_source = source.get("source")
    dependency_inventory_declared = (
        isinstance(record_source, Mapping)
        and "dependency_manifest_inventory" in record_source
    )
    dependency_inventory = (
        record_source.get("dependency_manifest_inventory")
        if dependency_inventory_declared else None
    )
    if (
        not requirements_declared and not platforms_declared
        and not compatibility_declared and not unsupported_agent_fields
        and not dependency_inventory_declared
    ):
        report["summary"] = "No structured runtime requirements were declared."
        return report
    if not requirements_declared:
        requirements = {}
    if not isinstance(requirements, Mapping):
        report["overall"] = "unknown"
        report["checks"].append({
            "kind": "runtime_requirements",
            "status": "unknown",
            "detail": "runtime_requirements must be a mapping.",
        })
        report["summary"] = "runtime_requirements must be a mapping."
        return report

    allowed = {"python", "node", "platforms", "packages", "commands"}
    # Requirement metadata is untrusted input. Inspect at most 33 keys and
    # never stringify arbitrary key objects or echo unbounded key names.
    requirement_keys = list(islice(requirements, 33))
    if len(requirement_keys) > 32 or len(requirements) > 32:
        report["checks"].append({
            "kind": "metadata",
            "status": "unknown",
            "detail": "runtime_requirements contains too many fields; unsupported metadata was not fully enumerated.",
        })
    else:
        unknown_fields = sorted(
            key[:64] if isinstance(key, str) else "<non-string>"
            for key in requirement_keys
            if not isinstance(key, str) or key not in allowed
        )
        if unknown_fields:
            report["checks"].append({
                "kind": "metadata",
                "status": "unknown",
                "detail": "Unsupported requirement fields: " + ", ".join(unknown_fields[:12]),
            })

    python_spec = requirements.get("python")
    if "python" in requirements:
        matched, detail = _matches_spec(environment_python_text, python_spec)
        report["checks"].append({
            "kind": "python",
            "declared": python_spec if isinstance(python_spec, str) and len(python_spec) <= 160 else None,
            "status": "compatible" if matched is True else "incompatible" if matched is False else "unknown",
            "detail": detail,
        })

    if "node" in requirements:
        node_spec = requirements.get("node")
        matched, detail = _matches_spec(environment_node_text, node_spec)
        report["checks"].append({
            "kind": "node",
            "declared": node_spec if isinstance(node_spec, str) and len(node_spec) <= 160 else None,
            "status": "compatible" if matched is True else "incompatible" if matched is False else "unknown",
            "detail": "Node.js " + detail if detail != "installed_version_not_numeric" else "Node.js runtime version is unavailable or unsupported.",
        })

    if "platforms" in requirements:
        platforms = requirements["platforms"]
    else:
        platforms = declared_platforms
    if "platforms" in requirements or platforms_declared:
        if (not isinstance(platforms, list) or not platforms or len(platforms) > 8
                or any(not isinstance(item, str) or item not in _PLATFORMS for item in platforms)):
            report["checks"].append({
                "kind": "platform",
                "status": "unknown",
                "detail": "Platform declaration is malformed or contains unsupported values.",
            })
        elif environment_platform == "unknown":
            report["checks"].append({
                "kind": "platform",
                "declared": list(platforms),
                "status": "unknown",
                "detail": "Current platform could not be identified safely.",
            })
        else:
            supported = environment_platform in platforms
            report["checks"].append({
                "kind": "platform",
                "declared": list(platforms),
                "status": "compatible" if supported else "incompatible",
                "detail": "Current platform is declared." if supported else "Current platform is not declared.",
            })

    packages = requirements.get("packages")
    if "packages" in requirements:
        if not isinstance(packages, Mapping) or len(packages) > 32:
            report["checks"].append({
                "kind": "packages", "status": "unknown",
                "detail": "Package requirements must be a mapping of names to version specifiers.",
            })
        else:
            for name, spec in sorted(
                packages.items(),
                key=lambda item: item[0].lower() if isinstance(item[0], str) else "",
            ):
                if not isinstance(name, str) or not _PACKAGE_RE.fullmatch(name):
                    report["checks"].append({
                        "kind": "package", "name": _display_untrusted_name(name),
                        "status": "unknown", "detail": "Invalid distribution name.",
                    })
                    continue
                try:
                    installed = package_version(name)
                except importlib.metadata.PackageNotFoundError:
                    report["checks"].append({
                        "kind": "package", "name": name,
                        "declared": spec if isinstance(spec, str) and len(spec) <= 160 else None,
                        "status": "incompatible", "detail": "Required distribution is not installed.",
                    })
                    continue
                except Exception:
                    report["checks"].append({
                        "kind": "package", "name": name,
                        "declared": spec if isinstance(spec, str) and len(spec) <= 160 else None,
                        "status": "unknown", "detail": "Installed distribution version could not be read.",
                    })
                    continue
                matched, detail = _matches_spec(installed, spec)
                report["checks"].append({
                    "kind": "package", "name": name,
                    "installed": installed if isinstance(installed, str) and len(installed) <= 64 else None,
                    "declared": spec if isinstance(spec, str) and len(spec) <= 160 else None,
                    "status": "compatible" if matched is True else "incompatible" if matched is False else "unknown",
                    "detail": detail,
                })

    if "commands" in requirements:
        commands = requirements.get("commands")
        if not isinstance(commands, list) or len(commands) > 32:
            report["checks"].append({
                "kind": "commands", "status": "unknown",
                "detail": "Command requirements must be a bounded list.",
            })
        else:
            for name in commands:
                if not isinstance(name, str) or not _COMMAND_RE.fullmatch(name):
                    report["checks"].append({
                        "kind": "command", "name": _display_untrusted_name(name),
                        "status": "unknown", "detail": "Invalid command name.",
                    })
                    continue
                try:
                    present = bool(command_exists(name))
                except Exception:
                    # Environment inspection is advisory. A broken PATH lookup
                    # must produce an explicit unknown result, never abort the
                    # entire catalog command or imply that the dependency exists.
                    report["checks"].append({
                        "kind": "command", "name": name,
                        "status": "unknown",
                        "detail": "Command availability could not be assessed.",
                    })
                    continue
                report["checks"].append({
                    "kind": "command", "name": name,
                    "status": "compatible" if present else "incompatible",
                    "detail": "Command is available on PATH." if present else "Command is not available on PATH.",
                })

    if compatibility_declared:
        if isinstance(compatibility_note, str) and 0 < len(compatibility_note) <= 500:
            report["checks"].append({
                "kind": "compatibility_note",
                "declared": compatibility_note,
                "status": "unknown",
                "detail": "Free-form compatibility text requires human interpretation and cannot be verified automatically.",
            })
        else:
            report["checks"].append({
                "kind": "compatibility_note",
                "status": "unknown",
                "detail": "Compatibility metadata is malformed or exceeds its size limit.",
            })

    if dependency_inventory_declared:
        if isinstance(dependency_inventory, Mapping):
            inventory_status = dependency_inventory.get("status")
            assessment = dependency_inventory.get("assessment")
            if "assessment" in dependency_inventory:
                # The pinned importer stores the bounded inspector result under
                # "assessment". Do not fall back to an outer declaration list
                # when this explicitly supplied nested assessment is malformed.
                if isinstance(assessment, Mapping):
                    inventory_detail = assessment.get("detail")
                    declarations = assessment.get("declarations")
                    if not isinstance(inventory_status, str):
                        inventory_status = assessment.get("status")
                else:
                    inventory_detail = None
                    declarations = None
            else:
                # Accept the earlier flat inventory shape for persisted records.
                inventory_detail = dependency_inventory.get("detail")
                declarations = dependency_inventory.get("declarations")
        else:
            inventory_status = None
            inventory_detail = None
            declarations = None
        report["checks"].append({
            "kind": "dependency_manifest_inventory",
            "status": "unknown",
            "detail": (
                inventory_detail[:400] if isinstance(inventory_detail, str)
                else "Dependency manifest assessment is malformed."
            ) + " A partial manifest scan is not a complete dependency or compatibility result.",
            "inventory_status": inventory_status if isinstance(inventory_status, str) else "unknown",
        })
        # Manifest inspection is deliberately incomplete. Still evaluate the
        # bounded subset of direct Python declarations we can understand, so
        # an obviously missing/incompatible package is not hidden by the
        # inventory's overall unknown status. Other ecosystems remain unknown.
        if isinstance(declarations, list):
            if len(declarations) > 32:
                report["checks"].append({
                    "kind": "dependency_manifest_declarations",
                    "status": "unknown",
                    "detail": "Too many dependency declarations; only the first 32 were assessed.",
                })
            for declaration in declarations[:32]:
                if not isinstance(declaration, Mapping):
                    report["checks"].append({
                        "kind": "manifest_package",
                        "status": "unknown",
                        "detail": "Dependency declaration is malformed.",
                    })
                    continue
                ecosystem = declaration.get("ecosystem")
                name = declaration.get("name")
                specifier = declaration.get("specifier")
                if ecosystem in {"python-runtime", "node-runtime"}:
                    expected_name = "python" if ecosystem == "python-runtime" else "node"
                    runtime_version = environment_python_text if expected_name == "python" else environment_node_text
                    if name != expected_name or not isinstance(specifier, str) or len(specifier) > 160:
                        report["checks"].append({
                            "kind": "manifest_runtime",
                            "name": _display_untrusted_name(name),
                            "status": "unknown",
                            "detail": "Python runtime declaration is malformed or unsupported.",
                        })
                        continue
                    matched, detail = _matches_spec(runtime_version, specifier)
                    report["checks"].append({
                        "kind": "manifest_runtime",
                        "name": expected_name,
                        "installed": runtime_version,
                        "declared": specifier,
                        "status": "compatible" if matched is True else "incompatible" if matched is False else "unknown",
                        "detail": detail,
                    })
                    continue
                if ecosystem not in {"python", "python-pep508"}:
                    report["checks"].append({
                        "kind": "manifest_dependency",
                        "name": _display_untrusted_name(name),
                        "status": "unknown",
                        "detail": "Dependency ecosystem is not supported by the current assessor.",
                    })
                    continue
                if not isinstance(name, str) or not _PACKAGE_RE.fullmatch(name):
                    report["checks"].append({
                        "kind": "manifest_package",
                        "name": _display_untrusted_name(name),
                        "status": "unknown",
                        "detail": "Invalid Python distribution name.",
                    })
                    continue
                if not isinstance(specifier, str) or len(specifier) > 160:
                    report["checks"].append({
                        "kind": "manifest_package",
                        "name": name,
                        "status": "unknown",
                        "detail": "Python dependency specifier is malformed or unsupported.",
                    })
                    continue
                try:
                    installed = package_version(name)
                except importlib.metadata.PackageNotFoundError:
                    report["checks"].append({
                        "kind": "manifest_package",
                        "name": name,
                        "declared": specifier,
                        "status": "incompatible",
                        "detail": "Required Python distribution is not installed.",
                    })
                    continue
                except Exception:
                    report["checks"].append({
                        "kind": "manifest_package",
                        "name": name,
                        "declared": specifier,
                        "status": "unknown",
                        "detail": "Installed Python distribution version could not be read.",
                    })
                    continue
                if specifier:
                    matched, detail = _matches_spec(installed, specifier)
                else:
                    parsed_installed = _version(installed)
                    matched = True if parsed_installed is not None else None
                    detail = "installed_version_not_numeric" if matched is None else "distribution_is_installed"
                report["checks"].append({
                    "kind": "manifest_package",
                    "name": name,
                    "installed": installed if isinstance(installed, str) and len(installed) <= 64 else None,
                    "declared": specifier,
                    "status": "compatible" if matched is True else "incompatible" if matched is False else "unknown",
                    "detail": detail,
                })

    if unsupported_agent_fields:
        report["checks"].append({
            "kind": "agent_skills_frontmatter",
            "status": "unknown",
            "detail": (
                "The skill declares upstream tool or invocation semantics that "
                "Yuki does not yet enforce; compatibility is incomplete."
            ),
        })

    statuses = [item["status"] for item in report["checks"]]
    if "incompatible" in statuses:
        report["overall"] = "incompatible"
    elif "unknown" in statuses:
        report["overall"] = "unknown"
    elif statuses:
        report["overall"] = "compatible"
    else:
        report["overall"] = "not_declared"
    report["summary"] = {
        "compatible": "All declared requirements passed the supported checks.",
        "incompatible": "At least one declared requirement is not satisfied.",
        "unknown": "Some requirement metadata could not be assessed safely.",
        "not_declared": "No assessable runtime requirements were declared.",
    }[report["overall"]]
    return report

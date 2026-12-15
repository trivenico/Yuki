"""Static skill catalog and policy-gated auto-registration helpers.

Discovery parses Python AST and never imports a candidate module. Registration is
performed only for explicitly trusted module names and happens through the existing
SkillRegistry after normal imports/instantiation. This is not a sandbox.
"""
from __future__ import annotations

import ast
import os
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Iterable

_MODULE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_EXCLUDED = {"__init__", "base", "registry", "discovery", "skill_catalog"}
MAX_SOURCE_BYTES = 512 * 1024


@dataclass(frozen=True)
class SkillCandidate:
    module: str
    path: str
    class_names: tuple[str, ...]
    declared_names: tuple[str, ...]
    has_execute_method: bool


@dataclass(frozen=True)
class SkillCatalogReport:
    candidates: tuple[SkillCandidate, ...]
    skipped: tuple[dict, ...]
    failed: tuple[dict, ...]


def discover_skill_candidates(package_dir: str | Path, *, max_files: int = 256) -> SkillCatalogReport:
    """Statically inspect bounded direct Python children without importing them."""
    import stat

    if type(max_files) is not int or not 1 <= max_files <= 4096:
        raise ValueError("max_files must be an integer between 1 and 4096")
    supplied = Path(package_dir).expanduser()
    try:
        supplied.lstat()
    except OSError as exc:
        raise ValueError("package_dir must be an existing directory") from exc
    if supplied.is_symlink() or not supplied.is_dir():
        raise ValueError("package_dir must be a real directory, not a symlink")
    directory = supplied.resolve(strict=True)
    candidates = []
    skipped = []
    failed = []
    try:
        python_entries = []
        with os.scandir(directory) as entries:
            for index, entry in enumerate(entries):
                if index >= max_files:
                    skipped.append({"module": "*", "reason": f"directory entry limit reached ({max_files})"})
                    break
                if entry.name.endswith(".py"):
                    python_entries.append(entry)
        python_entries.sort(key=lambda entry: entry.name)
    except OSError as exc:
        raise ValueError("package_dir could not be enumerated") from exc

    for entry in python_entries:
        module = entry.name[:-3]
        if module.startswith("_") or module in _EXCLUDED or not _MODULE_RE.fullmatch(module):
            skipped.append({"module": module[:128], "reason": "excluded module name"})
            continue
        descriptor = None
        try:
            if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                skipped.append({"module": module, "reason": "symlink or non-regular source rejected"})
                continue
            source_path = directory / entry.name
            before = source_path.lstat()
            if not stat.S_ISREG(before.st_mode):
                skipped.append({"module": module, "reason": "non-regular source rejected"})
                continue
            flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
            descriptor = os.open(source_path, flags)
            opened = os.fstat(descriptor)
            if not stat.S_ISREG(opened.st_mode) or (
                getattr(before, "st_ino", 0) and getattr(opened, "st_ino", 0)
                and (before.st_dev, before.st_ino) != (opened.st_dev, opened.st_ino)
            ):
                skipped.append({"module": module, "reason": "source changed during scan"})
                continue
            if opened.st_size > MAX_SOURCE_BYTES:
                skipped.append({"module": module, "reason": "source exceeds size limit"})
                continue
            chunks = []
            total = 0
            while total <= MAX_SOURCE_BYTES:
                chunk = os.read(descriptor, min(65536, MAX_SOURCE_BYTES + 1 - total))
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            if total > MAX_SOURCE_BYTES:
                skipped.append({"module": module, "reason": "source exceeds size limit"})
                continue
            raw = b"".join(chunks)
            tree = ast.parse(raw.decode("utf-8"), filename=entry.name)
        except (OSError, UnicodeError, SyntaxError) as exc:
            failed.append({"module": module, "error": type(exc).__name__})
            continue
        finally:
            if descriptor is not None:
                os.close(descriptor)

        classes = []
        names = []
        has_execute = False
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                bases = {base.id for base in node.bases if isinstance(base, ast.Name)}
                bases.update(base.attr for base in node.bases if isinstance(base, ast.Attribute))
                if "Skill" in bases or any("Skill" in base for base in bases):
                    classes.append(node.name)
                    for child in node.body:
                        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and child.name == "execute":
                            has_execute = True
            elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                if any(isinstance(t, ast.Name) and t.id in {"SKILL_NAME", "name"} for t in targets):
                    names.append("declared-name")
        if classes:
            candidates.append(SkillCandidate(
                module, str(source_path), tuple(sorted(set(classes))), tuple(names), has_execute,
            ))
        else:
            skipped.append({"module": module, "reason": "no statically identifiable Skill subclass"})
    return SkillCatalogReport(tuple(candidates), tuple(skipped), tuple(failed))


def register_trusted_modules(registry, *, package_dir: str | Path,
                             trusted_modules: Iterable[str], package_name: str = "skills") -> dict:
    """Load only operator-trusted discovered modules, then validate via registry.register.

    This executes trusted Python imports with the current process privileges. Never
    pass an untrusted or user-uploaded module into trusted_modules.
    """
    import importlib

    trusted = frozenset(trusted_modules)
    if any(not isinstance(name, str) or not _MODULE_RE.fullmatch(name) for name in trusted):
        raise ValueError("trusted_modules must contain simple module names")
    report = discover_skill_candidates(package_dir)
    by_module = {candidate.module: candidate for candidate in report.candidates}
    loaded, skipped, failed = [], list(report.skipped), list(report.failed)
    for module in sorted(trusted):
        candidate = by_module.get(module)
        if candidate is None:
            skipped.append({"module": module, "reason": "not a discovered skill candidate"})
            continue
        try:
            imported = importlib.import_module(f"{package_name}.{module}")
            from skills.base import Skill
            instances = []
            for value in vars(imported).values():
                if (isinstance(value, type) and value is not Skill and issubclass(value, Skill)
                        and value.__module__ == imported.__name__ and not getattr(value, "abstract", False)):
                    # Auto-construction is allowed only for zero-argument constructors.
                    instance = value()
                    registry.register(instance)
                    instances.append(instance.name)
            if not instances:
                skipped.append({"module": module, "reason": "no constructible local Skill subclass"})
            else:
                loaded.extend({"module": module, "skill": name} for name in instances)
        except Exception as exc:
            failed.append({"module": module, "error": type(exc).__name__})
    return {"loaded": loaded, "skipped": skipped, "failed": failed}

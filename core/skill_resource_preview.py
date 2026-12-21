"""Validate and preview a selected GitHub Agent Skill resource tree.

This module is deliberately transport- and installation-agnostic. Callers must
obtain the tree from a trusted GitHub API response pinned to an immutable commit.
No repository content is downloaded, written, imported, or executed here.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import re
from typing import Iterable

from core.portable_paths import validate_portable_relative_path

_MAX_FILES = 128
_MAX_FILE_BYTES = 256 * 1024
_MAX_TOTAL_BYTES = 1024 * 1024
_MAX_DEPTH = 16
_ALLOWED_SUFFIXES = {".md", ".markdown", ".txt", ".json", ".yaml", ".yml", ".toml", ".csv", ".tsv"}
# These well-known manifests describe executable runtimes, package managers,
# build systems, or dependency resolution. Yuki currently imports data-only
# resources and must not imply that such requirements are satisfied.
_DEPENDENCY_MANIFEST_NAMES = {
    "pyproject.toml", "setup.py", "setup.cfg", "pipfile", "pipfile.lock",
    "poetry.lock", "uv.lock", "pdm.lock", "conda-lock.yml", "environment.yml",
    "package.json", "package-lock.json", "npm-shrinkwrap.json", "pnpm-lock.yaml",
    "yarn.lock", "bun.lock", "bun.lockb", "cargo.toml", "cargo.lock",
    "go.mod", "go.sum", "gemfile", "gemfile.lock", "composer.json",
    "composer.lock", "pom.xml", "build.gradle", "build.gradle.kts",
    "gradle.properties", "dockerfile", "containerfile", "makefile", "justfile",
    ".tool-versions", ".python-version", ".node-version", ".nvmrc",
    ".ruby-version", ".java-version", ".go-version", ".rust-toolchain",
    ".rust-toolchain.toml", "pixi.toml", "pixi.lock", "flake.nix", "flake.lock",
    "shell.nix", "devbox.json", ".npmrc", ".yarnrc.yml", "pnpm-workspace.yaml",
    "pnpmfile.cjs", "deno.json", "deno.jsonc", "bunfig.toml", "mix.exs",
    "rebar.config", "package.swift", "package.resolved", "cmakelists.txt",
    "meson.build", "build.sbt", "taskfile.yml", "procfile", "serverless.yml",
    "wrangler.toml", "vercel.json", "devcontainer.json", "bazel.lock",
    "module.bazel", "workspace.bazel", "workspace", "build",
}
_SKILL_ID_RE = re.compile(r"^[A-Za-z0-9_.@/-]{1,240}$")
_SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


@dataclass(frozen=True)
class SkillResource:
    path: str
    sha: str
    size: int
    resource_type: str


@dataclass(frozen=True)
class SkillTreePreview:
    repository: str
    commit: str
    skill_path: str
    resources: tuple[SkillResource, ...]
    unsupported: tuple[str, ...]
    total_bytes: int
    tree_complete: bool = False

    def to_dict(self) -> dict:
        return {
            "repository": self.repository,
            "commit": self.commit,
            "skill_path": self.skill_path,
            "resources": [asdict(item) for item in self.resources],
            "unsupported": list(self.unsupported),
            "file_count": len(self.resources) + len(self.unsupported),
            "total_bytes": self.total_bytes,
            "tree_complete": self.tree_complete,
            "installable": not self.unsupported,
            "execution_enabled": False,
        }


def _normalise_relative_path(value: object) -> str:
    if not isinstance(value, str) or not value or len(value) > 1024:
        raise ValueError("skill_tree_path_invalid")
    if "\\" in value or value.startswith("/") or value.endswith("/"):
        raise ValueError("skill_tree_path_not_canonical")
    parts = value.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError("skill_tree_path_traversal")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("skill_tree_path_control_character")
    try:
        # The Git tree path includes the repository prefix; enforce the selected
        # skill-relative depth separately after removing that prefix.
        validate_portable_relative_path(value, max_length=1024, max_depth=64)
    except ValueError as exc:
        raise ValueError("skill_tree_path_not_portable") from exc
    return value


def preview_skill_tree(
    entries: Iterable[dict],
    *,
    repository: str,
    commit: str,
    skill_path: str,
    tree_complete: bool,
) -> SkillTreePreview:
    """Validate all entries below one explicit skill directory and return a preview.

    Each entry is a Git tree item with path, mode, type, sha and (for blobs) size.
    Symlinks, submodules, executable blobs, duplicate/case-colliding paths, and
    resource-limit violations fail closed. Unsupported regular files are reported
    but never considered installable.
    """
    if tree_complete is not True:
        raise ValueError("skill_tree_listing_must_be_complete")
    if not isinstance(repository, str) or not re.fullmatch(
        r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}", repository
    ):
        raise ValueError("skill_tree_repository_invalid")
    if not isinstance(commit, str) or not _SHA_RE.fullmatch(commit):
        raise ValueError("skill_tree_commit_must_be_immutable_sha")
    selected = _normalise_relative_path(skill_path)
    materialised = list(entries)
    if len(materialised) > 10000:
        raise ValueError("skill_tree_listing_exceeds_limit")

    prefix = selected + "/"
    seen: set[str] = set()
    resources: list[SkillResource] = []
    unsupported: list[str] = []
    total = 0
    found_manifest = False

    for entry in materialised:
        if not isinstance(entry, dict):
            raise ValueError("skill_tree_entry_invalid")
        raw_path = _normalise_relative_path(entry.get("path"))
        if not raw_path.startswith(prefix):
            continue
        relative = raw_path[len(prefix):]
        if relative.count("/") + 1 > _MAX_DEPTH:
            raise ValueError("skill_tree_depth_limit")
        folded = raw_path.casefold()
        if folded in seen:
            raise ValueError("skill_tree_duplicate_or_case_collision")
        seen.add(folded)

        mode = entry.get("mode")
        kind = entry.get("type")
        sha = entry.get("sha")
        if mode == "120000" or kind == "commit":
            raise ValueError("skill_tree_symlink_or_submodule_rejected")
        if kind == "tree":
            # Git tree entries must have the canonical directory mode and a
            # valid immutable object ID. Do not silently accept malformed
            # directory metadata from an incomplete or untrusted API response.
            if mode != "040000":
                raise ValueError("skill_tree_directory_mode_invalid")
            if not isinstance(sha, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", sha):
                raise ValueError("skill_tree_directory_sha_invalid")
            continue
        if kind != "blob" or mode not in {"100644", "100755"}:
            raise ValueError("skill_tree_entry_type_rejected")
        if not isinstance(sha, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", sha):
            raise ValueError("skill_tree_blob_sha_invalid")
        size = entry.get("size")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise ValueError("skill_tree_file_size_invalid")
        if size > _MAX_FILE_BYTES:
            raise ValueError("skill_tree_file_size_limit")
        total += size
        if total > _MAX_TOTAL_BYTES:
            raise ValueError("skill_tree_total_size_limit")
        if mode == "100755":
            unsupported.append(relative + " (executable file)")
            continue
        basename = relative.rsplit("/", 1)[-1].casefold()
        if relative == "SKILL.md":
            found_manifest = True
        if (
            basename in _DEPENDENCY_MANIFEST_NAMES
            or (
                basename.startswith(("requirements", "constraints"))
                and basename.endswith((".txt", ".in"))
            )
            or (
                basename.startswith("environment")
                and basename.endswith((".yml", ".yaml"))
            )
        ):
            unsupported.append(
                relative + " (runtime/dependency manifest; requirements are not installed or executed)"
            )
            continue
        suffix = "." + basename.rsplit(".", 1)[-1] if "." in basename else ""
        if suffix not in _ALLOWED_SUFFIXES:
            unsupported.append(relative + " (unsupported resource type)")
            continue
        resources.append(SkillResource(relative, sha, size, suffix.lstrip(".")))

    if not found_manifest:
        raise ValueError("skill_tree_selected_path_missing_SKILL_md")
    if len(resources) + len(unsupported) > _MAX_FILES:
        raise ValueError("skill_tree_file_count_limit")
    resources.sort(key=lambda item: item.path.casefold())
    unsupported.sort(key=str.casefold)
    return SkillTreePreview(
        repository=repository,
        commit=commit.lower(),
        skill_path=selected,
        resources=tuple(resources),
        unsupported=tuple(unsupported),
        total_bytes=total,
        tree_complete=True,
    )

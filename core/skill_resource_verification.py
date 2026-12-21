"""Verify downloaded Agent Skill resources against a pinned Git tree preview.

This module verifies bytes only. It does not download, install, approve, import,
or execute third-party content.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
from typing import Mapping

from core.skill_resource_preview import SkillTreePreview


@dataclass(frozen=True)
class VerifiedSkillResource:
    path: str
    sha: str
    size: int
    content: bytes


@dataclass(frozen=True)
class VerifiedSkillTree:
    repository: str
    commit: str
    skill_path: str
    resources: tuple[VerifiedSkillResource, ...]
    total_bytes: int


def _git_blob_sha(content: bytes, *, object_format: str) -> str:
    if not isinstance(content, bytes):
        raise TypeError("skill_blob_content_must_be_bytes")
    header = b"blob " + str(len(content)).encode("ascii") + b"\0"
    if object_format == "sha1":
        digest = hashlib.sha1(header + content).hexdigest()
    elif object_format == "sha256":
        digest = hashlib.sha256(header + content).hexdigest()
    else:
        raise ValueError("skill_git_object_format_unsupported")
    return digest


def verify_skill_tree_blobs(
    preview: SkillTreePreview,
    blobs: Mapping[str, bytes],
) -> VerifiedSkillTree:
    """Verify an exact path-to-bytes mapping against the preview's Git blob IDs.

    The mapping must contain every supported preview resource and no extras.
    Git object format is inferred from the immutable commit SHA length. The
    preview itself must have been produced from the tree at that exact commit.
    """
    if not isinstance(preview, SkillTreePreview):
        raise TypeError("skill_tree_preview_required")
    if preview.tree_complete is not True:
        raise ValueError("skill_tree_preview_incomplete")
    if not isinstance(blobs, Mapping):
        raise TypeError("skill_blob_mapping_required")
    object_format = {40: "sha1", 64: "sha256"}.get(len(preview.commit))
    if object_format is None:
        raise ValueError("skill_tree_commit_must_be_immutable_sha")
    if preview.unsupported:
        raise ValueError("skill_tree_contains_unsupported_resources")

    expected = {item.path: item for item in preview.resources}
    supplied = set(blobs)
    if supplied != set(expected):
        raise ValueError("skill_blob_resource_set_mismatch")

    verified = []
    total = 0
    for path in sorted(expected, key=str.casefold):
        resource = expected[path]
        content = blobs[path]
        if not isinstance(content, bytes):
            raise TypeError("skill_blob_content_must_be_bytes")
        if len(content) != resource.size:
            raise ValueError("skill_blob_size_mismatch")
        if _git_blob_sha(content, object_format=object_format) != resource.sha:
            raise ValueError("skill_blob_digest_mismatch")
        total += len(content)
        verified.append(VerifiedSkillResource(
            path=path, sha=resource.sha, size=len(content), content=content,
        ))

    if total != preview.total_bytes:
        raise ValueError("skill_blob_total_size_mismatch")
    manifest = next((item for item in verified if item.path == "SKILL.md"), None)
    if manifest is None:
        raise ValueError("skill_blob_manifest_missing")
    # Parse the manifest only after its Git object ID and size are verified.
    # Parsing is data-only; it never loads or executes skill code.
    from core.skill_packs import read_skill_pack_bytes
    read_skill_pack_bytes(manifest.content, ".md")

    return VerifiedSkillTree(
        repository=preview.repository,
        commit=preview.commit,
        skill_path=preview.skill_path,
        resources=tuple(verified),
        total_bytes=total,
    )

"""Conservative path policy for explicitly selected device workspaces.

This helper rejects traversal and existing symlink/reparse-point components.
It is a preflight policy check, NOT a race-free filesystem sandbox: callers
must not use the returned path for privileged or untrusted operations until
an OS-handle-based executor with ACL and race protections is implemented.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path, PurePath
from typing import Iterable


_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)


class WorkspacePathDenied(PermissionError):
    """The requested path is outside the selected workspace policy."""


def _is_reparse_or_link(path: Path) -> bool:
    metadata = path.lstat()
    attributes = getattr(metadata, "st_file_attributes", 0)
    return stat.S_ISLNK(metadata.st_mode) or bool(attributes & _REPARSE_POINT)


def _has_link_component(path: Path) -> bool:
    """Detect links/reparse points in every existing component of an absolute path."""
    absolute = Path(os.path.abspath(path))
    components = list(reversed((absolute, *absolute.parents)))
    for component in components:
        try:
            if _is_reparse_or_link(component):
                return True
        except FileNotFoundError:
            # A missing component will be rejected by the subsequent strict resolve.
            continue
    return False


def resolve_selected_workspace_path(
    workspace_root: str | os.PathLike[str],
    relative_path: str | os.PathLike[str],
    *,
    allowed_roots: Iterable[str | os.PathLike[str]],
) -> Path:
    """Resolve an existing path under a caller-approved, explicitly selected root.

    Absolute paths, traversal segments, alternate streams, NULs, symlinks and
    Windows reparse points are denied. The requested target must already exist.
    """
    if not isinstance(relative_path, (str, os.PathLike)):
        raise WorkspacePathDenied("relative_path_required")
    raw = os.fspath(relative_path)
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise WorkspacePathDenied("invalid_relative_path")
    # Treat both separators as separators on every platform so a Windows
    # traversal string cannot bypass validation on POSIX test/development hosts.
    normalized = raw.replace("\\", "/")
    parts = normalized.split("/")
    if (
        normalized.startswith("/")
        or normalized.startswith("//")
        or (len(normalized) >= 2 and normalized[1] == ":")
        or any(part in ("", ".", "..") for part in parts)
        or any(":" in part for part in parts)
    ):
        raise WorkspacePathDenied("path_must_be_relative_and_normalized")
    requested = PurePath(*parts)
    root_input = Path(workspace_root).expanduser()
    try:
        if _has_link_component(root_input):
            raise WorkspacePathDenied("workspace_root_link_not_allowed")
        root = root_input.resolve(strict=True)
        if not root.is_dir():
            raise WorkspacePathDenied("workspace_root_must_be_directory")
        root_stat = root.stat()
        if not stat.S_ISDIR(root_stat.st_mode):
            raise WorkspacePathDenied("workspace_root_must_be_directory")
        approved = False
        for candidate in allowed_roots:
            candidate_path = Path(candidate).expanduser()
            try:
                if _has_link_component(candidate_path):
                    continue
                candidate_resolved = candidate_path.resolve(strict=True)
                if root == candidate_resolved:
                    approved = True
                    break
            except (OSError, RuntimeError):
                continue
        if not approved:
            raise WorkspacePathDenied("workspace_root_not_approved")
        current = root
        for part in requested.parts:
            current = current / part
            if _is_reparse_or_link(current):
                raise WorkspacePathDenied("symlink_or_reparse_point_not_allowed")
        resolved = current.resolve(strict=True)
        if not resolved.is_relative_to(root):
            raise WorkspacePathDenied("path_escapes_workspace")
        if not resolved.exists():
            raise WorkspacePathDenied("path_not_found")
        return resolved
    except WorkspacePathDenied:
        raise
    except (OSError, RuntimeError, ValueError) as exc:
        raise WorkspacePathDenied("workspace_path_unavailable") from exc

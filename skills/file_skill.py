"""Read-only directory listing using pinned, no-follow workspace handles."""
from __future__ import annotations

import os
import stat
import weakref
from pathlib import Path

from .base import Skill, SkillResult


SECURE_DESCRIPTOR_ACCESS = (
    hasattr(os, "O_NOFOLLOW")
    and os.open in os.supports_dir_fd
    and os.scandir in os.supports_fd
    and os.stat in os.supports_dir_fd
    and os.stat in os.supports_follow_symlinks
)
_MAX_ENTRIES = 100
_BLOCKED_NAMES = frozenset({
    ".git", ".venv", "venv", "node_modules", "__pycache__",
    ".ssh", ".aws", ".azure", ".config",
})


class FileSkill(Skill):
    name = "files"
    max_argument_length = 1000
    description = (
        "List entries beneath the configured workspace using secure "
        "descriptor-relative traversal; never reads or modifies file contents."
    )

    def __init__(self, workspace: str | Path = "."):
        self.workspace = Path(workspace).expanduser().resolve()
        self._root_fd: int | None = None
        self._root_finalizer = None
        if not self.workspace.is_dir() or not SECURE_DESCRIPTOR_ACCESS:
            return
        try:
            self._root_fd = os.open(
                self.workspace,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW,
            )
            if not stat.S_ISDIR(os.fstat(self._root_fd).st_mode):
                os.close(self._root_fd)
                self._root_fd = None
                return
            self._root_finalizer = weakref.finalize(self, os.close, self._root_fd)
        except OSError:
            self._root_fd = None

    def close(self) -> None:
        """Release the pinned workspace descriptor."""
        if self._root_finalizer is not None and self._root_finalizer.alive:
            self._root_finalizer()

    @staticmethod
    def _parts(relative: str) -> tuple[str, ...]:
        if not isinstance(relative, str) or not relative or len(relative) > 1000 or "\x00" in relative:
            raise ValueError("Path must be bounded relative text.")
        candidate = Path(relative)
        if candidate.is_absolute() or any(part in ("..", "") for part in candidate.parts):
            raise ValueError("Absolute paths and parent traversal are not allowed.")
        parts = tuple(part for part in candidate.parts if part not in (".", ""))
        if any(
            part.casefold() in _BLOCKED_NAMES
            or part.casefold().startswith(".env")
            or any(word in part.casefold() for word in ("secret", "credential", "password", "private_key", "token"))
            for part in parts
        ):
            raise ValueError("Path is excluded by workspace safety policy.")
        return parts

    def execute(self, argument: str = "") -> SkillResult:
        # The generic Skill wrapper truncates arguments for ordinary tools.
        # A filesystem path must be rejected, never silently changed.
        if not isinstance(argument, str) or len(argument) > self.max_argument_length:
            return SkillResult(False, "Path must be text of at most 1000 characters.")
        return super().execute(argument)

    def run(self, argument: str = "") -> SkillResult:
        if self._root_fd is None:
            return SkillResult(
                False,
                "Secure workspace listing is unavailable on this platform or workspace.",
            )
        relative = argument if argument else "."
        try:
            parts = self._parts(relative)
        except (TypeError, ValueError):
            return SkillResult(False, "Path is not an allowed workspace-relative directory.")

        flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | os.O_NOFOLLOW
        current_fd = None
        try:
            current_fd = os.dup(self._root_fd)
            for part in parts:
                next_fd = os.open(part, flags, dir_fd=current_fd)
                os.close(current_fd)
                current_fd = next_fd
            if not stat.S_ISDIR(os.fstat(current_fd).st_mode):
                return SkillResult(False, "Only workspace directories can be listed.")

            names = []
            truncated = False
            with os.scandir(current_fd) as entries:
                for entry in entries:
                    if len(names) >= _MAX_ENTRIES:
                        truncated = True
                        break
                    name = entry.name
                    if (
                        name.casefold() in _BLOCKED_NAMES
                        or name.casefold().startswith(".env")
                        or any(word in name.casefold() for word in (
                            "secret", "credential", "password", "private_key", "token"
                        ))
                    ):
                        continue
                    try:
                        metadata = os.stat(name, dir_fd=current_fd, follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISLNK(metadata.st_mode):
                        continue
                    if stat.S_ISDIR(metadata.st_mode):
                        kind = "directory"
                    elif stat.S_ISREG(metadata.st_mode):
                        kind = "file"
                    else:
                        continue
                    names.append({"name": name, "type": kind})
            names.sort(key=lambda item: (item["type"] != "directory", item["name"].casefold()))
            location = "/".join(parts) if parts else "."
            suffix = " (results truncated)" if truncated else ""
            return SkillResult(
                True,
                f"Listed {len(names)} entries in {location}{suffix}.",
                {"path": location, "entries": names, "truncated": truncated, "read_only": True},
            )
        except (OSError, ValueError):
            return SkillResult(False, "Directory could not be opened safely.")
        finally:
            if current_fd is not None:
                try:
                    os.close(current_fd)
                except OSError:
                    pass

"""Portable Yuki config and data locations.

A source checkout keeps its existing repository-local defaults. An installed
application stores mutable configuration and data in the user's OS config/data
directories unless YUKI_CONFIG or YUKI_HOME explicitly overrides them.
"""
from __future__ import annotations

import os
import stat
import sys
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
_WINDOWS_REPARSE_POINT = 0x400


def _user_config_root() -> Path:
    if os.name == "nt":
        base = os.environ.get("APPDATA")
        return Path(base).expanduser() / "Yuki" if base else Path.home() / "AppData" / "Roaming" / "Yuki"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Yuki"
    base = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return (Path(base).expanduser() if base else Path.home() / ".config") / "yuki"


def _user_data_root() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        return Path(base).expanduser() / "Yuki" if base else Path.home() / "AppData" / "Local" / "Yuki"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Yuki" / "Data"
    base = os.environ.get("XDG_DATA_HOME", "").strip()
    return (Path(base).expanduser() if base else Path.home() / ".local" / "share") / "yuki"


def data_root() -> Path:
    configured = os.environ.get("YUKI_HOME", "").strip()
    if configured:
        root = Path(configured).expanduser()
        if not root.is_absolute():
            root = (REPOSITORY_ROOT / root).resolve()
        return root.resolve()
    if (REPOSITORY_ROOT / "config.yaml").is_file():
        return REPOSITORY_ROOT.resolve()
    return _user_data_root().resolve()


def desktop_data_root() -> Path:
    """Return the private profile directory shared by native desktop services."""
    return (data_root() / ".yuki").resolve()


def _is_reparse_point(info: os.stat_result) -> bool:
    attributes = getattr(info, "st_file_attributes", 0)
    return bool(attributes & _WINDOWS_REPARSE_POINT)


def _normalize_known_system_alias(path: Path) -> Path:
    """Normalize macOS's documented /var alias without resolving user paths.

    macOS exposes temporary and variable data under /var, which is a system
    symlink to /private/var. Treat only this exact OS-managed alias as a
    canonical mount path; arbitrary user-controlled symlinks remain rejected.
    """
    if sys.platform != "darwin":
        return path
    system_var = Path("/var")
    try:
        if (
            os.path.islink(system_var)
            and os.path.realpath(system_var) == "/private/var"
            and (path == system_var or system_var in path.parents)
        ):
            return Path("/private/var") / path.relative_to(system_var)
    except OSError:
        # Leave the path unchanged; the component validator will fail closed.
        return path
    return path


def ensure_private_directory(path: str | Path) -> Path:
    """Create and validate a directory without resolving away linked components.

    Every existing component is checked with lstat before use. This rejects
    symlinks and Windows reparse points, including junctions. The path-based
    checks are not a race-resistant handle-relative traversal primitive: callers
    exposed to a hostile concurrent filesystem actor must use a stronger
    platform-specific workspace adapter or fail closed.
    """
    target = _normalize_known_system_alias(Path(path).expanduser().absolute())
    anchor = Path(target.anchor)
    if not target.anchor:
        raise ValueError("Private directory path must be absolute.")
    current = anchor
    for component in target.parts[1:]:
        current = current / component
        try:
            info = current.lstat()
        except FileNotFoundError:
            try:
                current.mkdir(mode=0o700)
            except FileExistsError:
                # Another process may have created it; validate what won.
                pass
            try:
                info = current.lstat()
            except OSError as exc:
                raise OSError("Could not validate private directory component.") from exc
            if not stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode) or _is_reparse_point(info):
                raise NotADirectoryError(f"Unsafe private directory component: {current}")
            if os.name == "posix":
                current.chmod(0o700)
            continue
        except OSError as exc:
            raise OSError("Could not inspect private directory component.") from exc
        if stat.S_ISLNK(info.st_mode) or _is_reparse_point(info):
            raise OSError(f"Private directory path must not contain links or reparse points: {current}")
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError(str(current))
    return target


def user_config_path() -> Path:
    """Return the per-user configuration path, independent of checkout files."""
    return (_user_config_root() / "config.yaml").resolve()


def config_path() -> Path:
    configured = os.environ.get("YUKI_CONFIG", "").strip()
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = (REPOSITORY_ROOT / path).resolve()
        return path.resolve()
    user_config = _user_config_root() / "config.yaml"
    if user_config.is_file():
        return user_config.resolve()
    source_config = REPOSITORY_ROOT / "config.yaml"
    if source_config.is_file():
        return source_config.resolve()
    return user_config.resolve()


def workspace_path(configured_workspace: str) -> Path:
    """Resolve relative workspace paths under YUKI_HOME or the user data root."""
    value = Path(configured_workspace).expanduser()
    if value.is_absolute():
        return value.resolve()
    return (data_root() / value).resolve()

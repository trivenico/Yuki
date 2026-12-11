"""Per-user, reversible OS startup integration for Yuki Desktop.

Startup registration never elevates privileges and never stores credentials.
It launches the same desktop entrypoint used by an interactive user.
"""
from __future__ import annotations

import argparse
import os
import plistlib
import shlex
import sys
from pathlib import Path
from typing import Sequence


APP_NAME = "Yuki"
MAC_LABEL = "com.yuki.desktop"
WINDOWS_RUN_KEY = r"Software\\Microsoft\\Windows\\CurrentVersion\\Run"


class AutoStartError(RuntimeError):
    """Raised when the operating-system startup entry cannot be managed."""


def _safe_path(value: str | os.PathLike[str]) -> str:
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise AutoStartError("Startup executable path must be absolute.")
    rendered = str(path)
    if any(ord(char) < 32 or ord(char) == 127 for char in rendered):
        raise AutoStartError("Startup executable path contains control characters.")
    return rendered


def _command(executable: str | os.PathLike[str] | None = None,
             *, frozen: bool | None = None,
             system: str | None = None) -> list[str]:
    system = system or sys.platform
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    executable_path = _safe_path(executable or sys.executable)
    if frozen:
        return [executable_path]
    if system == "win32" and Path(executable_path).name.lower() == "python.exe":
        pythonw = str(Path(executable_path).with_name("pythonw.exe"))
        if Path(pythonw).is_file():
            executable_path = pythonw
    return [executable_path, "-m", "ui.desktop.launch"]


def _linux_exec(arguments: Sequence[str]) -> str:
    # Desktop Entry Exec quoting is not shell quoting. Quote each argument
    # using the freedesktop double-quote rules and reject unsupported controls.
    rendered = []
    for argument in arguments:
        if any(ord(char) < 32 or ord(char) == 127 for char in argument):
            raise AutoStartError("Startup arguments contain control characters.")
        escaped = argument.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
        rendered.append('"' + escaped + '"')
    return " ".join(rendered)


def enable(*, system: str | None = None, home: str | os.PathLike[str] | None = None,
           executable: str | os.PathLike[str] | None = None,
           frozen: bool | None = None) -> Path | str:
    """Register Yuki for the current user only; does not require elevation."""
    system = system or sys.platform
    root = Path(home).expanduser() if home is not None else Path.home()
    command = _command(executable, frozen=frozen, system=system)

    if system == "win32":
        try:
            import winreg
            value = __import__("subprocess").list2cmdline(command)
            with winreg.CreateKeyEx(
                winreg.HKEY_CURRENT_USER, WINDOWS_RUN_KEY, 0,
                winreg.KEY_SET_VALUE,
            ) as key:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, value)
            return WINDOWS_RUN_KEY
        except (OSError, ImportError) as exc:
            raise AutoStartError("Could not register Yuki in the current user's startup settings.") from exc

    if system == "darwin":
        target = root / "Library" / "LaunchAgents" / (MAC_LABEL + ".plist")
        payload = {
            "Label": MAC_LABEL,
            "ProgramArguments": command,
            "RunAtLoad": True,
            "ProcessType": "Background",
        }
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_suffix(".plist.tmp")
            temporary.write_bytes(plistlib.dumps(payload, fmt=plistlib.FMT_XML, sort_keys=True))
            os.chmod(temporary, 0o600)
            temporary.replace(target)
            return target
        except OSError as exc:
            raise AutoStartError("Could not write the current user's macOS LaunchAgent.") from exc

    if system.startswith("linux"):
        target = root / ".config" / "autostart" / "yuki.desktop"
        content = (
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Version=1.0\n"
            "Name=Yuki\n"
            "Comment=Start Yuki when this user signs in\n"
            f"Exec={_linux_exec(command)}\n"
            "Terminal=false\n"
            "X-GNOME-Autostart-enabled=true\n"
        )
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_suffix(".desktop.tmp")
            temporary.write_text(content, encoding="utf-8")
            os.chmod(temporary, 0o600)
            temporary.replace(target)
            return target
        except OSError as exc:
            raise AutoStartError("Could not write the current user's Linux autostart entry.") from exc

    raise AutoStartError(f"Automatic startup is not supported on platform {system!r}.")


def disable(*, system: str | None = None,
            home: str | os.PathLike[str] | None = None) -> bool:
    """Remove only Yuki's own current-user startup registration."""
    system = system or sys.platform
    root = Path(home).expanduser() if home is not None else Path.home()
    if system == "win32":
        try:
            import winreg
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, WINDOWS_RUN_KEY, 0, winreg.KEY_SET_VALUE,
            ) as key:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                    return True
                except FileNotFoundError:
                    return False
        except FileNotFoundError:
            return False
        except (OSError, ImportError) as exc:
            raise AutoStartError("Could not remove Yuki from the current user's startup settings.") from exc
    if system == "darwin":
        target = root / "Library" / "LaunchAgents" / (MAC_LABEL + ".plist")
    elif system.startswith("linux"):
        target = root / ".config" / "autostart" / "yuki.desktop"
    else:
        raise AutoStartError(f"Automatic startup is not supported on platform {system!r}.")
    try:
        target.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise AutoStartError("Could not remove Yuki's current-user startup entry.") from exc


def is_enabled(*, system: str | None = None,
               home: str | os.PathLike[str] | None = None) -> bool:
    """Report whether Yuki's current-user startup entry exists."""
    system = system or sys.platform
    root = Path(home).expanduser() if home is not None else Path.home()
    if system == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WINDOWS_RUN_KEY) as key:
                winreg.QueryValueEx(key, APP_NAME)
                return True
        except (FileNotFoundError, OSError, ImportError):
            return False
    if system == "darwin":
        target = root / "Library" / "LaunchAgents" / (MAC_LABEL + ".plist")
    elif system.startswith("linux"):
        target = root / ".config" / "autostart" / "yuki.desktop"
    else:
        return False
    return target.is_file()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage Yuki's current-user startup behavior.")
    parser.add_argument("action", choices=("enable", "disable", "status"))
    args = parser.parse_args(argv)
    try:
        if args.action == "enable":
            enable()
            print("Yuki will start automatically when this user signs in.")
        elif args.action == "disable":
            removed = disable()
            print("Yuki automatic startup disabled." if removed else "Yuki automatic startup was already disabled.")
        else:
            print("enabled" if is_enabled() else "disabled")
        return 0
    except AutoStartError as exc:
        print(f"Yuki startup setting failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

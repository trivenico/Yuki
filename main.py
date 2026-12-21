"""Lightweight canonical launcher for the Yuki CLI and guarded terminal.

Keep this module safe to import in minimal installations. CLI and terminal
implementation modules are loaded only when their surface is selected.
The authenticated local web/API is available through the explicit `web` command;
the native desktop is available through the explicit `desktop` command. Both
surfaces load their own security-aware runtime only when selected.
"""
from __future__ import annotations

import sys
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch explicit CLI commands or start the guarded integrated terminal."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] == "desktop":
        if len(arguments) != 1:
            print("The desktop command does not accept additional arguments.", file=sys.stderr)
            return 2
        from ui.desktop.launch import run as run_desktop

        return int(run_desktop())

    if arguments:
        from yuki_cli import run_cli

        return int(run_cli(arguments))

    from integrated_terminal import main as run_integrated_terminal

    run_integrated_terminal()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

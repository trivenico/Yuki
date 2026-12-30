"""Canonical, lightweight entry point for every supported Yuki surface.

Keep this module safe to import in minimal installations. Application
composition stays in domain/runtime modules; this file only dispatches to the
selected surface and imports that surface lazily.
"""
from __future__ import annotations

import sys
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch persistent chat, CLI, authenticated web/API, desktop, or terminal."""
    arguments = list(sys.argv[1:] if argv is None else argv)

    if arguments and arguments[0] == "chat":
        if len(arguments) != 1:
            print("The chat command does not accept additional arguments.", file=sys.stderr)
            return 2
        from core.yuki_application_runtime import run_local_chat

        return int(run_local_chat())

    if arguments and arguments[0] in {"standby", "terminal"}:
        if len(arguments) != 1:
            print("The standby command does not accept additional arguments.", file=sys.stderr)
            return 2
        from integrated_terminal import main as run_integrated_terminal

        run_integrated_terminal()
        return 0

    if arguments and arguments[0] == "desktop":
        if len(arguments) != 1:
            print("The desktop command does not accept additional arguments.", file=sys.stderr)
            return 2
        from ui.desktop.launch import run as run_desktop

        return int(run_desktop())

    if arguments and arguments[0] == "web":
        if len(arguments) != 1:
            print("The web command does not accept additional arguments.", file=sys.stderr)
            return 2
        from api.launcher import main as run_web

        result = run_web()
        return int(result or 0)

    if arguments and arguments[0] == "db-migrate":
        from core.postgres_migrations import main as run_database_migrations

        return int(run_database_migrations(arguments[1:]) or 0)

    if arguments:
        from yuki_cli import run_cli

        return int(run_cli(arguments))

    from integrated_terminal import main as run_integrated_terminal

    run_integrated_terminal()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Lightweight canonical launcher for the Yuki CLI and guarded terminal.

Keep this module safe to import in minimal installations. CLI and terminal
implementation modules are loaded only when their surface is selected. The
authenticated API and native desktop still use their dedicated launch paths;
they are not yet dispatched by this module.
"""
from __future__ import annotations

import sys
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch explicit CLI commands or start the guarded integrated terminal."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments:
        from yuki_cli import run_cli

        return int(run_cli(arguments))

    from integrated_terminal import main as run_integrated_terminal

    run_integrated_terminal()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

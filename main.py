"""Lightweight canonical launcher for every Yuki entry surface.

Keep this module safe to import in minimal installations. Optional terminal,
desktop, API, voice and specialist dependencies are loaded only by the selected
runtime, not while packaging metadata or CLI commands are being resolved.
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

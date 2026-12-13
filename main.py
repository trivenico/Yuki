"""Lightweight canonical launcher for every Yuki entry surface."""
from __future__ import annotations

import sys
from collections.abc import Sequence


def main(argv: Sequence[str] | None = None) -> int:
    """Dispatch CLI commands or start the integrated interactive terminal."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments:
        from yuki_cli import run_cli

        return int(run_cli(arguments))

    from integrated_terminal import main as run_integrated_terminal

    run_integrated_terminal()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

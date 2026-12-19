"""Backward-compatible web launcher delegating to the canonical API runtime.

Use `python main.py web` for the supported CLI entrypoint. This module remains
for existing scripts and delegates app construction to api.launcher so there is
only one web composition path.
"""
from __future__ import annotations


def create_app():
    """Return the canonical authenticated ASGI application."""
    from api.launcher import create_app as build_canonical_app

    return build_canonical_app()


def main() -> int:
    """Start the canonical web server."""
    from api.launcher import main as run_canonical_server

    return int(run_canonical_server())


if __name__ == "__main__":
    raise SystemExit(main())

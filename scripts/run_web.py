"""Backward-compatible script entry point for the canonical Yuki web runtime.

All application composition lives in :mod:`api.launcher`. Keeping this
compatibility module as a delegating shim prevents the historical script path
from silently constructing a second, less capable web application.
"""
from __future__ import annotations

from api import launcher


def create_app():
    """Delegate application construction to the canonical API launcher."""
    return launcher.create_app()


def main() -> int:
    """Delegate server startup and bind policy to the canonical API launcher."""
    return int(launcher.main())


if __name__ == "__main__":
    raise SystemExit(main())

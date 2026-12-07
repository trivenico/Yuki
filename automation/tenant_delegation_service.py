"""Managed process entry point for tenant delegation recovery.

The operator supplies a trusted factory using
YUKI_TENANT_DELEGATION_SUPERVISOR_FACTORY=module:callable. The factory is
responsible for constructing the authenticated tenant context, coordinator,
durable stores, evaluator and bounded plan registry. Task/model input never
selects imports or service identity.
"""
from __future__ import annotations

import importlib
import os
import re
import signal
from typing import Callable

from automation.tenant_delegation_supervisor import TenantDelegationSupervisor

_FACTORY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")


def load_supervisor_factory(spec: str) -> Callable[[], TenantDelegationSupervisor]:
    """Load a trusted operator factory; reject arbitrary expression syntax."""
    if not isinstance(spec, str) or len(spec) > 240 or not _FACTORY.fullmatch(spec):
        raise ValueError("tenant delegation factory must use module:callable syntax")
    module_name, attribute = spec.split(":", 1)
    module = importlib.import_module(module_name)
    factory = getattr(module, attribute, None)
    if not callable(factory):
        raise TypeError("configured tenant delegation factory is not callable")
    return factory


def build_configured_supervisor(
    factory: Callable[[], TenantDelegationSupervisor],
) -> TenantDelegationSupervisor:
    """Construct and validate the supervisor before starting its service loop."""
    if not callable(factory):
        raise TypeError("tenant delegation factory must be callable")
    supervisor = factory()
    if type(supervisor) is not TenantDelegationSupervisor:
        raise TypeError("factory must return TenantDelegationSupervisor")
    return supervisor


def main() -> int:
    """Run until SIGINT/SIGTERM; the host owns process lifecycle."""
    spec = os.environ.get("YUKI_TENANT_DELEGATION_SUPERVISOR_FACTORY", "").strip()
    if not spec:
        raise SystemExit(
            "Set YUKI_TENANT_DELEGATION_SUPERVISOR_FACTORY=trusted_module:create_supervisor"
        )

    supervisor: TenantDelegationSupervisor | None = None
    shutdown_requested = False
    previous_handlers = {}

    def request_shutdown(_signum, _frame) -> None:
        nonlocal shutdown_requested
        shutdown_requested = True
        if supervisor is not None:
            supervisor.request_shutdown()

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.signal(signum, request_shutdown)
        factory = load_supervisor_factory(spec)
        supervisor = build_configured_supervisor(factory)
        if shutdown_requested:
            supervisor.request_shutdown()
        supervisor.run_until_shutdown()
    finally:
        if supervisor is not None:
            supervisor.request_shutdown()
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

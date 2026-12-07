"""Dedicated host-process entry point for tenant-bound specialist workers.

The operator supplies a trusted factory using
YUKI_TENANT_SPECIALIST_WORKER_FACTORY=module:callable. Authentication,
TaskOwnerContext resolution, storage, service identity and authorization are
constructed by that trusted factory; task/model data never selects imports.
"""
from __future__ import annotations

import importlib
import os
import re
import signal
from typing import Callable

from automation.tenant_specialist_worker_supervisor import TenantSpecialistWorkerSupervisor

_FACTORY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")


def load_supervisor_factory(spec: str) -> Callable[[], TenantSpecialistWorkerSupervisor]:
    """Load an operator-configured factory; never evaluate configuration as code."""
    if not isinstance(spec, str) or len(spec) > 240 or not _FACTORY.fullmatch(spec):
        raise ValueError("tenant worker factory must use module:callable syntax.")
    module_name, attribute = spec.split(":", 1)
    module = importlib.import_module(module_name)
    factory = getattr(module, attribute, None)
    if not callable(factory):
        raise TypeError("configured tenant worker factory is not callable.")
    return factory


def build_configured_supervisor(
    factory: Callable[[], TenantSpecialistWorkerSupervisor],
) -> TenantSpecialistWorkerSupervisor:
    """Construct and validate the tenant supervisor before it starts polling."""
    if not callable(factory):
        raise TypeError("tenant worker factory must be callable.")
    supervisor = factory()
    if not isinstance(supervisor, TenantSpecialistWorkerSupervisor):
        raise TypeError("factory must return TenantSpecialistWorkerSupervisor.")
    return supervisor


def main() -> int:
    """Run the trusted tenant worker supervisor until SIGINT/SIGTERM."""
    spec = os.environ.get("YUKI_TENANT_SPECIALIST_WORKER_FACTORY", "").strip()
    if not spec:
        raise SystemExit(
            "Set YUKI_TENANT_SPECIALIST_WORKER_FACTORY=trusted_module:create_supervisor."
        )
    supervisor: TenantSpecialistWorkerSupervisor | None = None
    pending_shutdown = [False]
    previous_handlers = {}

    def request_shutdown(_signum, _frame) -> None:
        pending_shutdown[0] = True
        if supervisor is not None:
            supervisor.request_shutdown()

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.signal(signum, request_shutdown)
        factory = load_supervisor_factory(spec)
        supervisor = build_configured_supervisor(factory)
        if pending_shutdown[0]:
            supervisor.request_shutdown()
        supervisor.run_until_shutdown()
    except BaseException as run_error:
        if supervisor is not None:
            try:
                supervisor.close()
            except BaseException as cleanup_error:
                add_note = getattr(run_error, "add_note", None)
                if callable(add_note):
                    add_note(
                        "Tenant worker service cleanup also failed "
                        f"({type(cleanup_error).__name__})."
                    )
                else:
                    run_error.__context__ = cleanup_error
        raise
    else:
        supervisor.close()
    finally:
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

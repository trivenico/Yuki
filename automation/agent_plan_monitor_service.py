"""Dedicated host-process entry point for delegated-plan lifecycle monitoring.

The operator supplies a trusted Python factory using YUKI_AGENT_PLAN_MONITOR_FACTORY
(module:callable). Task/model payloads never select imports or service configuration.
"""
from __future__ import annotations

import importlib
import os
import re
import signal
from threading import Event
from typing import Callable

from automation.agent_plan_monitor_supervisor import AgentPlanMonitorSupervisor

_FACTORY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")


def load_supervisor_factory(spec: str) -> Callable[[], AgentPlanMonitorSupervisor]:
    """Load an operator-configured factory; never evaluate configuration as code."""
    if not isinstance(spec, str) or len(spec) > 240 or not _FACTORY.fullmatch(spec):
        raise ValueError("plan-monitor factory must use module:callable syntax")
    module_name, attribute = spec.split(":", 1)
    module = importlib.import_module(module_name)
    factory = getattr(module, attribute, None)
    if not callable(factory):
        raise TypeError("configured plan-monitor factory is not callable")
    return factory


def build_configured_supervisor(
    factory: Callable[[], AgentPlanMonitorSupervisor],
) -> AgentPlanMonitorSupervisor:
    """Construct and validate the host-owned monitor service before it runs."""
    if not callable(factory):
        raise TypeError("plan-monitor factory must be callable")
    supervisor = factory()
    if not isinstance(supervisor, AgentPlanMonitorSupervisor):
        raise TypeError("factory must return AgentPlanMonitorSupervisor")
    return supervisor


def main() -> int:
    """Run until SIGINT/SIGTERM, then stop and close the configured supervisor."""
    spec = os.environ.get("YUKI_AGENT_PLAN_MONITOR_FACTORY", "")
    shutdown_requested = Event()
    supervisor: AgentPlanMonitorSupervisor | None = None
    previous_handlers = {}

    def request_shutdown(signum, frame) -> None:
        shutdown_requested.set()
        if supervisor is not None:
            supervisor.request_shutdown()

    for signum in (signal.SIGINT, signal.SIGTERM):
        previous_handlers[signum] = signal.signal(signum, request_shutdown)

    try:
        factory = load_supervisor_factory(spec)
        supervisor = build_configured_supervisor(factory)
        if shutdown_requested.is_set():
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
                        "Plan-monitor service cleanup also failed "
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

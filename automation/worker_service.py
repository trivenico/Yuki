"""Dedicated process entry point for the Yuki specialist worker service."""
from __future__ import annotations

import importlib
import os
import re
import signal
from typing import Callable

from automation.specialist_worker_supervisor import SpecialistWorkerSupervisor
from automation.task_runtime import TaskRecoveryCallback

_FACTORY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")


def load_supervisor_factory(spec: str) -> Callable[[], SpecialistWorkerSupervisor]:
    """Load an operator-configured factory; never evaluate a string as code."""
    if not isinstance(spec, str) or len(spec) > 240 or not _FACTORY.fullmatch(spec):
        raise ValueError("worker supervisor factory must use module:callable syntax.")
    module_name, attribute = spec.split(":", 1)
    module = importlib.import_module(module_name)
    factory = getattr(module, attribute, None)
    if not callable(factory):
        raise TypeError("configured worker supervisor factory is not callable.")
    return factory


def parse_execution_mode(value: str | None) -> str:
    """Parse the explicit sandbox mode; absence preserves legacy direct mode."""
    mode = "direct" if value is None else value.strip()
    if mode not in {"direct", "gate_first"}:
        raise ValueError("YUKI_SANDBOX_EXECUTION_MODE must be direct or gate_first.")
    return mode


def parse_active_approval_requirement(value: str | None) -> bool:
    """Parse the opt-in deployment gate for transactional approval-session checks."""
    if value is None:
        return False
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off", ""}:
        return False
    raise ValueError(
        "YUKI_REQUIRE_ACTIVE_APPROVAL_SESSIONS must be a boolean value."
    )


def build_configured_supervisor(
    factory: Callable[[], SpecialistWorkerSupervisor],
    mode: str,
    *,
    require_active_approval_sessions: bool = False,
) -> SpecialistWorkerSupervisor:
    """Construct and validate the supervisor before it can start workers."""
    if not callable(factory):
        raise TypeError("worker supervisor factory must be callable.")
    if mode not in {"direct", "gate_first"}:
        raise ValueError("unsupported worker sandbox execution mode.")
    supervisor = factory()
    if not isinstance(supervisor, SpecialistWorkerSupervisor):
        raise TypeError("worker factory must return SpecialistWorkerSupervisor.")

    # A factory may have registered sessions before returning. Any subsequent
    # preflight failure must fence and close those sessions before propagating.
    try:
        recovery_callback = getattr(supervisor, "recovery_callback", None)
        if not isinstance(recovery_callback, TaskRecoveryCallback):
            raise ValueError(
                "worker supervisor factory must configure a pre-authorized TaskRuntime recovery callback."
            )
        coordinator = getattr(supervisor, "coordinator", None)
        if coordinator is not None:
            coordinator_runtime = getattr(coordinator, "runtime", None)
            if coordinator_runtime is not recovery_callback.runtime:
                raise ValueError(
                    "worker coordinator, recovery callback, and registered workers "
                    "must share one TaskRuntime."
                )
        if not isinstance(require_active_approval_sessions, bool):
            raise TypeError("require_active_approval_sessions must be a boolean.")
        for registered in supervisor.workers:
            runtime = registered.worker.runtime
            if runtime is not recovery_callback.runtime:
                raise ValueError(
                    "worker recovery callback and registered workers must share one TaskRuntime."
                )
            if require_active_approval_sessions:
                store = getattr(runtime, "store", None)
                if not getattr(store, "require_active_approval_sessions", False):
                    raise ValueError(
                        "deployment requires active approval-session checks on every worker TaskRuntime."
                    )
                # Validate the complete SQLite authority chain before the
                # supervisor starts any adapter. RegisteredSpecialistWorker
                # repeats this check at start, but that is too late to prevent
                # a partially registered multi-worker deployment.
                registry = getattr(registered, "registry", None)
                store_path = getattr(store, "database_path", None)
                registry_path = getattr(registry, "database_path", None)
                try:
                    import os
                    shared_database = (
                        isinstance(store_path, (str, bytes, os.PathLike))
                        and isinstance(registry_path, (str, bytes, os.PathLike))
                        and os.path.samefile(store_path, registry_path)
                    )
                except OSError:
                    shared_database = False
                if not shared_database:
                    raise ValueError(
                        "strict approval-session deployments require each worker registry "
                        "and workflow store to share the same SQLite database."
                    )
        if mode == "gate_first":
            from automation.gate_first_worker_deployment import validate_gate_first_supervisor
            supervisor = validate_gate_first_supervisor(supervisor)
        return supervisor
    except BaseException as validation_error:
        try:
            supervisor.close()
        except BaseException as cleanup_error:
            add_note = getattr(validation_error, "add_note", None)
            if callable(add_note):
                add_note(
                    "Worker supervisor cleanup also failed during preflight "
                    f"({type(cleanup_error).__name__})."
                )
            else:
                validation_error.__context__ = cleanup_error
        raise


def main() -> None:
    spec = os.environ.get("YUKI_WORKER_SUPERVISOR_FACTORY", "").strip()
    if not spec:
        raise SystemExit("Set YUKI_WORKER_SUPERVISOR_FACTORY=trusted_module:create_supervisor.")
    try:
        mode = parse_execution_mode(os.environ.get("YUKI_SANDBOX_EXECUTION_MODE"))
        require_active_approval_sessions = parse_active_approval_requirement(
            os.environ.get("YUKI_REQUIRE_ACTIVE_APPROVAL_SESSIONS")
        )
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    previous_handlers = {}
    supervisor = None
    pending_signal = [None]

    def request_shutdown(signum, _frame):
        # Before the factory returns, remember the signal without interrupting
        # construction; the returned supervisor can then close any sessions.
        # Once available, unwind the run loop so cleanup happens outside this
        # callback rather than acquiring locks or joining heartbeat threads here.
        if supervisor is None:
            pending_signal[0] = signum
            return
        if signum == signal.SIGINT:
            raise KeyboardInterrupt
        raise SystemExit(128 + signum)

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.signal(signum, request_shutdown)

        factory = load_supervisor_factory(spec)
        supervisor = build_configured_supervisor(
            factory,
            mode,
            require_active_approval_sessions=require_active_approval_sessions,
        )
        try:
            if pending_signal[0] is not None:
                # The signal arrived while importing or constructing the factory.
                # Perform session fencing now, on the service thread. Keep this
                # inside the guarded block so a partial fence failure still
                # triggers the final close retry below.
                supervisor.request_shutdown()
            supervisor.run_until_shutdown()
        except BaseException as run_error:
            try:
                supervisor.close()
            except BaseException as cleanup_error:
                add_note = getattr(run_error, "add_note", None)
                if callable(add_note):
                    add_note(
                        "Worker service cleanup also failed "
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

if __name__ == "__main__":
    main()

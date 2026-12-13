"""Run the opt-in sandbox executor as a separately supervised process.

The API process queues approved work; this process owns execution polling.
Run it under systemd or an equivalent process supervisor.
"""
from __future__ import annotations

import logging
import os
import secrets
import signal
import threading
from pathlib import Path
from typing import Any

from automation.execution_task import EXECUTION_TASK_TYPE
from automation.sandbox_execution_runtime import (
    SandboxExecutionRuntime,
    build_sandbox_execution_runtime,
)
from core.auth import BuiltInAuthService
from core.config import load_config

_LOG = logging.getLogger("yuki.sandbox_worker")
LEASE_SECONDS = 180


def _poll_interval(config: dict[str, Any]) -> float:
    value = config.get("sandbox_execution_poll_interval_seconds", 1.0)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("sandbox_execution_poll_interval_seconds must be numeric")
    if not 0.1 <= value <= 30:
        raise ValueError("sandbox_execution_poll_interval_seconds must be between 0.1 and 30")
    return float(value)


def run_worker(
    runtime: SandboxExecutionRuntime,
    *,
    stop_event: threading.Event,
    poll_interval: float = 1.0,
) -> None:
    """Poll serially and stop only at a task boundary."""
    if not isinstance(runtime, SandboxExecutionRuntime):
        raise TypeError("runtime must be a SandboxExecutionRuntime")
    if not isinstance(stop_event, threading.Event):
        raise TypeError("stop_event must be a threading.Event")
    if isinstance(poll_interval, bool) or not isinstance(poll_interval, (int, float)):
        raise ValueError("poll_interval must be numeric")
    if not 0.1 <= poll_interval <= 30:
        raise ValueError("poll_interval must be between 0.1 and 30 seconds")

    lock_name = "sandbox-execution"
    worker_id = runtime.worker.worker_id
    if not runtime.engine.acquire_worker_lock(
        lock_name, worker_id, lease_seconds=LEASE_SECONDS,
    ):
        raise RuntimeError("another sandbox worker currently owns the execution lease")
    try:
        expired = runtime.engine.list_expired_tasks(
            task_types=(EXECUTION_TASK_TYPE,),
        )
        for record in expired:
            payload = record.get("payload")
            task_payload = payload.get("task") if isinstance(payload, dict) else None
            task_id = task_payload.get("task_id") if isinstance(task_payload, dict) else None
            # Fail startup if the expired task cannot be mapped to a safe cleanup
            # label; do not free its lease and allow further execution.
            runtime.sandbox.cleanup_task_containers(task_id)
            if not runtime.engine.renew_worker_lock(
                lock_name, worker_id, lease_seconds=LEASE_SECONDS,
            ):
                raise RuntimeError("sandbox worker lost its singleton execution lease during cleanup")
        recovered = runtime.engine.recover_expired_leases(
            unknown_outcome_task_types=(EXECUTION_TASK_TYPE,),
        )
        if recovered:
            _LOG.warning("Marked %d expired sandbox task lease(s) for reconciliation", recovered)
        _LOG.info("Sandbox worker started")
        while not stop_event.is_set():
            if not runtime.engine.renew_worker_lock(
                lock_name, worker_id, lease_seconds=LEASE_SECONDS,
            ):
                raise RuntimeError("sandbox worker lost its singleton execution lease")
            try:
                task = runtime.worker.run_once(lease_seconds=LEASE_SECONDS)
            except Exception:
                _LOG.error("Sandbox task processing failed; inspect durable task state")
                task = None
            if task is None:
                stop_event.wait(float(poll_interval))
            else:
                _LOG.info("Sandbox task reached state: %s", task.get("state", "unknown"))
        _LOG.info("Sandbox worker stopped at a task boundary")
    finally:
        try:
            runtime.engine.release_worker_lock(lock_name, worker_id)
        except Exception:
            _LOG.error("Could not release sandbox worker lease; it will expire automatically")


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("YUKI_SANDBOX_WORKER_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    config = load_config()
    interval = _poll_interval(config)
    workspace_value = config.get("workspace")
    if not isinstance(workspace_value, str) or not workspace_value.strip():
        raise SystemExit("A configured workspace is required for the sandbox worker.")

    auth_path = Path(workspace_value).expanduser() / "auth.sqlite3"
    auth = BuiltInAuthService(str(auth_path))
    worker_config = dict(config)
    base_worker_id = config.get("sandbox_execution_worker_id", "yuki-sandbox-worker")
    if not isinstance(base_worker_id, str) or not base_worker_id.strip():
        raise SystemExit("sandbox_execution_worker_id must be non-empty text.")
    worker_config["sandbox_execution_worker_id"] = (
        f"{base_worker_id[:220]}-{os.getpid()}-{secrets.token_hex(8)}"
    )
    runtime = build_sandbox_execution_runtime(worker_config, auth_service=auth)
    if runtime is None:
        raise SystemExit(
            "Sandbox execution is disabled. Set sandbox_execution_enabled: true "
            "and configure digest-pinned allowed images before starting this worker."
        )

    stop_event = threading.Event()

    def request_stop(_signum, _frame):
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    try:
        run_worker(runtime, stop_event=stop_event, poll_interval=interval)
    finally:
        runtime.close()


if __name__ == "__main__":
    main()

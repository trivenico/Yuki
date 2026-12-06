"""Bounded process isolation for trusted, importable recovery handlers.

The handler path and JSON payload are operator-owned configuration. This module
is not a sandbox: handlers must still run with an appropriately restricted OS
identity/container. On POSIX, each child gets a dedicated session/process group
which the parent terminates on every exit path. This does not prevent deliberate
session escape or survive an abrupt parent/host crash.
"""
from __future__ import annotations

import importlib
import json
import multiprocessing
import os
import signal
import sys
import time
from dataclasses import dataclass
from typing import Callable


class BoundedProcessError(RuntimeError):
    """A child could not return a valid bounded result."""


class BoundedProcessTimedOut(BoundedProcessError):
    """The child exceeded its configured execution deadline."""


class BoundedProcessCancelled(BoundedProcessError):
    """The parent requested cooperative cancellation and terminated the child."""


@dataclass(frozen=True, slots=True)
class BoundedProcessResult:
    value: object
    exit_code: int
    duration_seconds: float


def _resolve_handler(handler_path: str):
    module_name, separator, qualified_name = handler_path.partition(":")
    if not separator or not module_name or not qualified_name:
        raise ValueError("handler_path must be module:callable")
    if any(not part.isidentifier() for part in module_name.split(".")):
        raise ValueError("handler module path is invalid")
    target = importlib.import_module(module_name)
    for part in qualified_name.split("."):
        if not part.isidentifier() or part.startswith("_"):
            raise ValueError("handler callable path is invalid")
        target = getattr(target, part)
    if not callable(target):
        raise TypeError("configured handler is not callable")
    return target


def _child_entry(connection, ready_event, start_event, startup_timeout: float, handler_path: str, payload_json: str, max_result_bytes: int):
    try:
        if os.name != "posix":
            raise RuntimeError("process-group containment is unavailable on this platform")
        os.setsid()
        ready_event.set()
        if not start_event.wait(startup_timeout):
            raise RuntimeError("trusted parent did not release handler start gate")
        handler = _resolve_handler(handler_path)
        payload = json.loads(payload_json)
        result = handler(payload)
        result_json = json.dumps(
            {"ok": True, "value": result},
            ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
        )
        encoded = result_json.encode("utf-8")
        if len(encoded) > max_result_bytes:
            raise ValueError("handler result exceeds configured size limit")
        connection.send_bytes(encoded)
    except BaseException:
        # Do not serialize exception text, traceback, secrets, or arbitrary
        # exception objects across the process boundary.
        try:
            connection.send_bytes(b'{"ok":false,"error":"handler_failed"}')
        except (BrokenPipeError, OSError):
            pass
    finally:
        connection.close()


class BoundedProcessRunner:
    """Run one trusted import-path handler in a spawn-isolated child process."""

    def __init__(self, *, timeout_seconds: float, allowed_handlers,
                 termination_grace_seconds: float = 2.0,
                 max_payload_bytes: int = 256 * 1024, max_result_bytes: int = 256 * 1024,
                 poll_interval_seconds: float = 0.02) -> None:
        for name, value in (
            ("timeout_seconds", timeout_seconds),
            ("termination_grace_seconds", termination_grace_seconds),
            ("poll_interval_seconds", poll_interval_seconds),
        ):
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
                raise ValueError(f"{name} must be positive")
        for name, value in (
            ("max_payload_bytes", max_payload_bytes),
            ("max_result_bytes", max_result_bytes),
        ):
            if type(value) is not int or not 1 <= value <= 4 * 1024 * 1024:
                raise ValueError(f"{name} must be an integer from 1 to 4194304")
        if isinstance(allowed_handlers, (str, bytes)):
            raise TypeError("allowed_handlers must be a non-empty collection")
        try:
            handlers = frozenset(allowed_handlers)
        except TypeError as exc:
            raise TypeError("allowed_handlers must be a non-empty collection") from exc
        if not handlers or any(
            not isinstance(item, str) or not item or len(item) > 512
            for item in handlers
        ):
            raise ValueError("allowed_handlers must contain bounded handler identifiers")
        for handler in handlers:
            _resolve_handler(handler)
        if os.name != "posix":
            raise NotImplementedError("bounded process-group execution currently requires POSIX")
        self.allowed_handlers = handlers
        self.timeout_seconds = float(timeout_seconds)
        self.termination_grace_seconds = float(termination_grace_seconds)
        self.max_payload_bytes = max_payload_bytes
        self.max_result_bytes = max_result_bytes
        self.poll_interval_seconds = min(float(poll_interval_seconds), 0.25)

    def run(self, *, handler_path: str, payload: dict,
            should_cancel: Callable[[], bool] | None = None,
            host_id: str | None = None, on_process_started=None) -> BoundedProcessResult:
        if not isinstance(handler_path, str) or handler_path not in self.allowed_handlers:
            raise ValueError("handler_path is not in the trusted handler allowlist")
        if should_cancel is not None and not callable(should_cancel):
            raise TypeError("should_cancel must be callable")
        if (host_id is None) != (on_process_started is None):
            raise ValueError("host_id and on_process_started must be supplied together")
        if host_id is not None and (not isinstance(host_id, str) or not host_id or host_id != host_id.strip()):
            raise ValueError("host_id must be canonical operator-owned text")
        if host_id is not None and not sys.platform.startswith("linux"):
            raise NotImplementedError(
                "durable process identity registration currently requires Linux procfs"
            )
        if on_process_started is not None and not callable(on_process_started):
            raise TypeError("on_process_started must be callable")
        if type(payload) is not dict:
            raise TypeError("payload must be a JSON object")
        payload_json = json.dumps(
            payload, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        )
        if len(payload_json.encode("utf-8")) > self.max_payload_bytes:
            raise ValueError("handler payload exceeds configured size limit")

        context = multiprocessing.get_context("spawn")
        receive, send = context.Pipe(duplex=False)
        ready_event = context.Event()
        start_event = context.Event()
        process = context.Process(
            target=_child_entry,
            args=(send, ready_event, start_event, self.timeout_seconds, handler_path, payload_json, self.max_result_bytes),
            daemon=True,
        )
        started = time.monotonic()
        process_started = False
        process_group_ready = False
        process_group_cleanup_done = False
        try:
            process.start()
            process_started = True
            send.close()
            deadline = started + self.timeout_seconds
            process_group_ready = ready_event.wait(max(0.0, deadline - time.monotonic()))
            if not process_group_ready:
                raise BoundedProcessError("child process-group isolation could not be established")
            if on_process_started is not None:
                from automation.process_identity import capture_process_identity
                identity = capture_process_identity(host_id=host_id, pid=process.pid)
                on_process_started(identity)
            start_event.set()
            while True:
                if should_cancel is not None:
                    cancel = should_cancel()
                    if type(cancel) is not bool:
                        raise TypeError("should_cancel must return a boolean")
                    if cancel:
                        self._stop(process, process_group_ready=process_group_ready)
                        process_group_cleanup_done = True
                        raise BoundedProcessCancelled("bounded handler was cancelled")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self._stop(process, process_group_ready=process_group_ready)
                    process_group_cleanup_done = True
                    raise BoundedProcessTimedOut("bounded handler exceeded its deadline")
                if receive.poll(min(self.poll_interval_seconds, remaining)):
                    try:
                        raw = receive.recv_bytes(self.max_result_bytes + 1)
                    except (EOFError, OSError) as exc:
                        raise BoundedProcessError(
                            "bounded handler exited without a result"
                        ) from exc
                    if len(raw) > self.max_result_bytes:
                        raise BoundedProcessError("bounded handler result exceeded its size limit")
                    try:
                        envelope = json.loads(raw.decode("utf-8"))
                    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                        raise BoundedProcessError("bounded handler returned invalid data") from exc
                    process.join(self.termination_grace_seconds)
                    if process.is_alive():
                        self._stop(process, process_group_ready=process_group_ready)
                        process_group_cleanup_done = True
                        raise BoundedProcessError(
                            "bounded handler did not exit after returning a result"
                        )
                    if process.exitcode != 0:
                        raise BoundedProcessError(
                            "bounded handler exited abnormally after returning a result"
                        )
                    if (not isinstance(envelope, dict) or envelope.get("ok") is not True
                            or set(envelope) != {"ok", "value"}):
                        raise BoundedProcessError("bounded handler failed")
                    return BoundedProcessResult(
                        value=envelope.get("value"),
                        exit_code=process.exitcode,
                        duration_seconds=max(0.0, time.monotonic() - started),
                    )
                if not process.is_alive():
                    process.join()
                    raise BoundedProcessError("bounded handler exited without a result")
        finally:
            receive.close()
            if not process_started:
                send.close()
            else:
                if process_group_ready and not process_group_cleanup_done:
                    self._stop(process, process_group_ready=True)
                    process_group_cleanup_done = True
                elif process.is_alive():
                    process.terminate()
                    process.join(self.termination_grace_seconds)
                process.join(self.termination_grace_seconds)
                if process.is_alive():
                    process.kill()
                    process.join()

    def _stop(self, process, *, process_group_ready: bool) -> None:
        """Terminate the dedicated process group, then reap the direct child."""
        if process_group_ready:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            grace_deadline = time.monotonic() + self.termination_grace_seconds
            group_exists = True
            while time.monotonic() < grace_deadline:
                try:
                    os.killpg(process.pid, 0)
                except ProcessLookupError:
                    group_exists = False
                    break
                time.sleep(min(self.poll_interval_seconds, 0.02))
            if group_exists:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        elif process.is_alive():
            process.terminate()
        process.join(self.termination_grace_seconds)
        if process.is_alive():
            process.kill()
            process.join()

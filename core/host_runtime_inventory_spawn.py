"""Bounded spawned-process execution for trusted inventory collectors."""
from __future__ import annotations

import json
import os
import signal
import time
from collections.abc import Callable, Mapping
from typing import Any

from core.host_runtime_inventory import RuntimeInventoryError


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ValueError("duplicate JSON object key")
        value[key] = item
    return value


class SpawnedRuntimeInventoryCollector:
    """Run a trusted, spawn-picklable collector in a fresh child process.

    The child receives the collector and five identity strings, never the
    host-agent HMAC key. Results cross the boundary as bounded JSON bytes.
    """
    def __init__(self, collector: Callable[..., Mapping[str, Any]], *, timeout_seconds: float = 5.0,
                 max_result_bytes: int = 24_576) -> None:
        if not callable(collector):
            raise TypeError("a trusted collector callable is required.")
        if (type(timeout_seconds) not in (int, float) or isinstance(timeout_seconds, bool)
                or not 0.1 <= timeout_seconds <= 30):
            raise ValueError("timeout_seconds must be between 0.1 and 30.")
        if type(max_result_bytes) is not int or not 256 <= max_result_bytes <= 24_576:
            raise ValueError("max_result_bytes must be between 256 and 24576.")
        # Reject closures, lambdas and live service objects that cannot cross
        # the spawn boundary before any request is accepted.
        import pickle
        try:
            pickle.dumps(collector, protocol=pickle.HIGHEST_PROTOCOL)
        except Exception as exc:
            raise TypeError("collector must be spawn-picklable trusted configuration.") from exc
        self._collector = collector
        self.timeout_seconds = float(timeout_seconds)
        self.max_result_bytes = max_result_bytes

    def __call__(self, task_id: str, worker_id: str, container_id: str,
                 image_ref: str, spec_id: str) -> Mapping[str, Any]:
        import multiprocessing
        args = (task_id, worker_id, container_id, image_ref, spec_id)
        if any(type(value) is not str or not value or len(value) > 512 for value in args):
            raise RuntimeInventoryError("collector process identity is invalid.")
        context = multiprocessing.get_context("spawn")
        receiver, sender = context.Pipe(duplex=False)
        child_finished = context.Event()
        session_ready = context.Event()
        process = context.Process(
            target=_run_inventory_collector_child,
            args=(sender, self._collector, args, self.max_result_bytes, child_finished, session_ready),
            name="yuki-host-inventory-worker", daemon=True,
        )
        started = False
        deadline = time.monotonic() + self.timeout_seconds
        try:
            process.start()
            started = True
            sender.close()
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not session_ready.wait(remaining):
                raise RuntimeInventoryError("isolated host inventory worker could not establish its process session before the deadline.")
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not receiver.poll(remaining):
                raise RuntimeInventoryError("isolated host inventory collector exceeded its deadline.")
            try:
                payload = receiver.recv_bytes(self.max_result_bytes)
            except (EOFError, OSError) as exc:
                raise RuntimeInventoryError("isolated host inventory worker exited without a result.") from exc
            try:
                result = json.loads(payload.decode("ascii"), object_pairs_hook=_reject_duplicate_json_keys)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                raise RuntimeInventoryError("isolated host inventory worker returned invalid JSON.") from exc
            if (not isinstance(result, dict)
                    or set(result) != {"runtime_versions", "installed_dependencies"}
                    or any(not isinstance(result[name], dict) for name in result)):
                raise RuntimeInventoryError("isolated host inventory worker returned an invalid schema.")
            for section in result.values():
                if any(type(k) is not str or type(v) is not str or not k or not v
                       or len(k) > 256 or len(v) > 512 for k, v in section.items()):
                    raise RuntimeInventoryError("isolated host inventory worker returned invalid entries.")
            return result
        except RuntimeInventoryError:
            raise
        except Exception as exc:
            raise RuntimeInventoryError("isolated host inventory worker could not be started or read.") from exc
        finally:
            receiver.close()
            sender.close()
            if started:
                # A normally finishing child signals child_finished and waits
                # for parent cleanup. Synchronize with that point before using
                # its PID as a process-group ID; otherwise a reaped PID could
                # eventually be reused by an unrelated process.
                child_finished.wait(timeout=0.25)
                if os.name == "posix" and session_ready.is_set():
                    # The leader may already have exited while a helper remains
                    # in its process group. Signal before join/reap so its PID
                    # cannot have been recycled into an unrelated process.
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except (ProcessLookupError, PermissionError):
                        if process.is_alive():
                            process.kill()
                elif process.is_alive():
                    process.kill()
                process.join(timeout=1.0)
            if started and process.is_alive():
                raise RuntimeInventoryError("isolated host inventory worker could not be reaped.")


def _run_inventory_collector_child(connection, collector, args, max_result_bytes: int, child_finished, session_ready) -> None:
    """Spawn target returning only bounded canonical JSON, never exception data."""
    try:
        if os.name == "posix":
            os.setsid()
        session_ready.set()
        result = collector(*args)
        if (not isinstance(result, Mapping)
                or set(result) != {"runtime_versions", "installed_dependencies"}
                or any(not isinstance(result[name], Mapping) for name in result)):
            raise ValueError("collector schema invalid")
        payload = json.dumps(result, sort_keys=True, separators=(",", ":"),
                             ensure_ascii=True, allow_nan=False).encode("ascii")
        if not payload or len(payload) > max_result_bytes:
            raise ValueError("collector result too large")
        connection.send_bytes(payload)
    except BaseException:
        pass
    finally:
        connection.close()
        # Keep the process-group leader alive until the parent has had an
        # opportunity to terminate any helpers started by the collector.
        child_finished.set()
        child_finished.wait(timeout=2.0)

"""POSIX multiprocessing adapter for explicitly managed specialist workers.

This adapter deliberately uses the fork context because the composed worker
contains trusted host callables and runtime objects that are not generally
pickleable under spawn. It may only start children from a single-threaded
main-thread bootstrap phase. Hosts that cannot meet this constraint must
provide a separately designed child bootstrap using spawn and reconstruct
dependencies inside the child; they must not silently fall back to threads.
"""
from __future__ import annotations

import multiprocessing
import os
import threading


class PosixMultiprocessingWorkerAdapter:
    """Create real child processes and process-shared synchronization events."""

    def __init__(self, *, process_name_prefix: str = "yuki-worker") -> None:
        if os.name != "posix" or "fork" not in multiprocessing.get_all_start_methods():
            raise RuntimeError("posix_fork_processes_required")
        if (not isinstance(process_name_prefix, str) or not process_name_prefix
                or len(process_name_prefix) > 40
                or any(not (char.isalnum() or char in "-_") for char in process_name_prefix)):
            raise ValueError("process_name_prefix_invalid")
        self._context = multiprocessing.get_context("fork")
        self.process_name_prefix = process_name_prefix

    def create_stop_event(self):
        return self._context.Event()

    def create_ready_event(self):
        return self._context.Event()

    def start(self, target, *, stop_event, ready_event, worker_id: str):
        if not callable(target):
            raise TypeError("process_target_invalid")
        if not isinstance(worker_id, str) or not worker_id or len(worker_id) > 200:
            raise ValueError("worker_id_invalid")
        # Forking a multithreaded application can inherit locked runtime state.
        # Fail closed rather than risk deadlock or corrupt provider/DB clients.
        if threading.current_thread() is not threading.main_thread() or threading.active_count() != 1:
            raise RuntimeError("worker_process_start_requires_single_threaded_bootstrap")
        process = self._context.Process(
            target=target,
            name=f"{self.process_name_prefix}-{worker_id[:80]}",
            daemon=False,
        )
        process.start()
        return process

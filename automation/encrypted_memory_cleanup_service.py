"""Supervised process entry point for encrypted-memory DEK cleanup.

The operator factory must construct a tenant-bound queue, authenticated key
vault adapter, and least-privilege cleanup worker. No task/model payload selects
the factory, actor identity, tenant, or vault credentials.
"""
from __future__ import annotations

import importlib
import os
import re
import signal
import threading
from typing import Callable

from automation.encrypted_memory_key_cleanup import EncryptedMemoryKeyCleanupWorker

_FACTORY = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")


def load_worker_factory(spec: str) -> Callable[[], EncryptedMemoryKeyCleanupWorker]:
    if not isinstance(spec, str) or len(spec) > 240 or not _FACTORY.fullmatch(spec):
        raise ValueError("cleanup worker factory must use module:callable syntax")
    module_name, attribute = spec.split(":", 1)
    module = importlib.import_module(module_name)
    factory = getattr(module, attribute, None)
    if not callable(factory):
        raise TypeError("configured cleanup worker factory is not callable")
    return factory


def build_configured_worker(
    factory: Callable[[], EncryptedMemoryKeyCleanupWorker],
) -> EncryptedMemoryKeyCleanupWorker:
    if not callable(factory):
        raise TypeError("cleanup worker factory must be callable")
    worker = factory()
    if type(worker) is not EncryptedMemoryKeyCleanupWorker:
        raise TypeError("factory must return EncryptedMemoryKeyCleanupWorker")
    return worker


def run_worker(
    worker: EncryptedMemoryKeyCleanupWorker,
    *,
    poll_interval_seconds: float = 2.0,
    stop_event: threading.Event | None = None,
) -> None:
    """Run bounded one-item cycles until the host requests shutdown."""
    if type(worker) is not EncryptedMemoryKeyCleanupWorker:
        raise TypeError("exact encrypted-memory cleanup worker is required")
    if isinstance(poll_interval_seconds, bool) or not isinstance(poll_interval_seconds, (int, float)):
        raise ValueError("poll interval must be numeric")
    if not 0.1 <= poll_interval_seconds <= 60:
        raise ValueError("poll interval must be between 0.1 and 60 seconds")
    stop = stop_event or threading.Event()
    while not stop.is_set():
        processed = worker.run_once()
        if not processed:
            stop.wait(poll_interval_seconds)


def main() -> int:
    spec = os.environ.get("YUKI_ENCRYPTED_MEMORY_CLEANUP_WORKER_FACTORY", "").strip()
    if not spec:
        raise SystemExit(
            "Set YUKI_ENCRYPTED_MEMORY_CLEANUP_WORKER_FACTORY=trusted_module:create_worker"
        )
    stop = threading.Event()
    previous_handlers = {}

    def request_shutdown(_signum, _frame):
        stop.set()

    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            previous_handlers[signum] = signal.signal(signum, request_shutdown)
        worker = build_configured_worker(load_worker_factory(spec))
        run_worker(worker, stop_event=stop)
    finally:
        stop.set()
        for signum, handler in previous_handlers.items():
            signal.signal(signum, handler)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

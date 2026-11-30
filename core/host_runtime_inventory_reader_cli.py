"""Operator entry point for the isolated host inventory reader service.

This process intentionally has no host-agent IPC signing-key configuration.
"""
from __future__ import annotations

import importlib
import os
import signal
import sys
from collections.abc import Callable

from core.host_runtime_inventory_reader_service import InventoryReaderUnixService
from core.host_runtime_inventory_spawn import SpawnedRuntimeInventoryCollector


def _required_int(name: str) -> int:
    value = os.environ.get(name, "")
    if not value.isascii() or not value.isdigit():
        raise RuntimeError(f"{name} must be a non-negative integer.")
    return int(value)


def _load_collector_factory(reference: str) -> Callable[[], object]:
    module_name, separator, attribute = reference.partition(":")
    if not separator or not module_name or not attribute:
        raise RuntimeError("reader collector factory must use module:callable syntax.")
    module = importlib.import_module(module_name)
    factory = getattr(module, attribute, None)
    if not callable(factory):
        raise RuntimeError("configured reader collector factory is not callable.")
    return factory


def main() -> int:
    if sys.platform != "linux":
        raise RuntimeError("the inventory reader requires Linux SO_PEERCRED.")
    socket_path = os.environ["YUKI_INVENTORY_READER_SOCKET"]
    factory_ref = os.environ["YUKI_INVENTORY_READER_COLLECTOR_FACTORY"]
    service_uid = _required_int("YUKI_INVENTORY_READER_SERVICE_UID")
    socket_gid = _required_int("YUKI_INVENTORY_READER_SOCKET_GID")
    agent_uid = _required_int("YUKI_INVENTORY_READER_AGENT_UID")
    collector = _load_collector_factory(factory_ref)()
    if not callable(collector):
        raise RuntimeError("reader collector factory must return a trusted callable.")
    isolated_collector = SpawnedRuntimeInventoryCollector(
        collector, timeout_seconds=4.0, max_result_bytes=24_576,
    )
    service = InventoryReaderUnixService(
        collector=isolated_collector, socket_path=socket_path,
        service_uid=service_uid, socket_gid=socket_gid,
        expected_agent_uid=agent_uid, socket_mode=0o660,
        timeout_seconds=5.0,
    )
    service.start()

    def stop(_signum, _frame):
        service.close()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        service.serve_forever()
    finally:
        service.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Operator-configured entry point for the host runtime inventory service.

Run with `python -m core.host_runtime_inventory_service_cli` from an installed
Yuki environment. Inventory collection is delegated to the separately
configured reader service; the agent retains only evidence-signing authority.
"""
from __future__ import annotations

import os
import signal
import sys
from core.host_runtime_inventory_ipc import HostRuntimeInventoryAgent
from core.private_key_file import load_private_hmac_key
from core.host_runtime_inventory_worker_client import UnixSocketInventoryWorkerClient
from core.application_release_provenance import (
    ReadOnlyApplicationReleaseProvenanceStore,
    build_host_agent_release_verified_collector,
)
from core.host_runtime_inventory_service import HostRuntimeInventoryUnixService


def _required_int(name: str) -> int:
    value = os.environ.get(name, "")
    if not value.isascii() or not value.isdigit():
        raise RuntimeError(f"{name} must be a non-negative integer.")
    return int(value)


def main() -> int:
    if sys.platform != "linux":
        raise RuntimeError("the host runtime inventory service requires Linux SO_PEERCRED.")
    socket_path = os.environ["YUKI_HOST_INVENTORY_SOCKET"]
    key_path = os.environ["YUKI_HOST_INVENTORY_KEY_FILE"]
    source_id = os.environ["YUKI_HOST_INVENTORY_SOURCE_ID"]
    service_uid = _required_int("YUKI_HOST_INVENTORY_SERVICE_UID")
    socket_gid = _required_int("YUKI_HOST_INVENTORY_SOCKET_GID")
    client_uid = _required_int("YUKI_HOST_INVENTORY_CLIENT_UID")
    worker_uid = _required_int("YUKI_HOST_INVENTORY_WORKER_UID")
    worker_socket = os.environ["YUKI_HOST_INVENTORY_WORKER_SOCKET"]
    key = load_private_hmac_key(key_path, expected_uid=service_uid)
    collector = UnixSocketInventoryWorkerClient(
        socket_path=worker_socket, expected_worker_uid=worker_uid,
        timeout_seconds=5.0,
    )
    release_settings = (
        "YUKI_HOST_INVENTORY_RELEASE_DIRECTORY",
        "YUKI_HOST_INVENTORY_RELEASE_KEY_FILE",
        "YUKI_APPLICATION_VERSION",
        "YUKI_BUILD_ID",
    )
    configured = [name in os.environ for name in release_settings]
    if any(configured) and not all(configured):
        raise RuntimeError("application release provenance configuration must be complete.")
    if all(configured):
        release_store = ReadOnlyApplicationReleaseProvenanceStore(
            directory=os.environ[release_settings[0]], expected_uid=service_uid,
        )
        release_key = load_private_hmac_key(
            os.environ[release_settings[1]], expected_uid=service_uid,
        )
        collector = build_host_agent_release_verified_collector(
            inventory_collector=collector,
            release_record_lookup=release_store,
            hmac_key=release_key,
            application_version=os.environ[release_settings[2]],
            build_id=os.environ[release_settings[3]],
        )
    agent = HostRuntimeInventoryAgent(
        source_id=source_id,
        hmac_key=key,
        inventory_collector=collector,
        expected_client_uid=client_uid,
    )
    service = HostRuntimeInventoryUnixService(
        agent=agent,
        socket_path=socket_path,
        service_uid=service_uid,
        socket_gid=socket_gid,
        socket_mode=0o660,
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

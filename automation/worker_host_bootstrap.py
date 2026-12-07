"""Production host bootstrap for POSIX specialist worker fleets.

Call start_posix_worker_fleet() before creating API-server, telemetry, or
provider threads. This module intentionally provides no threaded fallback.
"""
from __future__ import annotations

import threading

from automation.posix_multiprocessing_worker_adapter import PosixMultiprocessingWorkerAdapter
from automation.specialist_worker_deployment import SpecialistWorkerFleet


def start_posix_worker_fleet(fleet: SpecialistWorkerFleet) -> tuple[dict, ...]:
    """Validate the whole fleet and start it only in a single-threaded main process."""
    if not isinstance(fleet, SpecialistWorkerFleet):
        raise TypeError("worker_fleet_invalid")
    if (threading.current_thread() is not threading.main_thread()
            or threading.active_count() != 1):
        raise RuntimeError("worker_fleet_bootstrap_requires_single_threaded_main")
    for deployment in fleet.deployments:
        if not isinstance(
            deployment.process_manager.process_adapter,
            PosixMultiprocessingWorkerAdapter,
        ):
            raise TypeError("posix_worker_adapter_required")
    # This preflight is deliberately fleet-wide: no child is started if any
    # specialist activation or current manager state is invalid.
    fleet.validate()
    return fleet.start_all()


def stop_worker_fleet(fleet: SpecialistWorkerFleet) -> tuple[dict, ...]:
    """Request bounded cooperative shutdown; safe to call from host shutdown hooks."""
    if not isinstance(fleet, SpecialistWorkerFleet):
        raise TypeError("worker_fleet_invalid")
    return fleet.stop_all()

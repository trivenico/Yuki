"""Production host bootstrap for POSIX specialist worker fleets.

Start the fleet before launching API-server, telemetry or provider threads.
There is deliberately no threaded fallback.
"""
from __future__ import annotations

import threading

from automation.posix_multiprocessing_worker_adapter import PosixMultiprocessingWorkerAdapter
from automation.specialist_worker_deployment import SpecialistWorkerFleet


def start_posix_worker_fleet(fleet: SpecialistWorkerFleet) -> tuple[dict, ...]:
    """Preflight and start the fleet only in a single-threaded main process."""
    if not isinstance(fleet, SpecialistWorkerFleet):
        raise TypeError("worker_fleet_invalid")
    if (threading.current_thread() is not threading.main_thread()
            or threading.active_count() != 1):
        raise RuntimeError("worker_fleet_bootstrap_requires_single_threaded_main")
    for deployment in fleet.deployments:
        if not isinstance(
            deployment.process_manager.process_adapter, PosixMultiprocessingWorkerAdapter,
        ):
            raise TypeError("posix_worker_adapter_required")
    fleet.validate()
    return fleet.start_all()


def stop_worker_fleet(fleet: SpecialistWorkerFleet) -> tuple[dict, ...]:
    """Request bounded cooperative shutdown in reverse startup order."""
    if not isinstance(fleet, SpecialistWorkerFleet):
        raise TypeError("worker_fleet_invalid")
    return fleet.stop_all()

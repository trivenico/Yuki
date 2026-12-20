"""Bounded, idempotent reconciliation for durable device revocations.

The host must invoke run_once during startup and from its trusted maintenance
loop. This service deliberately owns no thread, timer, network listener, or
autonomous scheduler; lifecycle and shutdown remain with the application host.
"""
from __future__ import annotations

from dataclasses import dataclass

from core.device_pairing import DevicePairingService
from core.device_resource_reservations import DeviceResourceReservationService


@dataclass(frozen=True)
class DeviceRevocationReconciliationReport:
    attempted: int
    completed: int
    failed: int


class DeviceRevocationReconciler:
    """Drain a bounded page of pending revocations using idempotent compensation."""

    def __init__(
        self,
        pairing: DevicePairingService,
        reservations: DeviceResourceReservationService,
        *,
        batch_size: int = 100,
    ) -> None:
        if not isinstance(pairing, DevicePairingService):
            raise TypeError("pairing_must_be_device_pairing_service")
        if not isinstance(reservations, DeviceResourceReservationService):
            raise TypeError("reservations_must_be_device_resource_reservation_service")
        if type(batch_size) is not int or not 1 <= batch_size <= 500:
            raise ValueError("batch_size_must_be_between_1_and_500")
        self.pairing = pairing
        self.reservations = reservations
        self.batch_size = batch_size

    def run_once(self) -> DeviceRevocationReconciliationReport:
        """Attempt each pending intent once; failed items remain durable for retry."""
        pending = self.pairing.pending_device_revocations(limit=self.batch_size)
        completed = 0
        failed = 0
        for item in pending:
            try:
                changed = self.pairing.complete_device_revocation(
                    item["owner_id"],
                    item["device_id"],
                    self.reservations.revoke_device_reservations,
                )
                if changed:
                    completed += 1
                else:
                    failed += 1
            except Exception:
                # One unavailable/corrupt item must not starve later owners/devices.
                # The pending journal remains the source of truth for a later retry.
                failed += 1
        return DeviceRevocationReconciliationReport(
            attempted=len(pending), completed=completed, failed=failed,
        )

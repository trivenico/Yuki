from __future__ import annotations

import pytest

from core.device_pairing import DevicePairingService
from core.device_resource_reservations import DeviceResourceReservationService


def _paired(tmp_path):
    service = DevicePairingService(tmp_path / "pairing.sqlite3")
    challenge = service.create_pairing_challenge("owner-1")
    credential = service.pair_device(challenge.code, "worker-1")
    return service, credential


def test_revoke_persists_pending_intent_and_fences_device(tmp_path):
    service, credential = _paired(tmp_path)

    assert service.revoke_device("owner-1", credential.device.device_id) is True

    pending = service.pending_device_revocations()
    assert len(pending) == 1
    assert pending[0]["owner_id"] == "owner-1"
    assert pending[0]["device_id"] == credential.device.device_id
    assert pending[0]["requested_at"]
    assert service.authenticate_device(credential.token) is None
    assert service.owns_active_device("owner-1", credential.device.device_id) is False


def test_revocation_completion_retries_idempotent_reservation_release(tmp_path):
    service, credential = _paired(tmp_path)
    device_id = credential.device.device_id
    assert service.revoke_device("owner-1", device_id)
    calls = []

    def fail_release(owner_id, requested_device_id):
        calls.append((owner_id, requested_device_id))
        raise RuntimeError("reservation_ledger_unavailable")

    with pytest.raises(RuntimeError, match="reservation_ledger_unavailable"):
        service.complete_device_revocation("owner-1", device_id, fail_release)
    assert len(service.pending_device_revocations()) == 1

    def release(owner_id, requested_device_id):
        calls.append((owner_id, requested_device_id))

    assert service.complete_device_revocation("owner-1", device_id, release) is True
    assert service.pending_device_revocations() == []
    assert service.complete_device_revocation("owner-1", device_id, release) is True
    assert calls == [
        ("owner-1", device_id),
        ("owner-1", device_id),
    ]


def test_revocation_journal_is_owner_scoped_and_page_bounded(tmp_path):
    service, credential = _paired(tmp_path)
    device_id = credential.device.device_id
    assert service.revoke_device("owner-1", device_id)

    assert service.complete_device_revocation(
        "owner-2", device_id, lambda *_: pytest.fail("wrong owner must not release")
    ) is False
    with pytest.raises(ValueError, match="limit_must_be_between_1_and_500"):
        service.pending_device_revocations(limit=501)
    assert service.pending_device_revocations(limit=1)[0]["owner_id"] == "owner-1"

def test_revocation_reconciler_releases_all_device_reservations_idempotently(tmp_path):
    service, credential = _paired(tmp_path)
    ledger = DeviceResourceReservationService(tmp_path / "reservations.sqlite3")
    device_id = credential.device.device_id
    ledger.publish_capacity(
        "owner-1", device_id, memory_bytes=4096,
        cpu_millicores=2000, gpu_memory_bytes=0,
    )
    reservation = ledger.reserve(
        "owner-1", device_id, "task-1", memory_bytes=512,
        cpu_millicores=250, gpu_memory_bytes=0, idempotency_key="idem-1",
    )
    assert service.revoke_device("owner-1", device_id)

    def release(owner_id, requested_device_id):
        assert requested_device_id == device_id
        return ledger.revoke_device_reservations(owner_id, requested_device_id)

    assert service.complete_device_revocation("owner-1", device_id, release) is True
    assert service.complete_device_revocation("owner-1", device_id, release) is True
    record = ledger.get_reservation_by_id("owner-1", reservation.reservation_id)
    assert record["status"] == "released"

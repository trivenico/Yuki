from __future__ import annotations

import pytest
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from core.device_agent import DeviceAgentService
from core.device_pairing import DevicePairingService
from core.device_resource_reservations import (
    DeviceResourceReservationService,
    StaleCapacitySequence,
)


def _services(tmp_path):
    pairing = DevicePairingService(tmp_path / "pairing.sqlite3")
    challenge = pairing.create_pairing_challenge("owner-1")
    credential = pairing.pair_device(challenge.code, "agent")
    ledger_path = tmp_path / "reservations.sqlite3"
    ledger = DeviceResourceReservationService(ledger_path, pairing_service=pairing)
    agent_path = tmp_path / "agent.sqlite3"
    agent = DeviceAgentService(agent_path, pairing, reservation_service=ledger)
    return pairing, credential, ledger_path, ledger, agent_path, agent


def _capabilities(memory=8192):
    return {
        "os": "linux",
        "architecture": "x86_64",
        "cpu_millicores": 4000,
        "ram_total_bytes": memory * 2,
        "ram_available_bytes": memory,
        "gpus": [{"vendor": "test", "name": "gpu0", "memory_total_bytes": 4096,
                  "memory_available_bytes": 2048}],
    }


def test_authenticated_heartbeat_publishes_capacity_and_presence(tmp_path):
    pairing, credential, _, ledger, _, agent = _services(tmp_path)

    heartbeat = agent.heartbeat(
        credential.token, sequence=1, status="idle",
        capabilities=_capabilities(),
    )

    assert heartbeat.device_id == credential.device.device_id
    assert heartbeat.sequence == 1
    assert heartbeat.online is True
    assert ledger.capacity_sequence("owner-1", heartbeat.device_id) == 1
    assert pairing.owns_active_device("owner-1", heartbeat.device_id)
    assert agent.list_devices("owner-1")[0].status == "idle"


def test_heartbeat_replay_and_out_of_order_sequence_are_rejected(tmp_path):
    _, credential, _, ledger, _, agent = _services(tmp_path)
    agent.heartbeat(credential.token, sequence=4, status="busy", capabilities=_capabilities())

    with pytest.raises(ValueError, match="stale_heartbeat"):
        agent.heartbeat(credential.token, sequence=4, status="idle", capabilities=_capabilities())
    with pytest.raises(ValueError, match="stale_heartbeat"):
        agent.heartbeat(credential.token, sequence=3, status="idle", capabilities=_capabilities())

    assert ledger.capacity_sequence("owner-1", credential.device.device_id) == 4


def test_capacity_outbox_recovers_after_ledger_publish_failure_and_restart(tmp_path, monkeypatch):
    pairing, credential, ledger_path, ledger, agent_path, agent = _services(tmp_path)
    original = ledger._publish_sequenced_capacity_unfenced

    def unavailable(*args, **kwargs):
        raise OSError("simulated_ledger_unavailable")

    monkeypatch.setattr(ledger, "_publish_sequenced_capacity_unfenced", unavailable)
    heartbeat = agent.heartbeat(
        credential.token, sequence=7, status="degraded",
        capabilities=_capabilities(),
    )
    assert heartbeat.sequence == 7
    assert ledger.capacity_sequence("owner-1", credential.device.device_id) is None

    restarted_ledger = DeviceResourceReservationService(
        ledger_path, pairing_service=pairing,
    )
    restarted_agent = DeviceAgentService(
        agent_path, pairing, reservation_service=restarted_ledger,
    )
    assert restarted_agent.retry_pending_capacity(credential.token) is True
    assert restarted_ledger.capacity_sequence("owner-1", credential.device.device_id) == 7
    assert restarted_agent.retry_pending_capacity(credential.token) is False


def test_revoked_device_cannot_heartbeat_or_replay_outbox(tmp_path):
    pairing, credential, _, ledger, _, agent = _services(tmp_path)
    pairing.revoke_device("owner-1", credential.device.device_id)

    with pytest.raises(PermissionError, match="invalid_device_credential"):
        agent.heartbeat(
            credential.token, sequence=1, status="idle",
            capabilities=_capabilities(),
        )
    with pytest.raises(PermissionError, match="invalid_device_credential"):
        agent.retry_pending_capacity(credential.token)
    assert ledger.capacity_sequence("owner-1", credential.device.device_id) is None


def test_heartbeat_capacity_publication_serializes_with_device_revocation(tmp_path, monkeypatch):
    pairing, credential, _, ledger, _, agent = _services(tmp_path)
    entered = Event()
    release = Event()
    revoke_started = Event()
    original_publish = ledger._publish_sequenced_capacity_unfenced
    original_revoke = pairing.revoke_device

    def paused_publish(*args, **kwargs):
        entered.set()
        if not release.wait(timeout=5):
            raise TimeoutError("test_capacity_publish_release_timeout")
        return original_publish(*args, **kwargs)

    def tracked_revoke(*args, **kwargs):
        revoke_started.set()
        return original_revoke(*args, **kwargs)

    monkeypatch.setattr(ledger, "_publish_sequenced_capacity_unfenced", paused_publish)
    monkeypatch.setattr(pairing, "revoke_device", tracked_revoke)

    with ThreadPoolExecutor(max_workers=2) as pool:
        heartbeat = pool.submit(
            agent.heartbeat, credential.token, sequence=1,
            status="idle", capabilities=_capabilities(),
        )
        assert entered.wait(timeout=5)
        revocation = pool.submit(
            pairing.revoke_device, "owner-1", credential.device.device_id,
        )
        assert revoke_started.wait(timeout=5)
        assert not revocation.done(), "revocation must wait behind the heartbeat pairing fence"
        release.set()
        assert heartbeat.result(timeout=5).sequence == 1
        assert revocation.result(timeout=5) is True

    assert agent.list_devices("owner-1")[0].revoked is True
    with pytest.raises(PermissionError, match="invalid_device_credential"):
        agent.heartbeat(
            credential.token, sequence=2, status="idle",
            capabilities=_capabilities(),
        )


def test_authenticated_device_reservation_recovers_lost_response_safely(tmp_path):
    from core.device_resource_reservations import ReservationConflict
    import secrets

    pairing, credential, _, ledger, _, agent = _services(tmp_path)
    # Reservation admission must consume a fresh authenticated capacity
    # observation; do not weaken the production capacity gate for this test.
    agent.heartbeat(
        credential.token, sequence=1, status="idle",
        capabilities=_capabilities(),
    )
    secret = secrets.token_urlsafe(32)
    args = dict(
        memory_bytes=1024, cpu_millicores=500, gpu_memory_bytes=512,
        idempotency_key="request-retry-1", reservation_secret=secret,
    )

    first = agent.reserve_authenticated_device(
        credential.token, "task-retry-1", **args,
    )
    recovered = agent.reserve_authenticated_device(
        credential.token, "task-retry-1", **args,
    )
    assert recovered.reservation_id == first.reservation_id
    assert recovered.fencing_token == first.fencing_token
    assert recovered.token == secret
    assert "token=" not in repr(recovered)

    with pytest.raises(ReservationConflict, match="recovery_secret_required"):
        agent.reserve_authenticated_device(
            credential.token, "task-retry-1",
            memory_bytes=1024, cpu_millicores=500, gpu_memory_bytes=512,
            idempotency_key="request-retry-1",
            reservation_secret=secrets.token_urlsafe(32),
        )

    with pytest.raises(PermissionError, match="invalid_device_credential"):
        agent.reserve_authenticated_device(
            "invalid-device-credential", "task-other", **{
                **args, "idempotency_key": "request-other",
            },
        )

    assert ledger.get_reservation_by_idempotency_key(
        "owner-1", "request-retry-1",
    )["reservation_id"] == first.reservation_id
    pairing.revoke_device("owner-1", credential.device.device_id)
    with pytest.raises(PermissionError, match="invalid_device_credential"):
        agent.reserve_authenticated_device(
            credential.token, "task-after-revoke", **{
                **args, "idempotency_key": "request-after-revoke",
            },
        )


def test_capacity_publication_requires_complete_bounded_metrics(tmp_path):
    _, credential, _, _, _, agent = _services(tmp_path)

    with pytest.raises(ValueError, match="capacity_metrics_required"):
        agent.heartbeat(
            credential.token, sequence=1, status="idle",
            capabilities={"os": "linux"},
        )

    with pytest.raises(ValueError, match="invalid_capabilities"):
        agent.heartbeat(
            credential.token, sequence=2, status="idle",
            capabilities={"ram_available_bytes": 10, "ram_total_bytes": 5},
        )

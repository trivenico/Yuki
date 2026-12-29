from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from core.device_pairing import DevicePairingError, DevicePairingService


def _service_with_online_device(tmp_path, *, status="online", age_seconds=0):
    path = tmp_path / "pairing.sqlite3"
    service = DevicePairingService(path)
    challenge = service.create_pairing_challenge("owner-1")
    credential = service.pair_device(challenge.code, "worker-1")
    seen = (datetime.now(timezone.utc) - timedelta(seconds=age_seconds)).isoformat()
    with service._connect() as db:
        db.execute("""
            CREATE TABLE device_agent_state (
                owner_id TEXT NOT NULL,
                device_id TEXT NOT NULL,
                status TEXT NOT NULL,
                last_seen_at TEXT NOT NULL,
                PRIMARY KEY(owner_id, device_id)
            )
        """)
        db.execute(
            "INSERT INTO device_agent_state(owner_id,device_id,status,last_seen_at) VALUES(?,?,?,?)",
            ("owner-1", credential.device.device_id, status, seen),
        )
    return service, credential


def test_transaction_aware_online_device_uses_callers_connection(tmp_path):
    service, credential = _service_with_online_device(tmp_path)
    with service._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        result = service.with_online_device_in_transaction(
            db, "owner-1", credential.device.device_id,
            lambda device: (device.device_id, db.in_transaction),
        )
        assert result == (credential.device.device_id, True)
        assert db.in_transaction


@pytest.mark.parametrize(
    ("status", "age_seconds"),
    [("degraded", 0), ("online", 120)],
)
def test_transaction_aware_online_device_rejects_degraded_or_stale(
    tmp_path, status, age_seconds,
):
    service, credential = _service_with_online_device(
        tmp_path, status=status, age_seconds=age_seconds,
    )
    with service._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(DevicePairingError, match="paired_device_offline_or_degraded"):
            service.with_online_device_in_transaction(
                db, "owner-1", credential.device.device_id, lambda device: device,
                online_window_seconds=90,
            )


def test_transaction_aware_online_device_rejects_pending_revocation(tmp_path):
    service, credential = _service_with_online_device(tmp_path)
    service.begin_device_revocation("owner-1", credential.device.device_id)
    with service._connect() as db:
        db.execute("BEGIN IMMEDIATE")
        with pytest.raises(PermissionError, match="device_revocation_pending"):
            service.with_online_device_in_transaction(
                db, "owner-1", credential.device.device_id, lambda device: device,
            )


def test_transaction_aware_online_device_requires_same_active_database_transaction(tmp_path):
    service, credential = _service_with_online_device(tmp_path)
    with service._connect() as db:
        with pytest.raises(ValueError, match="active_pairing_database_transaction_required"):
            service.with_online_device_in_transaction(
                db, "owner-1", credential.device.device_id, lambda device: device,
            )
    other = sqlite3.connect(tmp_path / "other.sqlite3")
    try:
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(ValueError, match="pairing_database_transaction_required"):
            service.with_online_device_in_transaction(
                other, "owner-1", credential.device.device_id, lambda device: device,
            )
    finally:
        other.close()

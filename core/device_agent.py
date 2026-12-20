"""Authenticated heartbeat registry with replay fencing and durable capacity outbox.

This service accepts bounded hardware metadata only. It never executes remote
commands or accepts code/model payloads. Pairing is the authority for identity
and revocation; the reservation ledger is the authority for capacity admission.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from core.device_pairing import DevicePairingService
from core.device_resource_reservations import (
    DeviceResourceReservationService,
    StaleCapacitySequence,
)
from core.sqlite_file_security import prepare_private_sqlite_path

_NAME = re.compile(r"^[^\x00-\x1f\x7f]{1,80}$")
_STATUSES = frozenset({"idle", "busy", "degraded"})


def _now():
    return datetime.now(timezone.utc)


def _stamp(value):
    return value.astimezone(timezone.utc).isoformat()


@dataclass(frozen=True)
class DeviceHeartbeat:
    device_id: str
    status: str
    sequence: int
    reported_at: str
    last_seen_at: str
    capabilities: dict[str, Any]
    online: bool
    revoked: bool = False


class DeviceAgentService:
    """Persist authenticated heartbeats and retryable capacity observations."""

    def __init__(
        self,
        database_path: str | Path,
        pairing: DevicePairingService,
        *,
        online_window_seconds: int = 90,
        reservation_service: DeviceResourceReservationService | None = None,
    ) -> None:
        if not isinstance(pairing, DevicePairingService):
            raise TypeError("pairing_must_be_device_pairing_service")
        if type(online_window_seconds) is not int or not 15 <= online_window_seconds <= 3600:
            raise ValueError("invalid_online_window_seconds")
        if reservation_service is not None and not isinstance(
            reservation_service, DeviceResourceReservationService
        ):
            raise TypeError("reservation_service_must_be_device_resource_reservation_service")
        if reservation_service is not None:
            reservation_service.bind_pairing_service(pairing)
        self.database_path = prepare_private_sqlite_path(database_path)
        self.pairing = pairing
        self.reservation_service = reservation_service
        self.online_window_seconds = online_window_seconds
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS device_agent_state(
                    device_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('idle','busy','degraded')),
                    sequence INTEGER NOT NULL CHECK(sequence >= 1),
                    reported_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    capabilities_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_device_agent_owner
                    ON device_agent_state(owner_id,last_seen_at);
                CREATE TABLE IF NOT EXISTS device_capacity_outbox(
                    device_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL,
                    memory_bytes INTEGER NOT NULL,
                    cpu_millicores INTEGER NOT NULL,
                    gpu_memory_bytes INTEGER NOT NULL
                );
            """)

    def _connect(self):
        return _Connection(sqlite3.connect(self.database_path, timeout=5.0))

    @staticmethod
    def _validate_capabilities(value: Any) -> dict[str, Any]:
        allowed = {
            "os", "architecture", "cpu_cores", "cpu_millicores",
            "ram_total_bytes", "ram_available_bytes", "storage_free_bytes", "gpus",
        }
        if not isinstance(value, dict) or set(value) - allowed:
            raise ValueError("invalid_capabilities")
        result: dict[str, Any] = {}
        for key in ("os", "architecture"):
            item = value.get(key)
            if item is not None:
                if not isinstance(item, str) or not _NAME.fullmatch(item):
                    raise ValueError("invalid_capabilities")
                result[key] = item
        for key in ("cpu_cores", "cpu_millicores", "ram_total_bytes",
                    "ram_available_bytes", "storage_free_bytes"):
            item = value.get(key)
            if item is not None:
                if type(item) is not int or not 0 <= item <= 2**60:
                    raise ValueError("invalid_capabilities")
                result[key] = item
        if result.get("cpu_cores", 0) > 4096 or result.get("cpu_millicores", 0) > 4_096_000:
            raise ValueError("invalid_capabilities")
        if ("ram_available_bytes" in result and "ram_total_bytes" in result
                and result["ram_available_bytes"] > result["ram_total_bytes"]):
            raise ValueError("invalid_capabilities")
        gpus = value.get("gpus", [])
        if not isinstance(gpus, list) or len(gpus) > 8:
            raise ValueError("invalid_capabilities")
        safe_gpus = []
        for gpu in gpus:
            if not isinstance(gpu, dict) or set(gpu) - {
                "name", "vendor", "memory_total_bytes", "memory_available_bytes"
            }:
                raise ValueError("invalid_capabilities")
            safe_gpu = {}
            for key in ("name", "vendor"):
                item = gpu.get(key)
                if item is not None:
                    if not isinstance(item, str) or not _NAME.fullmatch(item):
                        raise ValueError("invalid_capabilities")
                    safe_gpu[key] = item
            for key in ("memory_total_bytes", "memory_available_bytes"):
                item = gpu.get(key)
                if item is not None:
                    if type(item) is not int or not 0 <= item <= 2**60:
                        raise ValueError("invalid_capabilities")
                    safe_gpu[key] = item
            if ("memory_available_bytes" in safe_gpu and "memory_total_bytes" in safe_gpu
                    and safe_gpu["memory_available_bytes"] > safe_gpu["memory_total_bytes"]):
                raise ValueError("invalid_capabilities")
            safe_gpus.append(safe_gpu)
        if sum(gpu.get("memory_available_bytes", 0) for gpu in safe_gpus) > 2**60:
            raise ValueError("invalid_capabilities")
        if "gpus" in value:
            result["gpus"] = safe_gpus
        if len(json.dumps(result, separators=(",", ":"))) > 12_000:
            raise ValueError("invalid_capabilities")
        return result

    @staticmethod
    def _capacity(capabilities: dict[str, Any]):
        memory = capabilities.get("ram_available_bytes")
        cpu = capabilities.get("cpu_millicores")
        gpus = capabilities.get("gpus")
        if memory is None or cpu is None or gpus is None:
            return None
        if any("memory_available_bytes" not in gpu for gpu in gpus):
            return None
        return memory, cpu, sum(gpu["memory_available_bytes"] for gpu in gpus)

    def heartbeat(
        self, token: str, *, sequence: int, status: str,
        capabilities: dict[str, Any],
    ) -> DeviceHeartbeat:
        if type(sequence) is not int or not 1 <= sequence <= 2**63 - 1:
            raise ValueError("invalid_sequence")
        if status not in _STATUSES:
            raise ValueError("invalid_status")
        safe = self._validate_capabilities(capabilities)
        capacity = self._capacity(safe)
        if self.reservation_service is not None and capacity is None:
            raise ValueError("capacity_metrics_required")

        def record(device):
            now = _now()
            timestamp = _stamp(now)
            with self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT sequence FROM device_agent_state WHERE device_id=? AND owner_id=?",
                    (device.device_id, device.owner_id),
                ).fetchone()
                if row is not None and sequence <= int(row["sequence"]):
                    raise ValueError("stale_heartbeat")
                db.execute("""
                    INSERT INTO device_agent_state(
                        device_id,owner_id,status,sequence,reported_at,last_seen_at,capabilities_json
                    ) VALUES(?,?,?,?,?,?,?)
                    ON CONFLICT(device_id) DO UPDATE SET
                        owner_id=excluded.owner_id,status=excluded.status,
                        sequence=excluded.sequence,reported_at=excluded.reported_at,
                        last_seen_at=excluded.last_seen_at,
                        capabilities_json=excluded.capabilities_json
                """, (device.device_id, device.owner_id, status, sequence, timestamp,
                      timestamp, json.dumps(safe, separators=(",", ":"), sort_keys=True)))
                if capacity is not None and self.reservation_service is not None:
                    db.execute("""
                        INSERT INTO device_capacity_outbox(
                            device_id,owner_id,sequence,memory_bytes,cpu_millicores,gpu_memory_bytes
                        ) VALUES(?,?,?,?,?,?)
                        ON CONFLICT(device_id) DO UPDATE SET
                            owner_id=excluded.owner_id,sequence=excluded.sequence,
                            memory_bytes=excluded.memory_bytes,
                            cpu_millicores=excluded.cpu_millicores,
                            gpu_memory_bytes=excluded.gpu_memory_bytes
                    """, (device.device_id, device.owner_id, sequence, *capacity))
                elif capacity is None:
                    db.execute(
                        "DELETE FROM device_capacity_outbox WHERE device_id=? AND owner_id=?",
                        (device.device_id, device.owner_id),
                    )
            # The local heartbeat and outbox commit first. A ledger outage leaves
            # a durable row for retry; it never loses the accepted heartbeat.
            if capacity is not None and self.reservation_service is not None:
                try:
                    self._retry_pending_capacity_for_device(device)
                except Exception:
                    pass
            return DeviceHeartbeat(
                device.device_id, status, sequence, timestamp, timestamp, safe, True,
            )

        result = self.pairing.with_authenticated_device(token, record)
        if result is None:
            raise PermissionError("invalid_device_credential")
        return result

    def _retry_pending_capacity_for_device(self, device) -> bool:
        """Publish a durable outbox row while caller holds the pairing write fence."""
        if self.reservation_service is None:
            return False
        with self._connect() as db:
            row = db.execute("""
                SELECT sequence,memory_bytes,cpu_millicores,gpu_memory_bytes
                FROM device_capacity_outbox WHERE device_id=? AND owner_id=?
            """, (device.device_id, device.owner_id)).fetchone()
        if row is None:
            return False
        sequence = int(row["sequence"])
        try:
            # The caller already holds the pairing transaction; acquiring it
            # again would self-deadlock. Acquire only the ledger lock second.
            self.reservation_service._publish_sequenced_capacity_unfenced(
                device.owner_id, device.device_id, sequence=sequence,
                memory_bytes=int(row["memory_bytes"]),
                cpu_millicores=int(row["cpu_millicores"]),
                gpu_memory_bytes=int(row["gpu_memory_bytes"]),
            )
        except StaleCapacitySequence:
            watermark = self.reservation_service.capacity_sequence(
                device.owner_id, device.device_id
            )
            if watermark is None or watermark < sequence:
                raise
        with self._connect() as db:
            db.execute("""
                DELETE FROM device_capacity_outbox
                WHERE device_id=? AND owner_id=? AND sequence=?
            """, (device.device_id, device.owner_id, sequence))
        return True

    def reserve_authenticated_device(
        self, token: str, task_id: str, *, memory_bytes: int,
        cpu_millicores: int, idempotency_key: str,
        reservation_secret: str, gpu_memory_bytes: int = 0,
    ):
        """Reserve this authenticated device's capacity with safe retry recovery.

        The device bearer credential establishes owner/device identity. A
        caller-generated high-entropy secret is mandatory so a lost response
        can be recovered without treating the idempotency key as a credential.
        Pairing's revocation fence is held while the reservation ledger commits;
        the global lock order remains pairing database -> reservation ledger.
        """
        if self.reservation_service is None:
            raise RuntimeError("reservation_service_unavailable")
        if not isinstance(reservation_secret, str):
            raise ValueError("reservation_secret_required")

        def reserve(device):
            return self.reservation_service._reserve_unfenced(
                device.owner_id, device.device_id, task_id,
                memory_bytes=memory_bytes,
                cpu_millicores=cpu_millicores,
                gpu_memory_bytes=gpu_memory_bytes,
                idempotency_key=idempotency_key,
                reservation_secret=reservation_secret,
            )

        result = self.pairing.with_authenticated_device(token, reserve)
        if result is None:
            raise PermissionError("invalid_device_credential")
        return result

    def retry_pending_capacity(self, token: str) -> bool:
        if self.reservation_service is None:
            return False

        def retry(device):
            with self._connect() as db:
                row = db.execute("""
                    SELECT sequence,memory_bytes,cpu_millicores,gpu_memory_bytes
                    FROM device_capacity_outbox WHERE device_id=? AND owner_id=?
                """, (device.device_id, device.owner_id)).fetchone()
            if row is None:
                return False
            sequence = int(row["sequence"])
            try:
                self.reservation_service._publish_sequenced_capacity_unfenced(
                    device.owner_id, device.device_id, sequence=sequence,
                    memory_bytes=int(row["memory_bytes"]),
                    cpu_millicores=int(row["cpu_millicores"]),
                    gpu_memory_bytes=int(row["gpu_memory_bytes"]),
                )
            except StaleCapacitySequence:
                watermark = self.reservation_service.capacity_sequence(
                    device.owner_id, device.device_id
                )
                if watermark is None or watermark < sequence:
                    raise
            with self._connect() as db:
                db.execute("""
                    DELETE FROM device_capacity_outbox
                    WHERE device_id=? AND owner_id=? AND sequence=?
                """, (device.device_id, device.owner_id, sequence))
            return True

        result = self.pairing.with_authenticated_device(token, retry)
        if result is None:
            raise PermissionError("invalid_device_credential")
        return bool(result)

    def reconcile_pending_capacity(self, *, limit: int = 100) -> dict[str, int]:
        """Retry a bounded page of durable capacity observations for active devices.

        Each publication runs under the pairing/revocation write fence and then
        acquires the reservation ledger, preserving the global lock order.
        Revoked devices are skipped; transient failures remain in the outbox.
        """
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("invalid_capacity_reconciliation_limit")
        if self.reservation_service is None:
            return {"scanned": 0, "published": 0, "skipped": 0, "failed": 0}
        with self._connect() as db:
            rows = db.execute("""
                SELECT device_id,owner_id FROM device_capacity_outbox
                ORDER BY owner_id,device_id LIMIT ?
            """, (limit,)).fetchall()
        report = {"scanned": len(rows), "published": 0, "skipped": 0, "failed": 0}
        for row in rows:
            owner_id, device_id = str(row["owner_id"]), str(row["device_id"])
            device = SimpleNamespace(owner_id=owner_id, device_id=device_id)
            try:
                published = self.pairing.with_active_device(
                    owner_id, device_id,
                    lambda device=device: self._retry_pending_capacity_for_device(device),
                )
            except PermissionError:
                # Revocation already won the pairing fence. Never resurrect its
                # capacity; remove only this immutable device's stale outbox row.
                with self._connect() as db:
                    db.execute(
                        "DELETE FROM device_capacity_outbox WHERE owner_id=? AND device_id=?",
                        (owner_id, device_id),
                    )
                report["skipped"] += 1
            except Exception:
                # Preserve the durable outbox row for a later bounded retry.
                report["failed"] += 1
            else:
                if published:
                    report["published"] += 1
                else:
                    report["skipped"] += 1
        return report

    def run_once(self) -> dict[str, int]:
        """Scheduler protocol: perform one finite bounded recovery cycle."""
        return self.reconcile_pending_capacity(limit=100)

    def list_devices(self, owner_id: str) -> list[DeviceHeartbeat]:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128:
            raise ValueError("invalid_owner")
        cutoff = _stamp(_now() - timedelta(seconds=self.online_window_seconds))

        def read(active_ids):
            with self._connect() as db:
                rows = db.execute("""
                    SELECT device_id,status,sequence,reported_at,last_seen_at,capabilities_json
                    FROM device_agent_state WHERE owner_id=? ORDER BY last_seen_at DESC LIMIT 100
                """, (owner_id,)).fetchall()
            result = []
            for row in rows:
                revoked = row["device_id"] not in active_ids
                result.append(DeviceHeartbeat(
                    row["device_id"], row["status"], int(row["sequence"]),
                    row["reported_at"], row["last_seen_at"],
                    json.loads(row["capabilities_json"]),
                    row["last_seen_at"] >= cutoff and not revoked, revoked,
                ))
            return result

        return self.pairing.with_active_device_ids(owner_id, read)


def heartbeat_to_dict(heartbeat: DeviceHeartbeat) -> dict[str, Any]:
    return asdict(heartbeat)


class _Connection:
    def __init__(self, connection):
        self.connection = connection

    def __enter__(self):
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA busy_timeout=5000")
        self.connection.execute("PRAGMA foreign_keys=ON")
        return self.connection

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.connection.commit()
            else:
                self.connection.rollback()
        finally:
            self.connection.close()
        return False

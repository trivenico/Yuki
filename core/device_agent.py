"""Authenticated heartbeat and capability registry for paired Yuki devices.

Only bounded, descriptive hardware metadata is accepted. This service never
accepts commands, code, model files, or arbitrary task payloads.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from core.device_pairing import DevicePairingService
from core.sqlite_file_security import prepare_private_sqlite_path


_NAME = re.compile(r"^[^\x00-\x1f\x7f]{1,80}$")
_STATUSES = frozenset({"idle", "busy", "degraded"})
_MAX_VALUE = 2**60


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(value: datetime) -> str:
    if (
        not isinstance(value, datetime)
        or value.tzinfo is None
        or value.utcoffset() is None
    ):
        raise ValueError("clock_must_return_timezone_aware_datetime")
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


class DeviceAgentService:
    """Record replay-resistant heartbeat metadata for already-paired devices.

    The registry deliberately shares the pairing database. This lets credential
    authentication, revocation and heartbeat sequence advancement serialize in
    one SQLite write transaction instead of creating a cross-database race.
    """

    def __init__(
        self,
        database_path: str | Path,
        pairing: DevicePairingService,
        *,
        online_window_seconds: int = 90,
        reservation_service=None,
        inference_job_service=None,
    ) -> None:
        if not isinstance(pairing, DevicePairingService):
            raise TypeError("pairing must be a DevicePairingService")
        if (
            type(online_window_seconds) is not int
            or not 15 <= online_window_seconds <= 3600
        ):
            raise ValueError("online_window_seconds must be between 15 and 3600")
        self.database_path = prepare_private_sqlite_path(database_path)
        if (
            Path(self.database_path).resolve()
            != Path(pairing.database_path).expanduser().resolve()
        ):
            raise ValueError("device_agent_and_pairing_must_share_database")
        if reservation_service is not None and not all(
            callable(getattr(reservation_service, method, None))
            for method in (
                "_publish_capacity_for_device",
                "_advance_capacity_sequence_for_device",
                "revoke_device_reservations",
            )
        ):
            raise TypeError("reservation_service_must_support_capacity_and_revocation")
        if (
            reservation_service is not None
            and getattr(reservation_service, "pairing_service", None) is not pairing
        ):
            raise ValueError("reservation_service_must_use_configured_device_pairing")
        if inference_job_service is not None and (
            not callable(getattr(inference_job_service, "revoke_device_jobs_in_transaction", None))
            or getattr(inference_job_service, "pairing", None) is not pairing
        ):
            raise ValueError("inference_job_service_must_use_configured_device_pairing")
        if inference_job_service is not None and (
            Path(getattr(inference_job_service, "database_path", "")).expanduser().resolve()
            != Path(self.database_path).expanduser().resolve()
        ):
            raise ValueError("inference_job_service_must_share_pairing_database")
        self.pairing = pairing
        self.online_window_seconds = online_window_seconds
        self.reservation_service = reservation_service
        self.inference_job_service = inference_job_service
        with self._connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS device_agent_state (
                    device_id TEXT PRIMARY KEY,
                    owner_id TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('idle','busy','degraded')),
                    sequence INTEGER NOT NULL CHECK(sequence >= 0),
                    reported_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    capabilities_json TEXT NOT NULL
                )
                """
            )
            db.execute(
                "CREATE INDEX IF NOT EXISTS idx_device_agent_owner "
                "ON device_agent_state(owner_id,last_seen_at)"
            )
            db.execute("""
                CREATE TABLE IF NOT EXISTS device_capacity_outbox (
                    device_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL, memory_bytes INTEGER NOT NULL,
                    cpu_millicores INTEGER NOT NULL, gpu_memory_bytes INTEGER NOT NULL
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS device_capacity_watermark_outbox (
                    device_id TEXT PRIMARY KEY, owner_id TEXT NOT NULL,
                    sequence INTEGER NOT NULL
                )
            """)


    def _connect(self):
        connection = sqlite3.connect(self.database_path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout=5000")
        connection.execute("PRAGMA foreign_keys=ON")
        return _Connection(connection)

    @staticmethod
    def _validate_capabilities(value: Any) -> dict[str, Any]:
        allowed = {
            "os", "architecture", "cpu_cores", "cpu_millicores", "ram_total_bytes",
            "ram_available_bytes", "effective_cpu_cores", "effective_cpu_millicores",
            "host_cpu_cores", "host_cpu_millicores", "host_ram_total_bytes",
            "host_ram_available_bytes", "effective_ram_limit_bytes",
            "effective_ram_available_bytes", "gpus", "storage_free_bytes",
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
        for key in (
            "cpu_cores", "cpu_millicores", "ram_total_bytes", "ram_available_bytes",
            "effective_cpu_cores", "effective_cpu_millicores", "host_cpu_cores",
            "host_cpu_millicores", "host_ram_total_bytes", "host_ram_available_bytes",
            "effective_ram_limit_bytes", "effective_ram_available_bytes",
            "storage_free_bytes",
        ):
            item = value.get(key)
            if item is not None:
                if type(item) is not int or not 0 <= item <= _MAX_VALUE:
                    raise ValueError("invalid_capabilities")
                if key in {"cpu_cores", "effective_cpu_cores", "host_cpu_cores"} and item > 4096:
                    raise ValueError("invalid_capabilities")
                if key in {"cpu_millicores", "effective_cpu_millicores", "host_cpu_millicores"} and item > 4_096_000:
                    raise ValueError("invalid_capabilities")
                result[key] = item
        if (
            "ram_available_bytes" in result
            and "ram_total_bytes" in result
            and result["ram_available_bytes"] > result["ram_total_bytes"]
        ):
            raise ValueError("invalid_capabilities")
        if (
            "host_ram_available_bytes" in result
            and "host_ram_total_bytes" in result
            and result["host_ram_available_bytes"] > result["host_ram_total_bytes"]
        ):
            raise ValueError("invalid_capabilities")
        if (
            "effective_ram_available_bytes" in result
            and "effective_ram_limit_bytes" in result
            and result["effective_ram_available_bytes"] > result["effective_ram_limit_bytes"]
        ):
            raise ValueError("invalid_capabilities")
        if (
            "effective_ram_limit_bytes" in result
            and "host_ram_total_bytes" in result
            and result["effective_ram_limit_bytes"] > result["host_ram_total_bytes"]
        ):
            raise ValueError("invalid_capabilities")
        if (
            "ram_total_bytes" in result and "effective_ram_limit_bytes" in result
            and result["ram_total_bytes"] != result["effective_ram_limit_bytes"]
        ):
            raise ValueError("invalid_capabilities")
        if (
            "ram_available_bytes" in result and "effective_ram_available_bytes" in result
            and result["ram_available_bytes"] != result["effective_ram_available_bytes"]
        ):
            raise ValueError("invalid_capabilities")
        # cpu_cores is a legacy whole-core view of the same effective
        # capacity reported by cpu_millicores. Never let the rounded field
        # overstate schedulable capacity (e.g. 2 cores alongside 1500m).
        if (
            "cpu_cores" in result
            and "cpu_millicores" in result
            and result["cpu_cores"] != result["cpu_millicores"] // 1000
        ):
            raise ValueError("invalid_capabilities")
        for core_key, milli_key in (
            ("effective_cpu_cores", "effective_cpu_millicores"),
            ("host_cpu_cores", "host_cpu_millicores"),
        ):
            if core_key in result and milli_key in result and result[core_key] != result[milli_key] // 1000:
                raise ValueError("invalid_capabilities")
        if (
            "effective_cpu_millicores" in result and "cpu_millicores" in result
            and result["effective_cpu_millicores"] != result["cpu_millicores"]
        ):
            raise ValueError("invalid_capabilities")
        if (
            "effective_cpu_cores" in result and "cpu_cores" in result
            and result["effective_cpu_cores"] != result["cpu_cores"]
        ):
            raise ValueError("invalid_capabilities")
        # Effective schedulable CPU must never exceed the reported physical
        # host inventory. Prefer exact millicores; derive a whole-core bound
        # only for older clients that omit host_cpu_millicores.
        host_cpu_bound = result.get("host_cpu_millicores")
        if host_cpu_bound is None and "host_cpu_cores" in result:
            host_cpu_bound = result["host_cpu_cores"] * 1000
        effective_cpu = result.get(
            "effective_cpu_millicores", result.get("cpu_millicores")
        )
        if effective_cpu is None and "effective_cpu_cores" in result:
            effective_cpu = result["effective_cpu_cores"] * 1000
        if (
            host_cpu_bound is not None and effective_cpu is not None
            and effective_cpu > host_cpu_bound
        ):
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
                    if type(item) is not int or not 0 <= item <= _MAX_VALUE:
                        raise ValueError("invalid_capabilities")
                    safe_gpu[key] = item
            if (
                "memory_available_bytes" in safe_gpu
                and "memory_total_bytes" in safe_gpu
                and safe_gpu["memory_available_bytes"] > safe_gpu["memory_total_bytes"]
            ):
                raise ValueError("invalid_capabilities")
            safe_gpus.append(safe_gpu)
        if "gpus" in value:
            # Preserve an explicit empty inventory as zero GPU capacity;
            # omission remains unknown and fences the previous snapshot.
            result["gpus"] = safe_gpus
        if len(json.dumps(result, separators=(",", ":"), allow_nan=False)) > 12_000:
            raise ValueError("invalid_capabilities")
        return result

    def _capacity_from_capabilities(self, capabilities):
        memory = capabilities.get("ram_available_bytes")
        cpu = capabilities.get("cpu_millicores")
        # Missing GPU inventory is unknown; an explicit empty list is zero GPU.
        if "gpus" not in capabilities:
            return None
        gpus = capabilities["gpus"]
        if memory is None or cpu is None or not all(
            "memory_available_bytes" in gpu for gpu in gpus
        ):
            return None
        return memory, cpu, sum(gpu["memory_available_bytes"] for gpu in gpus)

    def heartbeat(
        self,
        token: str,
        *,
        sequence: int,
        status: str,
        capabilities: dict[str, Any],
    ) -> DeviceHeartbeat:
        if type(sequence) is not int or not 1 <= sequence <= 2**63 - 1:
            raise ValueError("invalid_sequence")
        if not isinstance(status, str) or status not in _STATUSES:
            raise ValueError("invalid_status")
        safe_capabilities = self._validate_capabilities(capabilities)
        timestamp = _stamp(_now())
        capacity = self._capacity_from_capabilities(safe_capabilities)

        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            device = self.pairing.authenticate_device_in_transaction(db, token)
            if device is None:
                raise PermissionError("invalid_device_credential")
            row = db.execute(
                "SELECT sequence FROM device_agent_state WHERE device_id=? AND owner_id=?",
                (device.device_id, device.owner_id),
            ).fetchone()
            if row is not None and sequence <= row["sequence"]:
                raise ValueError("stale_heartbeat")

            if self.reservation_service is not None:
                self.reservation_service._advance_capacity_sequence_for_device(
                    device, source_sequence=sequence,
                )
                if capacity is not None:
                    db.execute("""
                        INSERT INTO device_capacity_outbox(
                            device_id,owner_id,sequence,memory_bytes,cpu_millicores,gpu_memory_bytes
                        ) VALUES(?,?,?,?,?,?)
                        ON CONFLICT(device_id) DO UPDATE SET
                            owner_id=excluded.owner_id, sequence=excluded.sequence,
                            memory_bytes=excluded.memory_bytes,
                            cpu_millicores=excluded.cpu_millicores,
                            gpu_memory_bytes=excluded.gpu_memory_bytes
                    """, (device.device_id, device.owner_id, sequence, *capacity))
                    db.execute(
                        "DELETE FROM device_capacity_watermark_outbox WHERE device_id=? AND owner_id=?",
                        (device.device_id, device.owner_id),
                    )
                else:
                    db.execute(
                        "DELETE FROM device_capacity_outbox WHERE device_id=? AND owner_id=?",
                        (device.device_id, device.owner_id),
                    )
                    db.execute("""
                        INSERT INTO device_capacity_watermark_outbox(device_id,owner_id,sequence)
                        VALUES(?,?,?)
                        ON CONFLICT(device_id) DO UPDATE SET
                            owner_id=excluded.owner_id, sequence=excluded.sequence
                    """, (device.device_id, device.owner_id, sequence))

            db.execute("""
                INSERT INTO device_agent_state(
                    device_id,owner_id,status,sequence,reported_at,last_seen_at,capabilities_json
                ) VALUES(?,?,?,?,?,?,?)
                ON CONFLICT(device_id) DO UPDATE SET
                    status=excluded.status,
                    sequence=excluded.sequence,
                    reported_at=excluded.reported_at,
                    last_seen_at=excluded.last_seen_at,
                    capabilities_json=excluded.capabilities_json
                WHERE device_agent_state.owner_id=excluded.owner_id
            """, (
                device.device_id, device.owner_id, status, sequence, timestamp,
                timestamp, json.dumps(safe_capabilities, separators=(",", ":"), sort_keys=True),
            ))

        if self.reservation_service is not None:
            self.retry_pending_capacity(token)
        return DeviceHeartbeat(
            device.device_id, status, sequence, timestamp, timestamp,
            safe_capabilities, True,
        )

    def retry_pending_capacity(self, token: str) -> bool:
        """Replay a committed heartbeat's capacity outbox under pairing lock."""
        if self.reservation_service is None:
            return False
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            device = self.pairing.authenticate_device_in_transaction(db, token)
            if device is None:
                raise PermissionError("invalid_device_credential")
            capacity_row = db.execute("""
                SELECT sequence,memory_bytes,cpu_millicores,gpu_memory_bytes
                FROM device_capacity_outbox WHERE device_id=? AND owner_id=?
            """, (device.device_id, device.owner_id)).fetchone()
            watermark_row = db.execute("""
                SELECT sequence FROM device_capacity_watermark_outbox
                WHERE device_id=? AND owner_id=?
            """, (device.device_id, device.owner_id)).fetchone()
            if capacity_row is None and watermark_row is None:
                return False
            if watermark_row is not None and (
                capacity_row is None or watermark_row["sequence"] >= capacity_row["sequence"]
            ):
                sequence = int(watermark_row["sequence"])
                self.reservation_service._advance_capacity_sequence_for_device(
                    device, source_sequence=sequence,
                )
                db.execute("""
                    DELETE FROM device_capacity_watermark_outbox
                    WHERE device_id=? AND owner_id=? AND sequence=?
                """, (device.device_id, device.owner_id, sequence))
                return True
            row = capacity_row
            self.reservation_service._publish_capacity_for_device(
                device, memory_bytes=row["memory_bytes"],
                cpu_millicores=row["cpu_millicores"],
                gpu_memory_bytes=row["gpu_memory_bytes"],
                source_sequence=row["sequence"],
                allow_staged_sequence=True,
            )
            db.execute("""
                DELETE FROM device_capacity_outbox
                WHERE device_id=? AND owner_id=? AND sequence=?
            """, (device.device_id, device.owner_id, row["sequence"]))
            return True

    def list_devices(self, owner_id: str) -> list[DeviceHeartbeat]:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128:
            raise ValueError("invalid_owner")
        cutoff = _stamp(_now() - timedelta(seconds=self.online_window_seconds))
        with self._connect() as db:
            rows = db.execute(
                """
                SELECT state.device_id,state.status,state.sequence,state.reported_at,
                       state.last_seen_at,state.capabilities_json
                FROM device_agent_state AS state
                JOIN paired_devices AS device
                  ON device.device_id=state.device_id
                 AND device.owner_id=state.owner_id
                WHERE state.owner_id=? AND device.revoked_at IS NULL
                  AND NOT EXISTS (
                    SELECT 1 FROM device_revocation_operations AS revocation
                    WHERE revocation.owner_id=device.owner_id
                      AND revocation.device_id=device.device_id
                      AND revocation.state='pending'
                  )
                ORDER BY state.last_seen_at DESC,state.device_id LIMIT 100
                """,
                (owner_id,),
            ).fetchall()
        return [
            DeviceHeartbeat(
                row["device_id"], row["status"], row["sequence"],
                row["reported_at"], row["last_seen_at"],
                json.loads(row["capabilities_json"]),
                row["last_seen_at"] >= cutoff,
            )
            for row in rows
        ]

    def list_device_history(self, owner_id: str) -> list[dict[str, Any]]:
        """Return bounded, owner-scoped device history without credentials.

        Unlike list_devices(), this includes revoked pairings and devices that
        have never sent a heartbeat. Historical records are never online.
        """
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 128:
            raise ValueError("invalid_owner")
        cutoff = _stamp(_now() - timedelta(seconds=self.online_window_seconds))
        with self._connect() as db:
            rows = db.execute(
                """
                SELECT device.device_id,device.name,device.created_at,device.revoked_at,
                       EXISTS (
                           SELECT 1 FROM device_revocation_operations AS revocation
                           WHERE revocation.owner_id=device.owner_id
                             AND revocation.device_id=device.device_id
                             AND revocation.state='pending'
                       ) AS revocation_pending,
                       state.status,state.sequence,state.reported_at,state.last_seen_at,
                       state.capabilities_json
                FROM paired_devices AS device
                LEFT JOIN device_agent_state AS state
                  ON state.device_id=device.device_id AND state.owner_id=device.owner_id
                WHERE device.owner_id=?
                ORDER BY COALESCE(state.last_seen_at,device.created_at) DESC,
                         device.device_id LIMIT 100
                """,
                (owner_id,),
            ).fetchall()
        history = []
        for row in rows:
            revoked = row["revoked_at"] is not None
            revocation_pending = bool(row["revocation_pending"])
            last_seen = row["last_seen_at"]
            history.append({
                "device_id": row["device_id"],
                "name": row["name"],
                "created_at": row["created_at"],
                "revoked": revoked,
                "revoked_at": row["revoked_at"],
                "revocation_pending": revocation_pending,
                "status": row["status"],
                "sequence": row["sequence"],
                "reported_at": row["reported_at"],
                "last_seen_at": last_seen,
                "capabilities": json.loads(row["capabilities_json"])
                    if row["capabilities_json"] is not None else {},
                "online": bool(
                    not revoked and not revocation_pending
                    and last_seen is not None and last_seen >= cutoff
                ),
            })
        return history

    def _apply_device_revocation(self, owner_id: str, device_id: str) -> bool:
        """Apply dependent invalidations; acknowledge only after every step succeeds."""
        transaction_callback = None
        if self.inference_job_service is not None:
            transaction_callback = lambda db: (
                self.inference_job_service.revoke_device_jobs_in_transaction(
                    db, owner_id, device_id
                )
            )
        callback = None
        if self.reservation_service is not None:
            callback = lambda: self.reservation_service.revoke_device_reservations(
                owner_id, device_id
            )
        changed = self.pairing.revoke_device(
            owner_id, device_id, in_transaction=transaction_callback,
            before_commit=callback,
        )
        # Separate acknowledgement intentionally follows the cross-database work.
        self.pairing.complete_device_revocation(owner_id, device_id)
        return changed

    def revoke_device(self, owner_id: str, device_id: str) -> bool:
        """Durably journal revocation before invalidating jobs and reservation leases."""
        self.pairing.begin_device_revocation(owner_id, device_id)
        return self._apply_device_revocation(owner_id, device_id)

    def reconcile_device_revocations(self, *, limit: int = 100) -> dict[str, int]:
        """Retry pending revocations in bounded batches; unresolved entries fail closed."""
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("invalid_limit")
        completed = 0
        deferred = 0
        while True:
            pending = self.pairing.pending_device_revocations(limit=limit)
            if not pending:
                break
            batch_completed = 0
            for owner_id, device_id in pending:
                try:
                    self._apply_device_revocation(owner_id, device_id)
                    completed += 1
                    batch_completed += 1
                except Exception:
                    deferred += 1
            if deferred or batch_completed == 0:
                break
        return {"completed": completed, "deferred": deferred}


def heartbeat_to_dict(heartbeat: DeviceHeartbeat) -> dict[str, Any]:
    return asdict(heartbeat)


class _Connection:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    def __enter__(self) -> sqlite3.Connection:
        return self.connection

    def __exit__(self, exc_type, exc, tb) -> bool:
        try:
            if exc_type is None:
                self.connection.commit()
            else:
                self.connection.rollback()
        finally:
            self.connection.close()
        return False

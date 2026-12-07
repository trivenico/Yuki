"""Explicit host-managed scheduler for immutable archive retention scans.

The scheduler owns no thread at import/construction time. Its SQLite schedule
lease is single-host/local-filesystem only; provider scans remain read-only.
"""
from __future__ import annotations

import threading
from datetime import datetime, timezone
from time import monotonic


class RecoveryArchiveRetentionScheduler:
    def __init__(self, *, monitor, receipts_provider=None, worker_id: str,
                 poll_interval_seconds: float = 10.0, lease_seconds: int = 120,
                 inventory_page_size: int = 100, max_inventory_items: int = 500,
                 max_inventory_pages: int = 10):
        if not callable(getattr(monitor, "claim_due_scan", None)):
            raise TypeError("retention_monitor_schedule_interface_invalid")
        if receipts_provider is not None and not callable(receipts_provider):
            raise TypeError("retention_receipts_provider_invalid")
        if receipts_provider is None and not callable(getattr(getattr(monitor, "archiver", None), "discover_archive_receipts", None)):
            raise TypeError("retention_archive_inventory_not_supported")
        if type(inventory_page_size) is not int or not 1 <= inventory_page_size <= 500:
            raise ValueError("retention_inventory_page_size_invalid")
        if type(max_inventory_items) is not int or not 1 <= max_inventory_items <= 500:
            raise ValueError("retention_inventory_max_items_invalid")
        if type(max_inventory_pages) is not int or not 1 <= max_inventory_pages <= 100:
            raise ValueError("retention_inventory_max_pages_invalid")
        if not isinstance(worker_id, str) or not worker_id.strip() or len(worker_id) > 100:
            raise ValueError("retention_scheduler_worker_id_invalid")
        if isinstance(poll_interval_seconds, bool) or not isinstance(poll_interval_seconds, (int, float)) or not 0.1 <= poll_interval_seconds <= 300:
            raise ValueError("retention_scheduler_poll_interval_invalid")
        if type(lease_seconds) is not int or not 30 <= lease_seconds <= 3600:
            raise ValueError("retention_scheduler_lease_seconds_invalid")
        self.monitor = monitor
        self.receipts_provider = receipts_provider
        self.inventory_page_size = inventory_page_size
        self.max_inventory_items = max_inventory_items
        self.max_inventory_pages = max_inventory_pages
        self.worker_id = worker_id.strip()
        self.poll_interval_seconds = float(poll_interval_seconds)
        self.lease_seconds = lease_seconds
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._cycles = 0
        self._last_error_code = None
        self._last_scan_at = None
        self._last_scan_result = None

    def run_once(self, *, now: datetime | None = None) -> dict:
        lease = self.monitor.claim_due_scan(worker_id=self.worker_id, now=now,
                                            lease_seconds=self.lease_seconds)
        if lease is None:
            return {"state": "not_due"}
        try:
            if self.receipts_provider is not None:
                receipts = self.receipts_provider()
            else:
                receipts = []
                cursor = self.monitor.get_inventory_cursor()
                next_inventory_cursor = None
                seen_cursors = {cursor} if cursor is not None else set()
                seen_versions = set()
                pages_read = 0
                while len(receipts) < self.max_inventory_items and pages_read < self.max_inventory_pages:
                    pages_read += 1
                    page = self.monitor.archiver.discover_archive_receipts(
                        limit=min(self.inventory_page_size, self.max_inventory_items - len(receipts)),
                        cursor=cursor,
                    )
                    if not isinstance(page, dict) or not isinstance(page.get("receipts"), list):
                        raise ValueError("retention_inventory_page_invalid")
                    if len(page["receipts"]) > min(self.inventory_page_size, self.max_inventory_items - len(receipts)):
                        raise ValueError("retention_inventory_page_limit_exceeded")
                    for receipt in page["receipts"]:
                        payload = receipt.get("payload") if isinstance(receipt, dict) else None
                        identity = (payload.get("object_key"), payload.get("version_id")) if isinstance(payload, dict) else None
                        if (not isinstance(identity[0], str) or not identity[0]
                                or not isinstance(identity[1], str) or not identity[1] or identity in seen_versions):
                            raise ValueError("retention_inventory_duplicate_or_invalid_version")
                        seen_versions.add(identity)
                    receipts.extend(page["receipts"])
                    next_cursor = page.get("next_cursor")
                    if next_cursor is None:
                        next_inventory_cursor = None
                        break
                    if next_cursor == cursor or next_cursor in seen_cursors:
                        raise ValueError("retention_inventory_cursor_cycle")
                    seen_cursors.add(next_cursor)
                    cursor = next_cursor
                    next_inventory_cursor = next_cursor
                if pages_read >= self.max_inventory_pages and next_inventory_cursor is not None:
                    raise ValueError("retention_inventory_page_budget_exhausted")
                if not receipts:
                    self.monitor.complete_scan(lease_token=lease["lease_token"], now=now, inventory_cursor=None)
                    with self._lock:
                        self._cycles += 1
                        self._last_error_code = None
                        self._last_scan_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
                        self._last_scan_result = {"scanned": 0, "alerts_created": 0,
                                                  "already_alerted": 0, "invalid_receipts": 0}
                    return {"state": "completed", "scanned": 0, "alerts_created": 0,
                            "already_alerted": 0, "invalid_receipts": 0}
            result = self.monitor.scan(receipts, now=now)
            result["inventory_truncated"] = (
                self.receipts_provider is None and len(receipts) >= self.max_inventory_items
            )
            self.monitor.complete_scan(lease_token=lease["lease_token"], now=now,
                                       inventory_cursor=(next_inventory_cursor if self.receipts_provider is None else None))
            with self._lock:
                self._cycles += 1
                self._last_error_code = None
                self._last_scan_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
                self._last_scan_result = {
                    "scanned": result["scanned"], "alerts_created": result["alerts_created"],
                    "already_alerted": result["already_alerted"],
                    "invalid_receipts": result["invalid_receipts"],
                }
            return {"state": "completed", **result}
        except Exception as exc:
            try:
                self.monitor.fail_scan(lease_token=lease["lease_token"], now=now)
            except Exception:
                pass
            code = type(exc).__name__[:80]
            with self._lock:
                self._last_error_code = code
            return {"state": "retry_scheduled", "error_code": code}

    def health(self) -> dict:
        with self._lock:
            return {
                "status": "degraded" if self._last_error_code else "ready",
                "worker_id": self.worker_id, "completed_cycles": self._cycles,
                "last_error_code": self._last_error_code,
                "last_scan_at": self._last_scan_at,
                "last_scan_result": self._last_scan_result,
                "schedule": self.monitor.get_scan_schedule(),
            }

    def run_forever(self, *, stop_event=None, on_health=None) -> None:
        while not self._stop.is_set() and (stop_event is None or not stop_event.is_set()):
            self.run_once()
            if on_health is not None:
                on_health(self.health())
            self._stop.wait(self.poll_interval_seconds)

    def stop(self) -> None:
        self._stop.set()

"""Dedicated process entrypoint for recurring workflow dispatch.

Run as one supervised worker process, not inside every API replica. The
scheduler only enqueues durable workflow runs; it never executes actions.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import os
try:
    import fcntl
except ImportError:  # Windows can import the module, but systemd service locking is POSIX-only.
    fcntl = None
from pathlib import Path
import signal
import socket
import stat
import threading
from typing import Mapping

from automation.recurring_dispatcher import RecurringTaskDispatcher
from automation.recurring_job_store import RecurringJobStore
from automation.recurring_scheduler import RecurringSchedulerWorker
from automation.recurring_scheduler_health import write_health_snapshot
from automation.workflow_store import WorkflowRunStore
from core.sqlite_file_security import prepare_private_sqlite_path


@dataclass(frozen=True)
class SchedulerServiceSettings:
    database_path: str
    health_path: str
    worker_id: str
    poll_interval_seconds: float
    lease_seconds: int
    batch_limit: int


def load_settings(environ: Mapping[str, str] | None = None) -> SchedulerServiceSettings:
    env = os.environ if environ is None else environ
    raw_path = str(env.get("YUKI_RECURRING_DATABASE_PATH", "")).strip()
    if not raw_path or raw_path == ":memory:" or len(raw_path) > 4096:
        raise ValueError("YUKI_RECURRING_DATABASE_PATH must be a persistent filesystem path.")
    database_path = str(Path(raw_path).expanduser().resolve())
    worker_id = str(env.get("YUKI_RECURRING_WORKER_ID", f"{socket.gethostname()}-{os.getpid()}")).strip()
    if not worker_id or len(worker_id) > 200 or "\x00" in worker_id:
        raise ValueError("YUKI_RECURRING_WORKER_ID must be non-empty bounded text.")
    try:
        poll = float(env.get("YUKI_RECURRING_POLL_SECONDS", "5"))
        lease = int(env.get("YUKI_RECURRING_LEASE_SECONDS", "60"))
        limit = int(env.get("YUKI_RECURRING_BATCH_LIMIT", "25"))
    except (TypeError, ValueError) as exc:
        raise ValueError("Recurring scheduler numeric settings must be valid numbers.") from exc
    if not 0.1 <= poll <= 300:
        raise ValueError("YUKI_RECURRING_POLL_SECONDS must be between 0.1 and 300.")
    if not 1 <= lease <= 3600:
        raise ValueError("YUKI_RECURRING_LEASE_SECONDS must be between 1 and 3600.")
    if not 1 <= limit <= 100:
        raise ValueError("YUKI_RECURRING_BATCH_LIMIT must be between 1 and 100.")
    health_path = str(Path(env.get("YUKI_RECURRING_HEALTH_PATH", database_path + ".health.json")).expanduser().resolve())
    if health_path == database_path:
        raise ValueError("Health snapshot path must differ from the SQLite database path.")
    return SchedulerServiceSettings(database_path, health_path, worker_id, poll, lease, limit)


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="seconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in ("worker_id", "status", "cycles", "claimed", "dispatched",
                    "retryable_failures", "last_error_code"):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def configure_logging() -> logging.Logger:
    logger = logging.getLogger("yuki.recurring_scheduler")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(_JsonFormatter())
        logger.addHandler(handler)
    return logger


def acquire_process_lock(database_path: str) -> int:
    """Acquire a non-blocking, host-local singleton lock for this SQLite worker."""
    if fcntl is None:
        raise RuntimeError("Recurring scheduler singleton locking requires a POSIX host.")
    lock_path = database_path + ".scheduler.lock"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0)
    if os.name == "posix":
        flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(lock_path, flags, 0o600)
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RuntimeError("Recurring scheduler lock must be a regular single-link file.")
        if os.name == "posix":
            os.fchmod(descriptor, 0o600)
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        os.close(descriptor)
        raise RuntimeError("A recurring scheduler is already active for this database on this host.") from exc
    except Exception:
        os.close(descriptor)
        raise
    return descriptor


def release_process_lock(descriptor: int) -> None:
    if fcntl is None:
        raise RuntimeError("Recurring scheduler singleton locking requires a POSIX host.")
    try:
        fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def build_scheduler(settings: SchedulerServiceSettings) -> RecurringSchedulerWorker:
    # Both stores share one local SQLite database file so their durable
    # idempotency hand-off is on the same host and filesystem.
    recurring_store = RecurringJobStore(settings.database_path)
    workflow_store = WorkflowRunStore(settings.database_path)
    dispatcher = RecurringTaskDispatcher(recurring_store, workflow_store)
    return RecurringSchedulerWorker(
        dispatcher,
        worker_id=settings.worker_id,
        poll_interval_seconds=settings.poll_interval_seconds,
        lease_seconds=settings.lease_seconds,
        batch_limit=settings.batch_limit,
    )


def main() -> int:
    logger = configure_logging()
    lock_descriptor = None
    try:
        settings = load_settings()
        settings = SchedulerServiceSettings(
            database_path=prepare_private_sqlite_path(settings.database_path),
            health_path=settings.health_path,
            worker_id=settings.worker_id,
            poll_interval_seconds=settings.poll_interval_seconds,
            lease_seconds=settings.lease_seconds,
            batch_limit=settings.batch_limit,
        )
        lock_descriptor = acquire_process_lock(settings.database_path)
        scheduler = build_scheduler(settings)
    except Exception as exc:
        if lock_descriptor is not None:
            release_process_lock(lock_descriptor)
        logger.error("Recurring scheduler startup failed: %s", type(exc).__name__)
        return 2

    stop_event = threading.Event()

    def request_stop(signum, _frame):
        logger.info("Recurring scheduler shutdown requested: signal=%s", signum)
        stop_event.set()

    signal.signal(signal.SIGTERM, request_stop)
    signal.signal(signal.SIGINT, request_stop)
    logger.info("Recurring scheduler started", extra={"worker_id": settings.worker_id})
    try:
        scheduler.run_forever(
            stop_event,
            on_health=lambda health: write_health_snapshot(settings.health_path, health),
        )
    except Exception as exc:
        logger.error("Recurring scheduler stopped unexpectedly: %s", type(exc).__name__,
                     extra={"worker_id": settings.worker_id})
        return 1
    finally:
        release_process_lock(lock_descriptor)
    health = scheduler.health
    logger.info(
        "Recurring scheduler stopped",
        extra={
            "worker_id": settings.worker_id,
            "status": health.status,
            "cycles": health.cycles,
            "dispatched": health.dispatched,
            "retryable_failures": health.retryable_failures,
            "last_error_code": health.last_error_code,
        },
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

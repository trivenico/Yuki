"""Durable intent journal for gate-first Docker resources.

The journal is operational recovery metadata, not an authorization source.
Its parent directory must be a service-owned private directory. SQLite FULL
synchronous commits make each state transition durable before the caller
continues allocating or releasing resources.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import shutil
import stat
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
import fcntl


_CONTAINER_NAME = re.compile(r"^yuki-[0-9a-f]{32}$")
_CONTAINER_ID = re.compile(r"^[0-9a-f]{64}$")
_EXECUTION_ID = re.compile(r"^[0-9a-f]{32}$")
_PRIVATE_DIRECTORY_NAME = re.compile(r"^yuki-gate-[0-9a-f]{32}$")


class GateResourceJournalError(RuntimeError):
    """The durable gate-resource journal could not safely record state."""


class GateResourceReconciliationBusy(GateResourceJournalError):
    """Another operator currently owns the reconciliation lock."""


@dataclass(frozen=True)
class GateResourceIntent:
    execution_id: str
    task_id: str
    worker_id: str
    private_directory: str
    container_name: str
    container_id: str | None
    state: str
    created_at: float
    updated_at: float
    owner_pid: int
    owner_start_time: str


class GateResourceReconciliationJournal:
    """Cross-process SQLite journal retaining every unresolved resource intent."""

    def __init__(self, *, database_path: str):
        if type(database_path) is not str or not os.path.isabs(database_path):
            raise ValueError("database_path must be absolute")
        path = Path(database_path)
        parent = path.parent
        if parent.is_symlink() or not parent.is_dir():
            raise ValueError("journal parent must be an existing real directory")
        info = parent.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("journal parent must be service-owned and private")
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise ValueError("journal database must be a regular non-symlink file")
        self.database_path = str(path)
        self._thread_lock = threading.RLock()
        try:
            with self._connect() as db:
                # Serialize schema inspection and additive migrations across
                # processes. Without one write transaction, two starters can
                # both observe a missing column and race the same ALTER TABLE.
                db.execute("BEGIN IMMEDIATE")
                db.execute("""
                    CREATE TABLE IF NOT EXISTS gate_resource_intents (
                        execution_id TEXT PRIMARY KEY,
                        task_id TEXT NOT NULL,
                        worker_id TEXT NOT NULL,
                        private_directory TEXT NOT NULL,
                        container_name TEXT NOT NULL UNIQUE,
                        container_id TEXT UNIQUE,
                        state TEXT NOT NULL CHECK(state IN (
                            'intent', 'directory_ready', 'container_created',
                            'container_absent', 'directory_absent'
                        )),
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        owner_pid INTEGER NOT NULL DEFAULT 0,
                        owner_start_time TEXT NOT NULL DEFAULT ''
                    )
                """)
                columns = {row[1] for row in db.execute("PRAGMA table_info(gate_resource_intents)")}
                if "owner_pid" not in columns:
                    db.execute("ALTER TABLE gate_resource_intents ADD COLUMN owner_pid INTEGER NOT NULL DEFAULT 0")
                if "owner_start_time" not in columns:
                    db.execute("ALTER TABLE gate_resource_intents ADD COLUMN owner_start_time TEXT NOT NULL DEFAULT ''")
                db.execute("CREATE INDEX IF NOT EXISTS gate_resource_pending_idx ON gate_resource_intents(state, created_at)")
                # _connect() closes the connection but does not commit its transaction.
                # Persist the complete migration before another process opens the journal.
                db.commit()
            os.chmod(self.database_path, 0o600)
            database_info = path.stat()
            if database_info.st_uid != os.getuid() or database_info.st_nlink != 1:
                raise ValueError("journal database must be service-owned and single-link")
        except (OSError, sqlite3.Error) as exc:
            raise GateResourceJournalError("gate resource journal initialization failed") from exc

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=10, isolation_level="IMMEDIATE")
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA foreign_keys=ON")
            yield db
        finally:
            db.close()

    @staticmethod
    def _process_start_time(pid: int) -> str | None:
        try:
            raw = Path(f"/proc/{pid}/stat").read_text(encoding="ascii")
            fields = raw.rsplit(")", 1)[1].split()
            return fields[19] if len(fields) > 19 else None
        except FileNotFoundError:
            return None
        except ProcessLookupError:
            return None
        except OSError as exc:
            # Permission and procfs errors are not proof of process death.
            # Fail closed so an inaccessible live owner cannot be reaped.
            raise GateResourceJournalError(
                "cannot verify gate resource owner process identity"
            ) from exc
        except IndexError as exc:
            raise GateResourceJournalError(
                "gate resource owner process identity is malformed"
            ) from exc

    @classmethod
    def _current_process_start_time(cls) -> str:
        value = cls._process_start_time(os.getpid())
        if value is None:
            raise GateResourceJournalError("cannot establish process identity for resource ownership")
        return value

    @classmethod
    def owner_is_alive(cls, intent: GateResourceIntent) -> bool:
        if type(intent.owner_pid) is not int or intent.owner_pid <= 0 or not intent.owner_start_time:
            return False
        return cls._process_start_time(intent.owner_pid) == intent.owner_start_time

    @staticmethod
    def _validate_text(value: str, name: str) -> None:
        if type(value) is not str or not value or len(value) > 200 or "\x00" in value:
            raise ValueError(f"{name} must be a bounded non-empty string")

    def begin(
        self, *, task_id: str, worker_id: str,
        private_directory: str, container_name: str,
    ) -> GateResourceIntent:
        self._validate_text(task_id, "task_id")
        self._validate_text(worker_id, "worker_id")
        if type(private_directory) is not str or not os.path.isabs(private_directory):
            raise ValueError("private_directory must be absolute")
        if type(container_name) is not str or not _CONTAINER_NAME.fullmatch(container_name):
            raise ValueError("container_name must be a generated Yuki name")
        execution_id = uuid.uuid4().hex
        now = time.time()
        try:
            with self._thread_lock, self._connect() as db:
                db.execute(
                    """INSERT INTO gate_resource_intents
                    (execution_id, task_id, worker_id, private_directory,
                     container_name, container_id, state, created_at, updated_at,
                     owner_pid, owner_start_time)
                    VALUES (?, ?, ?, ?, ?, NULL, 'intent', ?, ?, ?, ?)""",
                    (execution_id, task_id, worker_id, private_directory, container_name,
                     now, now, os.getpid(), self._current_process_start_time()),
                )
                db.commit()
            return self.get(execution_id)
        except (OSError, sqlite3.Error) as exc:
            raise GateResourceJournalError("could not durably record gate resource intent") from exc

    def _transition(self, execution_id: str, *, allowed: tuple[str, ...], state: str,
                    container_id: str | None = None) -> GateResourceIntent:
        if type(execution_id) is not str or not _EXECUTION_ID.fullmatch(execution_id):
            raise ValueError("execution_id is invalid")
        if container_id is not None and (type(container_id) is not str or not _CONTAINER_ID.fullmatch(container_id)):
            raise ValueError("container_id must be a full daemon-assigned ID")
        try:
            with self._thread_lock, self._connect() as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute("SELECT state, container_id FROM gate_resource_intents WHERE execution_id=?", (execution_id,)).fetchone()
                if row is None or row[0] not in allowed:
                    raise GateResourceJournalError("gate resource journal transition is stale or missing")
                if row[1] is not None and container_id is not None and row[1] != container_id:
                    raise GateResourceJournalError("gate resource container identity cannot be replaced")
                db.execute(
                    "UPDATE gate_resource_intents SET state=?, container_id=COALESCE(container_id, ?), updated_at=? WHERE execution_id=?",
                    (state, container_id, time.time(), execution_id),
                )
                db.commit()
            return self.get(execution_id)
        except sqlite3.Error as exc:
            raise GateResourceJournalError("gate resource journal transition failed") from exc

    def mark_directory_ready(self, execution_id: str) -> GateResourceIntent:
        return self._transition(execution_id, allowed=("intent",), state="directory_ready")

    def record_container(self, execution_id: str, container_id: str) -> GateResourceIntent:
        return self._transition(execution_id, allowed=("directory_ready",), state="container_created", container_id=container_id)

    def mark_container_absent(self, execution_id: str) -> GateResourceIntent:
        return self._transition(execution_id, allowed=("intent", "directory_ready", "container_created"), state="container_absent")

    def mark_directory_absent(self, execution_id: str) -> GateResourceIntent:
        return self._transition(execution_id, allowed=("container_absent",), state="directory_absent")

    def get(self, execution_id: str) -> GateResourceIntent:
        with self._thread_lock, self._connect() as db:
            row = db.execute(
                """SELECT execution_id, task_id, worker_id, private_directory,
                   container_name, container_id, state, created_at, updated_at,
                   owner_pid, owner_start_time
                   FROM gate_resource_intents WHERE execution_id=?""",
                (execution_id,),
            ).fetchone()
        if row is None:
            raise KeyError("gate resource intent not found")
        return GateResourceIntent(*row)

    def pending(self, *, limit: int = 100) -> list[GateResourceIntent]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        with self._thread_lock, self._connect() as db:
            rows = db.execute(
                """SELECT execution_id, task_id, worker_id, private_directory,
                   container_name, container_id, state, created_at, updated_at,
                   owner_pid, owner_start_time
                   FROM gate_resource_intents
                   ORDER BY created_at LIMIT ?""",
                (limit,),
            ).fetchall()
        return [GateResourceIntent(*row) for row in rows]

    def complete(self, execution_id: str) -> None:
        if type(execution_id) is not str or not _EXECUTION_ID.fullmatch(execution_id):
            raise ValueError("execution_id is invalid")
        try:
            with self._thread_lock, self._connect() as db:
                cursor = db.execute(
                    "DELETE FROM gate_resource_intents WHERE execution_id=? AND state='directory_absent'",
                    (execution_id,),
                )
                if cursor.rowcount != 1:
                    raise GateResourceJournalError("cannot clear an unresolved gate resource intent")
                db.commit()
        except sqlite3.Error as exc:
            raise GateResourceJournalError("could not clear completed gate resource intent") from exc


class GateResourceReconciler:
    """Reconcile journaled resources using exact daemon identity and a private root."""

    def __init__(self, *, journal: GateResourceReconciliationJournal,
                 docker_client, private_directory_root: str):
        if not isinstance(journal, GateResourceReconciliationJournal):
            raise TypeError("journal must be a GateResourceReconciliationJournal")
        if not callable(getattr(docker_client, "remove_container", None)) or not callable(
            getattr(docker_client, "_remove_generated_name", None)
        ):
            raise TypeError("docker_client must expose exact-ID and generated-name reconciliation")
        root = Path(private_directory_root)
        if not root.is_absolute() or root.is_symlink() or not root.is_dir():
            raise ValueError("private_directory_root must be an existing real directory")
        info = root.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("private_directory_root must be service-owned and private")
        self.journal = journal
        self.docker_client = docker_client
        self.private_directory_root = root.resolve(strict=True)

    @contextmanager
    def _reconciliation_lock(self):
        """Serialize operators across processes sharing this private resource root."""
        lock_path = self.private_directory_root / ".gate-resource-reconciliation.lock"
        flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
        descriptor = None
        try:
            descriptor = os.open(lock_path, flags, 0o600)
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_nlink != 1
                or info.st_mode & 0o077
            ):
                raise GateResourceJournalError("reconciliation lock file ownership or mode is unsafe")
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            if descriptor is not None:
                os.close(descriptor)
            raise GateResourceReconciliationBusy("another operator is already reconciling this resource root") from exc
        except GateResourceJournalError:
            if descriptor is not None:
                os.close(descriptor)
            raise
        except OSError as exc:
            if descriptor is not None:
                os.close(descriptor)
            raise GateResourceJournalError("could not safely acquire reconciliation lock") from exc
        try:
            yield
        finally:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
            finally:
                os.close(descriptor)

    def reconcile_one(self, execution_id: str) -> bool:
        """Return True only after both resources are verified absent and journaled."""
        with self._reconciliation_lock():
            return self._reconcile_one_locked(execution_id)

    def _reconcile_one_locked(self, execution_id: str) -> bool:
        intent = self.journal.get(execution_id)
        if self.journal.owner_is_alive(intent):
            return False
        directory = Path(intent.private_directory)
        if (
            directory.parent.resolve(strict=True) != self.private_directory_root
            or not _PRIVATE_DIRECTORY_NAME.fullmatch(directory.name)
            or directory.is_symlink()
        ):
            raise GateResourceJournalError("journaled private directory is outside the trusted resource namespace")

        # In the initial intent state Docker create has not been attempted:
        # the executor only attempts it after directory_ready is committed.
        # If the path already exists here, it may be a collision that this
        # execution never owned. Preserve it rather than infer ownership from
        # its name, mode, or service UID. A crash between mkdir and the
        # directory_ready commit therefore requires operator investigation.
        if intent.state == "intent":
            if directory.exists() or directory.is_symlink():
                return False
            self.journal.mark_container_absent(execution_id)
        elif intent.state not in {"container_absent", "directory_absent"}:
            if intent.container_id is not None:
                removed = self.docker_client.remove_container(container_id=intent.container_id)
            else:
                removed = self.docker_client._remove_generated_name(
                    container_name=intent.container_name
                )
            if removed is not True:
                return False
            self.journal.mark_container_absent(execution_id)

        current = self.journal.get(execution_id)
        if current.state != "directory_absent":
            if directory.exists():
                info = directory.stat()
                if not directory.is_dir() or info.st_uid != os.getuid() or info.st_mode & 0o077:
                    raise GateResourceJournalError("journaled private directory ownership or mode is unsafe")
                shutil.rmtree(directory)
            if directory.exists() or directory.is_symlink():
                return False
            self.journal.mark_directory_absent(execution_id)
        self.journal.complete(execution_id)
        return True

    def reconcile_pending(self, *, limit: int = 100) -> tuple[str, ...]:
        """Attempt a bounded batch; individual failures remain durably pending."""
        completed: list[str] = []
        for intent in self.journal.pending(limit=limit):
            try:
                if self.reconcile_one(intent.execution_id):
                    completed.append(intent.execution_id)
            except GateResourceReconciliationBusy:
                raise
            except Exception:
                continue
        return tuple(completed)

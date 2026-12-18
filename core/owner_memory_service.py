"""Authenticated encrypted owner CRUD with consent-gated model context.

Owner identifiers are hashed before becoming path or keyring account names.
Memory uses AES-GCM with keys held in a supported OS credential store; there
is deliberately no plaintext fallback.
"""
from __future__ import annotations

import hashlib
import math
import threading
from contextlib import contextmanager
import os
import stat
import weakref
from pathlib import Path
from typing import Any, Callable

from companion.memory import MemoryStore
from companion.secure_memory import EncryptedMemoryStore, _SERVICE as _MEMORY_KEYRING_SERVICE
from core.json_file_store import file_lock
from core.portable_paths import ensure_private_directory


def _finite_number(value: Any) -> bool:
    """Return finite-number status without leaking int-to-float overflow."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, TypeError, ValueError):
        return False


class OwnerMemoryStoreAdapter:
    """Lazy owner-bound memory facade; each call is independently fenced."""

    def __init__(self, service: "OwnerMemoryService", owner_id: str):
        self._service = service
        self._owner_id = service._validate_owner_id(owner_id)

    def add(self, text: str, *, category: str = "note") -> dict:
        return self._service._run(self._owner_id, "memory.write",
            lambda: self._service._store(self._owner_id).add(text, category=category))

    def list(self, limit: int = 50) -> list[dict]:
        return self._service._run(self._owner_id, "memory.read",
            lambda: self._service._store(self._owner_id).list(limit=limit))

    def update(self, memory_id: str, text: str, *, category: str | None = None,
               confidence: float | None = None) -> dict | None:
        return self._service._run(self._owner_id, "memory.correct",
            lambda: self._service._store(self._owner_id).update(
                memory_id, text, category=category, confidence=confidence))

    def delete(self, memory_id: str) -> bool:
        return self._service._run(self._owner_id, "memory.delete",
            lambda: self._service._store(self._owner_id).delete(memory_id))

    def clear(self) -> int:
        return self._service._run(self._owner_id, "memory.clear",
            lambda: self._service._store(self._owner_id).clear())

    def context_entries(self, *, query: str, limit: int = 10) -> list[dict]:
        return self._service.context_entries(self._owner_id, query=query, limit=limit)


class OwnerMemoryContextAdapter:
    """Resolve consent and memory under a fresh owner-operation fence per read."""

    def __init__(self, service: "OwnerMemoryService", owner_id: str):
        self._service = service
        self._owner_id = owner_id

    @property
    def context_enabled(self) -> bool:
        return self._service.status_for_owner(self._owner_id)

    def context_snapshot(self, *, query: str, limit: int = 10) -> dict:
        return self._service.context_snapshot(self._owner_id, query=query, limit=limit)

    @contextmanager
    def context_use_scope(self, *, ttl_seconds: float = 180.0, renew_interval_seconds: float = 30.0):
        """Hold a renewable distributed lease for the complete downstream model use."""
        with self._service.context_use_scope(
            self._owner_id, ttl_seconds=ttl_seconds,
            renew_interval_seconds=renew_interval_seconds,
        ) as lease_lost:
            yield lease_lost

    def context_entries(self, *, query: str, limit: int = 10) -> list[dict]:
        return self._service.context_entries(self._owner_id, query=query, limit=limit)

    def contradiction_candidates(self, *, min_overlap: float = 0.5, limit: int = 100) -> list[dict]:
        return self._service._run(
            self._owner_id, "memory.conflicts.read",
            lambda: self._service._store(self._owner_id).contradiction_candidates(
                min_overlap=min_overlap, limit=limit))


class OwnerMemoryService:
    """Expose CRUD and model context over isolated encrypted owner memory files."""

    def __init__(
        self, root: str | Path, consent_store: Any, *,
        keyring_module: Any | None = None, aesgcm_class: Any | None = None,
        legacy_path: str | Path | None = None,
        owner_fence_verifier: Callable[[str], bool] | None = None,
        operation_coordinator: Any | None = None,
    ):
        if not all(callable(getattr(consent_store, name, None))
                   for name in ("is_enabled", "set_enabled")):
            raise TypeError("consent_store must provide is_enabled() and set_enabled().")
        requested = Path(root).expanduser()
        if requested.is_symlink():
            raise ValueError("owner_memory_root_must_not_be_symlink")
        self.root = ensure_private_directory(requested)
        if self.root.is_symlink() or not self.root.is_dir():
            raise ValueError("owner_memory_root_unsafe")
        if os.name == "posix":
            self.root.chmod(0o700)
            info = self.root.stat()
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise ValueError("owner_memory_root_permissions_unsafe")
        self.consent = consent_store
        self.legacy_path = Path(legacy_path).expanduser() if legacy_path is not None else None
        self._keyring_module = keyring_module
        self._aesgcm_class = aesgcm_class
        # Transitional verifier for erasure; not a substitute for a complete erasure workflow.
        self._owner_fence_verifier = owner_fence_verifier
        if operation_coordinator is not None and not all(
            callable(getattr(operation_coordinator, name, None))
            for name in ("acquire", "protect", "release")
        ):
            raise TypeError("operation_coordinator must provide acquire(), protect() and release().")
        self.operation_coordinator = operation_coordinator
        # Tracks only this process's open handles; not a distributed fence.
        self._open_stores: dict[str, weakref.WeakSet] = {}

    @staticmethod
    def _validate_owner_id(owner_id: Any) -> str:
        if (not isinstance(owner_id, str) or not owner_id.strip()
                or len(owner_id) > 256
                or any(ord(char) < 32 or ord(char) == 127 for char in owner_id)):
            raise PermissionError("verified_authenticated_user_required")
        return owner_id

    @classmethod
    def _owner_id(cls, user: Any) -> str:
        return cls._validate_owner_id(getattr(user, "user_id", None))

    def _keyring(self):
        if self._keyring_module is not None:
            return self._keyring_module
        try:
            import keyring
            backend = keyring.get_keyring()
            module = type(backend).__module__
            priority = getattr(backend, "priority", 0)
            allowed = (
                "keyring.backends.Windows",
                "keyring.backends.macOS",
                "keyring.backends.SecretService",
                "keyring.backends.kwallet",
                "keyring.backends.libsecret",
            )
            if (not isinstance(priority, (int, float)) or priority <= 0
                    or not module.startswith(allowed)):
                raise RuntimeError("unsupported_os_credential_backend")
            return keyring
        except Exception as exc:
            raise RuntimeError("owner_memory_os_keyring_unavailable") from exc

    def _migrate_global_legacy_file(self, store: EncryptedMemoryStore) -> None:
        path = self.legacy_path
        if path is None or not path.exists():
            return
        if path.is_symlink():
            raise RuntimeError("owner_memory_global_legacy_file_unsafe")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RuntimeError("owner_memory_global_legacy_file_unsafe")
        if os.name == "posix":
            path.chmod(0o600)
        # A single-owner CLI profile may have a pre-owner-namespace memory file.
        # Migrate it only when its encrypted replacement is verified; otherwise
        # preserve the original file and fail closed on conflicting histories.
        with file_lock(path):
            legacy_entries = MemoryStore(path)._load()
            encrypted_entries = store.list()
            if encrypted_entries:
                if encrypted_entries != legacy_entries:
                    raise RuntimeError("owner_memory_global_legacy_encrypted_conflict")
            else:
                store._save(legacy_entries)
                if store.list() != legacy_entries:
                    raise RuntimeError("owner_memory_global_legacy_migration_verification_failed")
        path.unlink()

    def _store(self, owner_id: str) -> EncryptedMemoryStore:
        owner_id = self._validate_owner_id(owner_id)
        key = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
        namespace = self.root / key
        if namespace.is_symlink():
            raise RuntimeError("owner_memory_namespace_unsafe")
        ensure_private_directory(namespace)
        if namespace.is_symlink() or not namespace.is_dir():
            raise RuntimeError("owner_memory_namespace_unsafe")
        if os.name == "posix":
            namespace.chmod(0o700)
            info = namespace.stat()
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise RuntimeError("owner_memory_namespace_permissions_unsafe")

        encrypted_path = namespace / "memory.enc.json"
        legacy_path = namespace / "memory.json"
        for path, code in (
            (encrypted_path, "owner_memory_file_unsafe"),
            (legacy_path, "owner_memory_legacy_file_unsafe"),
        ):
            if path.is_symlink():
                raise RuntimeError(code)
            if path.exists():
                info = path.stat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise RuntimeError(code)
                if os.name == "posix":
                    path.chmod(0o600)

        encrypted_existed = encrypted_path.exists()
        store = EncryptedMemoryStore(
            encrypted_path,
            keyring_module=self._keyring(),
            aesgcm_class=self._aesgcm_class,
            keyring_account="owner-" + key,
        )
        self._open_stores.setdefault(owner_id, weakref.WeakSet()).add(store)
        if legacy_path.exists():
            # Coordinate with older Yuki processes using the same cross-process
            # lock. Keep plaintext intact unless the encrypted copy is verified.
            with file_lock(legacy_path):
                legacy = MemoryStore(legacy_path)
                legacy_entries = legacy._load()
                encrypted_entries = store.list()
                if encrypted_existed:
                    if encrypted_entries != legacy_entries:
                        raise RuntimeError("owner_memory_legacy_encrypted_conflict")
                else:
                    if encrypted_entries:
                        raise RuntimeError("owner_memory_legacy_encrypted_conflict")
                    store._save(legacy_entries)
                    if store.list() != legacy_entries:
                        raise RuntimeError("owner_memory_encryption_migration_verification_failed")
            legacy_path.unlink()
        self._migrate_global_legacy_file(store)
        return store

    def _run(self, owner_id: str, purpose: str, operation: Callable[[], Any]) -> Any:
        """Run a short memory operation inside its coordinator resource fence."""
        owner = self._validate_owner_id(owner_id)
        if self.operation_coordinator is None:
            return operation()
        lease = self.operation_coordinator.acquire(owner, purpose, ttl_seconds=300)
        try:
            with self.operation_coordinator.protect(lease):
                return operation()
        finally:
            self.operation_coordinator.release(lease)

    def status_for_owner(self, owner_id: str) -> bool:
        owner = self._validate_owner_id(owner_id)
        return self._run(owner, "memory.consent.read", lambda: bool(self.consent.is_enabled(owner)))

    def context_snapshot(self, owner_id: str, *, query: str, limit: int = 10) -> dict:
        """Read consent, matching entries and conflict metadata under one lease."""
        def snapshot() -> dict:
            if not bool(self.consent.is_enabled(owner_id)):
                return {"enabled": False, "entries": [], "conflicts": []}
            store = self._store(owner_id)
            entries = store.context_entries(query=query, limit=limit)
            find_conflicts = getattr(store, "contradiction_candidates", None)
            conflicts = find_conflicts(min_overlap=0.5, limit=100) if callable(find_conflicts) else []
            return {"enabled": True, "entries": entries, "conflicts": conflicts}
        return self._run(owner_id, "memory.context.snapshot", snapshot)

    def context_entries(self, owner_id: str, *, query: str, limit: int = 10) -> list[dict]:
        def read() -> list[dict]:
            if not bool(self.consent.is_enabled(owner_id)):
                return []
            return self._store(owner_id).context_entries(query=query, limit=limit)
        return self._run(owner_id, "memory.context.read", read)

    def store_for_owner(self, owner_id: str) -> OwnerMemoryStoreAdapter:
        """Return a lazy encrypted store facade for explicit owner actions."""
        owner = self._validate_owner_id(owner_id)
        return OwnerMemoryStoreAdapter(self, owner)

    def status(self, user: Any) -> dict[str, bool]:
        owner = self._owner_id(user)
        return self._run(owner, "memory.consent.read", lambda: {"enabled": bool(self.consent.is_enabled(owner))})

    def set_enabled(self, user: Any, enabled: bool) -> dict[str, bool]:
        """Change model-context consent only after a cross-worker context drain.

        The advisory transition lock serializes competing enable/disable calls.
        If persistence or reopening fails, the gate remains draining and later
        recovery must verify the stored consent before reopening it.
        """
        if type(enabled) is not bool:
            raise ValueError("memory_consent_must_be_boolean")
        owner = self._owner_id(user)
        coordinator = self.operation_coordinator
        required = (
            "context_transition_lock", "begin_context_drain",
            "wait_for_context_drain", "reopen_context_gate",
        )
        if coordinator is None or not all(
            callable(getattr(coordinator, name, None)) for name in required
        ):
            raise RuntimeError("owner_context_coordinator_unavailable")
        with coordinator.context_transition_lock(owner):
            drain = coordinator.begin_context_drain(owner)
            coordinator.wait_for_context_drain(drain, timeout_seconds=30.0)
            # Consent is persisted only after all prior-generation context
            # scopes have exited. Never reopen if this write fails.
            atomic_commit = getattr(coordinator, "commit_memory_context_transition", None)
            if callable(atomic_commit):
                # PostgreSQL consent and gate reopening commit in one transaction.
                atomic_commit(drain, enabled)
            else:
                # Compatibility path for test doubles and legacy local stores.
                self.consent.set_enabled(owner, enabled)
                if self.consent.is_enabled(owner) is not enabled:
                    raise RuntimeError("memory_consent_persistence_unverified")
                coordinator.reopen_context_gate(drain)
        return {"enabled": enabled}

    def recover_context_admission(self, user: Any, *, timeout_seconds: float = 30.0) -> dict[str, bool]:
        """Reconcile a previously interrupted consent transition.

        This does not infer or change consent. Under the same per-owner
        transition lock, it drains any remaining context leases, validates the
        persisted consent value, then reopens the current gate generation.
        Invalid/unreadable consent or any coordination failure leaves admission
        closed for operator investigation.
        """
        owner = self._owner_id(user)
        coordinator = self.operation_coordinator
        required = (
            "context_transition_lock", "begin_context_drain",
            "wait_for_context_drain", "reopen_context_gate",
        )
        if coordinator is None or not all(
            callable(getattr(coordinator, name, None)) for name in required
        ):
            raise RuntimeError("owner_context_coordinator_unavailable")
        if (not _finite_number(timeout_seconds)
                or not 1 <= timeout_seconds <= 3600):
            raise ValueError("timeout_seconds must be finite and between 1 and 3600")
        with coordinator.context_transition_lock(owner):
            drain = coordinator.begin_context_drain(owner)
            coordinator.wait_for_context_drain(
                drain, timeout_seconds=float(timeout_seconds),
            )
            enabled = self.consent.is_enabled(owner)
            if type(enabled) is not bool:
                raise RuntimeError("memory_consent_state_invalid")
            coordinator.reopen_context_gate(drain)
        return {"enabled": enabled}

    def remember(self, user: Any, text: str, *, category: str = "note") -> dict:
        # The caller must be an authenticated owner and the API requires an
        # explicit confirmation field. Saving a note does not enable model context.
        owner = self._owner_id(user)
        return self._run(owner, "memory.write", lambda: self._store(owner).add(text, category=category))

    def list(self, user: Any, *, limit: int = 50) -> list[dict]:
        owner_id = self._owner_id(user)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("memory_list_limit_invalid")
        # Listing is an explicit owner action, independent of model-context consent.
        return self._run(owner_id, "memory.read", lambda: self._store(owner_id).list(limit=limit))

    def correct(self, user: Any, memory_id: str, text: str, *, category: str | None = None, confidence: float | None = None) -> dict | None:
        """Correct an owner's encrypted memory while retaining its audit history."""
        owner = self._owner_id(user)
        return self._run(owner, "memory.correct", lambda: self._store(owner).update(
            memory_id, text, category=category, confidence=confidence,
        ))

    def forget(self, user: Any, memory_id: str) -> bool:
        # Deletion remains available after consent withdrawal.
        owner = self._owner_id(user)
        return self._run(owner, "memory.delete", lambda: self._store(owner).delete(memory_id))

    @contextmanager
    def context_use_scope(self, owner_id: str, *, ttl_seconds: float = 180.0,
                          renew_interval_seconds: float = 30.0):
        """Keep a durable context-use lease alive until downstream use finishes."""
        owner = self._validate_owner_id(owner_id)
        coordinator = self.operation_coordinator
        if coordinator is None or not callable(getattr(coordinator, "acquire_context_use", None)):
            raise RuntimeError("owner_context_coordinator_unavailable")
        if (not _finite_number(ttl_seconds)
                or not 1 <= ttl_seconds <= 3600):
            raise ValueError("ttl_seconds must be finite and between 1 and 3600 seconds")
        if (not _finite_number(renew_interval_seconds)
                or not 0.01 <= renew_interval_seconds < ttl_seconds):
            raise ValueError("renew_interval_seconds must be finite, positive and less than the lease TTL")
        lease = coordinator.acquire_context_use(owner, ttl_seconds=ttl_seconds)
        stop = threading.Event()
        lost = threading.Event()

        def renew():
            nonlocal lease
            while not stop.wait(float(renew_interval_seconds)):
                try:
                    lease = coordinator.renew_context_use(lease, ttl_seconds=ttl_seconds)
                except Exception:
                    lost.set()
                    return

        worker = threading.Thread(target=renew, name="yuki-memory-context-lease", daemon=True)
        try:
            worker.start()
        except Exception:
            coordinator.release_context_use(lease)
            raise
        try:
            yield lost
        finally:
            stop.set()
            if worker.is_alive():
                worker.join()
            coordinator.release_context_use(lease)

    def context_for_owner(self, owner_id: str) -> OwnerMemoryContextAdapter:
        owner = self._validate_owner_id(owner_id)
        return OwnerMemoryContextAdapter(self, owner)


    def delete_owner(self, owner_id: str) -> dict[str, int | bool]:
        """Erase owner memory using a pinned POSIX directory descriptor.

        The durable coordinator closes admission and drains prior-generation
        work before local key/file deletion. On POSIX, directory descriptors
        keep cleanup anchored to the opened owner namespace even if its path is
        renamed or replaced. This prevents path traversal outside that
        namespace; it is not protection against a hostile same-UID process
        mutating entries inside the pinned directory.
        """
        owner = self._validate_owner_id(owner_id)
        key = hashlib.sha256(owner.encode("utf-8")).hexdigest()
        namespace = self.root / key
        if os.name != "posix":
            # Do not fall back to pathname lstat/unlink on platforms where this
            # implementation has not established equivalent reparse-point
            # semantics. An absent namespace needs no filesystem cleanup.
            if namespace.exists() or namespace.is_symlink():
                raise RuntimeError("owner_memory_erasure_safe_directory_adapter_unavailable")
            root_fd = None
            namespace_fd = None
            children: list[str] = []
        else:
            flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
            try:
                root_fd = os.open(self.root, flags)
            except OSError as exc:
                raise RuntimeError("owner_memory_root_open_failed") from exc
            namespace_fd = None
            children = []
            try:
                root_info = os.fstat(root_fd)
                if (not stat.S_ISDIR(root_info.st_mode)
                        or root_info.st_uid != os.getuid()
                        or stat.S_IMODE(root_info.st_mode) & 0o077):
                    raise RuntimeError("owner_memory_root_permissions_unsafe")
                try:
                    namespace_fd = os.open(key, flags, dir_fd=root_fd)
                except FileNotFoundError:
                    namespace_fd = None
                except OSError as exc:
                    raise RuntimeError("owner_memory_namespace_open_failed") from exc
                if namespace_fd is not None:
                    namespace_info = os.fstat(namespace_fd)
                    if (not stat.S_ISDIR(namespace_info.st_mode)
                            or namespace_info.st_uid != os.getuid()
                            or stat.S_IMODE(namespace_info.st_mode) & 0o077):
                        raise RuntimeError("owner_memory_namespace_permissions_unsafe")
                    try:
                        children = os.listdir(namespace_fd)
                    except OSError as exc:
                        raise RuntimeError("owner_memory_namespace_unreadable") from exc
                    allowed = {"memory.enc.json", "memory.json"}
                    if any(name not in allowed for name in children):
                        raise RuntimeError("owner_memory_namespace_contains_unmanaged_files")
                    for name in children:
                        try:
                            child_info = os.stat(name, dir_fd=namespace_fd, follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        if not stat.S_ISREG(child_info.st_mode) or child_info.st_nlink != 1:
                            raise RuntimeError("owner_memory_file_unsafe")
            except Exception:
                if namespace_fd is not None:
                    os.close(namespace_fd)
                os.close(root_fd)
                raise

        try:
            # A one-time Boolean verifier is not a durable fence. The shared
            # coordinator closes admission, drains leases, and persists the
            # erased tombstone before touching local memory bytes.
            coordinator = self.operation_coordinator
            required = ("begin_fence", "wait_for_drain", "mark_erased")
            if coordinator is None or not all(
                callable(getattr(coordinator, name, None)) for name in required
            ):
                raise PermissionError("owner_memory_erasure_durable_coordinator_unavailable")
            try:
                fence = coordinator.begin_fence(owner)
                if getattr(fence, "status", None) == "fencing":
                    coordinator.wait_for_drain(fence, timeout_seconds=30.0)
                    fence = coordinator.mark_erased(fence)
                if getattr(fence, "status", None) != "erased":
                    raise PermissionError("owner_memory_erasure_fence_not_committed")
            except Exception as exc:
                if isinstance(exc, PermissionError):
                    raise
                raise PermissionError("owner_memory_erasure_fence_failed") from exc

            # Invalidate cached handles before destroying the OS-held key.
            for open_store in tuple(self._open_stores.get(owner, ())):
                open_store.invalidate()
            self._open_stores.pop(owner, None)

            delete_consent = getattr(self.consent, "delete_owner", None)
            if callable(delete_consent):
                delete_consent(owner)
            else:
                self.consent.set_enabled(owner, False)

            keyring = self._keyring()
            account = "owner-" + key
            try:
                if keyring.get_password(_MEMORY_KEYRING_SERVICE, account) is not None:
                    keyring.delete_password(_MEMORY_KEYRING_SERVICE, account)
                    if keyring.get_password(_MEMORY_KEYRING_SERVICE, account) is not None:
                        raise RuntimeError("owner_memory_key_deletion_unverified")
            except Exception as exc:
                raise RuntimeError("owner_memory_key_deletion_failed") from exc

            deleted_files = 0
            if namespace_fd is not None:
                for name in children:
                    try:
                        child_info = os.stat(name, dir_fd=namespace_fd, follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    if not stat.S_ISREG(child_info.st_mode) or child_info.st_nlink != 1:
                        raise RuntimeError("owner_memory_file_unsafe")
                    # unlinkat semantics: never follows a replacement symlink
                    # and can only remove this name inside the pinned directory.
                    os.unlink(name, dir_fd=namespace_fd)
                    deleted_files += 1

            namespace_removed = namespace_fd is None
            if namespace_fd is not None:
                # Remove the namespace only if the root entry still identifies
                # the directory we pinned. rmdir is constrained to root_fd.
                pinned = os.fstat(namespace_fd)
                try:
                    current = os.stat(key, dir_fd=root_fd, follow_symlinks=False)
                except FileNotFoundError:
                    namespace_removed = True
                else:
                    if (stat.S_ISDIR(current.st_mode)
                            and current.st_dev == pinned.st_dev
                            and current.st_ino == pinned.st_ino):
                        try:
                            os.rmdir(key, dir_fd=root_fd)
                            namespace_removed = True
                        except OSError as exc:
                            raise RuntimeError("owner_memory_namespace_not_empty") from exc

            return {
                "consent_disabled": True,
                "key_deleted_or_absent": True,
                "files_unlinked": deleted_files,
                "namespace_removed": namespace_removed,
            }
        finally:
            if namespace_fd is not None:
                os.close(namespace_fd)
            if root_fd is not None:
                os.close(root_fd)

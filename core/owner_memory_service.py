"""Authenticated encrypted owner CRUD with consent-gated model context.

Owner identifiers are hashed before becoming path or keyring account names.
Memory uses AES-GCM with keys held in a supported OS credential store; there
is deliberately no plaintext fallback.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from companion.memory import MemoryContextAdapter, MemoryStore
from companion.secure_memory import EncryptedMemoryStore, _SERVICE as _MEMORY_KEYRING_SERVICE
from core.json_file_store import atomic_write_json, file_lock
from core.portable_paths import ensure_private_directory
from core.semantic_memory import rank_semantic_memories


# Keep per-turn embedding work bounded until a measured batch-embedding backend
# and retrieval-latency budget are selected.
_SEMANTIC_CANDIDATE_LIMIT = 128


class OwnerMemoryStoreAdapter:
    """Lazy owner-bound memory facade for explicit CLI note operations."""

    def __init__(self, service: "OwnerMemoryService", owner_id: str):
        self._service = service
        self._owner_id = service._validate_owner_id(owner_id)

    def add(self, text: str, *, category: str = "note") -> dict:
        with self._service._owner_lock(self._owner_id):
            with self._service._owner_work_guard(self._owner_id):
                self._service._assert_not_erased(self._owner_id)
                return self._service._store(self._owner_id).add(text, category=category)

    def list(self, limit: int = 50) -> list[dict]:
        with self._service._owner_lock(self._owner_id):
            with self._service._owner_work_guard(self._owner_id):
                self._service._assert_not_erased(self._owner_id)
                return self._service._store(self._owner_id).list(limit=limit)

    def delete(self, memory_id: str) -> bool:
        with self._service._owner_lock(self._owner_id):
            with self._service._owner_work_guard(self._owner_id):
                self._service._assert_not_erased(self._owner_id)
                return self._service._store(self._owner_id).delete(memory_id)

    def clear(self) -> int:
        with self._service._owner_lock(self._owner_id):
            with self._service._owner_work_guard(self._owner_id):
                self._service._assert_not_erased(self._owner_id)
                return self._service._store(self._owner_id).clear()

    def context_entries(self, *, query: str, limit: int = 10) -> list[dict]:
        # Keep the cross-process owner lock through local embedding, but release
        # the SQLite owner-work transaction before invoking an inference backend.
        with self._service._owner_lock(self._owner_id):
            with self._service._owner_work_guard(self._owner_id):
                self._service._assert_not_erased(self._owner_id)
                if not self._service.consent.is_enabled(self._owner_id):
                    return []
                store = self._service._store(self._owner_id)
                lexical = store.context_entries(query=query, limit=limit)
                provider_factory = self._service.semantic_embedder_for_owner
                if provider_factory is None:
                    return lexical
                candidates = store.semantic_candidates(limit=_SEMANTIC_CANDIDATE_LIMIT)
            try:
                embedder = provider_factory(self._owner_id)
                if embedder is None:
                    return lexical
                lexical_scores = {
                    item["id"]: float(len(lexical) - position)
                    for position, item in enumerate(lexical)
                    if isinstance(item.get("id"), str)
                }
                return rank_semantic_memories(
                    query, candidates, embedder=embedder,
                    lexical_scores=lexical_scores, limit=limit,
                )
            except Exception:
                # Semantic ranking is optional; preserve consented lexical
                # results if the local embedding provider is unavailable.
                return lexical


class OwnerMemoryContextAdapter:
    """Re-check consent and erasure tombstones for every model-context read."""

    def __init__(self, service: "OwnerMemoryService", owner_id: str):
        self._service = service
        self._owner_id = service._validate_owner_id(owner_id)
        self.context_enabled = (
            not service._is_erased(self._owner_id)
            and bool(service.consent.is_enabled(self._owner_id))
        )

    def context_entries(self, *, query: str, limit: int = 10) -> list[dict]:
        # Hold the cross-process owner lock through local embedding so erasure
        # cannot remove the encrypted namespace mid-read. Keep the SQLite fence
        # transaction short: never run model inference inside a DB write guard.
        with self._service._owner_lock(self._owner_id):
            with self._service._owner_work_guard(self._owner_id):
                if self._service._is_erased(self._owner_id):
                    return []
                if not self._service.consent.is_enabled(self._owner_id):
                    return []
                store = self._service._store(self._owner_id)
                lexical = store.context_entries(query=query, limit=limit)
                provider_factory = self._service.semantic_embedder_for_owner
                if provider_factory is None:
                    return lexical
                candidates = store.semantic_candidates(limit=_SEMANTIC_CANDIDATE_LIMIT)
            try:
                provider = provider_factory(self._owner_id)
                if provider is None:
                    return lexical
                lexical_scores = {
                    item["id"]: float(len(lexical) - position)
                    for position, item in enumerate(lexical)
                    if isinstance(item.get("id"), str)
                }
                return rank_semantic_memories(
                    query, candidates, embedder=provider,
                    lexical_scores=lexical_scores, limit=limit,
                )
            except Exception:
                # Optional semantic reranking must never remove valid
                # consented lexical context when the local model is unavailable.
                return lexical


class OwnerMemoryService:
    """Expose CRUD and model context over isolated encrypted owner memory files."""

    def __init__(
        self, root: str | Path, consent_store: Any, *,
        keyring_module: Any | None = None, aesgcm_class: Any | None = None,
        legacy_path: str | Path | None = None,
        work_fence_store: Any | None = None,
        semantic_embedder_for_owner: Any | None = None,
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
        if work_fence_store is not None and not callable(
            getattr(work_fence_store, "is_owner_work_fenced", None)
        ):
            raise TypeError("work_fence_store must verify durable owner work fences.")
        self.work_fence_store = work_fence_store
        if semantic_embedder_for_owner is not None and not callable(semantic_embedder_for_owner):
            raise TypeError("semantic_embedder_for_owner_must_be_callable")
        self.semantic_embedder_for_owner = semantic_embedder_for_owner

    def _owner_work_guard(self, owner_id: str):
        """Serialize memory operations with the canonical durable owner fence."""
        store = self.work_fence_store
        if store is None:
            return nullcontext()
        guard = getattr(store, "owner_work_write_guard", None)
        if not callable(guard):
            raise RuntimeError("owner_memory_work_fence_guard_unavailable")
        return guard(owner_id=self._validate_owner_id(owner_id))

    def _owner_key(self, owner_id: str) -> str:
        owner = self._validate_owner_id(owner_id)
        return hashlib.sha256(owner.encode("utf-8")).hexdigest()

    def _tombstone_path(self, owner_id: str) -> Path:
        return self.root / (self._owner_key(owner_id) + ".erased.json")

    def _owner_lock(self, owner_id: str):
        # Keep the lock outside the removable namespace so it survives deletion.
        return file_lock(self.root / (self._owner_key(owner_id) + ".owner"))

    def _is_erased(self, owner_id: str) -> bool:
        path = self._tombstone_path(owner_id)
        if path.is_symlink():
            raise RuntimeError("owner_memory_erasure_tombstone_unsafe")
        if not path.exists():
            return False
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("owner_memory_erasure_tombstone_unreadable") from exc
        if not isinstance(raw, dict) or raw.get("owner_key") != self._owner_key(owner_id):
            raise RuntimeError("owner_memory_erasure_tombstone_invalid")
        request_id = raw.get("request_id")
        if not isinstance(request_id, str) or not request_id:
            raise RuntimeError("owner_memory_erasure_tombstone_invalid")
        return True

    def _assert_not_erased(self, owner_id: str) -> None:
        if self._is_erased(owner_id):
            raise PermissionError("owner_memory_erased")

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
        if (not isinstance(owner_id, str) or not owner_id.strip()
                or len(owner_id) > 256):
            raise PermissionError("verified_authenticated_user_required")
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

    def store_for_owner(self, owner_id: str) -> OwnerMemoryStoreAdapter:
        """Return a lazy encrypted store facade for explicit owner actions."""
        owner = self._validate_owner_id(owner_id)
        return OwnerMemoryStoreAdapter(self, owner)

    def status(self, user: Any) -> dict[str, bool]:
        owner = self._owner_id(user)
        with self._owner_lock(owner):
            with self._owner_work_guard(owner):
                return {"enabled": False if self._is_erased(owner) else bool(self.consent.is_enabled(owner))}

    def set_enabled(self, user: Any, enabled: bool) -> dict[str, bool]:
        if type(enabled) is not bool:
            raise ValueError("memory_consent_must_be_boolean")
        owner = self._owner_id(user)
        with self._owner_lock(owner):
            with self._owner_work_guard(owner):
                self._assert_not_erased(owner)
                self.consent.set_enabled(owner, enabled)
        return {"enabled": enabled}

    def remember(self, user: Any, text: str, *, category: str = "note") -> dict:
        # The caller must be an authenticated owner and the API requires an
        # explicit confirmation field. Saving a note does not enable model context.
        return self.store_for_owner(self._owner_id(user)).add(text, category=category)

    def list(self, user: Any, *, limit: int = 50) -> list[dict]:
        owner_id = self._owner_id(user)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("memory_list_limit_invalid")
        # Listing is an explicit owner action, independent of model-context consent.
        return self.store_for_owner(owner_id).list(limit=limit)

    def forget(self, user: Any, memory_id: str) -> bool:
        # Deletion remains available after consent withdrawal.
        return self.store_for_owner(self._owner_id(user)).delete(memory_id)

    def context_for_owner(self, owner_id: str) -> OwnerMemoryContextAdapter:
        return OwnerMemoryContextAdapter(self, self._validate_owner_id(owner_id))


    def delete_owner(self, owner_id: str, *, request_id: str) -> dict[str, int | bool | str]:
        """Erase owner memory using a pinned POSIX namespace descriptor.

        The durable shared-work fence and tombstone remain authoritative. On
        POSIX, file enumeration and unlink operations are relative to an
        already-open directory descriptor, so replacing the namespace path
        cannot redirect cleanup into an attacker-selected directory. Windows
        cleanup fails closed until an equivalent reparse-point-safe adapter is
        available.
        """
        owner = self._validate_owner_id(owner_id)
        if (not isinstance(request_id, str) or not request_id.strip()
                or len(request_id.strip()) > 100):
            raise ValueError("memory_erasure_request_id_invalid")
        request = request_id.strip()
        key = self._owner_key(owner)
        namespace = self.root / key
        tombstone = self._tombstone_path(owner)

        with self._owner_lock(owner):
            if tombstone.is_symlink():
                raise RuntimeError("owner_memory_erasure_tombstone_unsafe")

            root_fd = None
            namespace_fd = None
            children: list[str] = []
            if os.name == "posix":
                flags = (
                    os.O_RDONLY
                    | getattr(os, "O_DIRECTORY", 0)
                    | getattr(os, "O_NOFOLLOW", 0)
                    | getattr(os, "O_CLOEXEC", 0)
                )
                try:
                    root_fd = os.open(self.root, flags)
                    root_info = os.fstat(root_fd)
                    if (not stat.S_ISDIR(root_info.st_mode)
                            or root_info.st_uid != os.getuid()
                            or stat.S_IMODE(root_info.st_mode) & 0o077):
                        raise RuntimeError("owner_memory_root_permissions_unsafe")
                    try:
                        namespace_fd = os.open(key, flags, dir_fd=root_fd)
                    except FileNotFoundError:
                        namespace_fd = None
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
                        allowed = {
                            "memory.enc.json", "memory.json",
                            "memory.enc.json.lock", "memory.json.lock",
                        }
                        if any(name not in allowed for name in children):
                            raise RuntimeError("owner_memory_namespace_contains_unmanaged_files")
                        for name in children:
                            try:
                                info = os.stat(name, dir_fd=namespace_fd, follow_symlinks=False)
                            except FileNotFoundError:
                                continue
                            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                                raise RuntimeError("owner_memory_file_unsafe")
                except Exception:
                    if namespace_fd is not None:
                        os.close(namespace_fd)
                        namespace_fd = None
                    if root_fd is not None:
                        os.close(root_fd)
                        root_fd = None
                    raise
            elif namespace.exists() or namespace.is_symlink():
                raise RuntimeError("owner_memory_erasure_safe_directory_adapter_unavailable")

            try:
                verifier = self.work_fence_store
                if verifier is None:
                    raise PermissionError("owner_memory_erasure_work_fence_verifier_unavailable")
                try:
                    fenced = verifier.is_owner_work_fenced(owner_id=owner, request_id=request)
                except Exception:
                    raise PermissionError(
                        "owner_memory_erasure_matching_work_fence_required"
                    ) from None
                if fenced is not True:
                    raise PermissionError("owner_memory_erasure_matching_work_fence_required")

                if tombstone.exists():
                    try:
                        existing = json.loads(tombstone.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError) as exc:
                        raise RuntimeError("owner_memory_erasure_tombstone_unreadable") from exc
                    if not isinstance(existing, dict) or existing.get("request_id") != request:
                        raise RuntimeError("owner_memory_erasure_request_conflict")
                    if existing.get("owner_key") != key:
                        raise RuntimeError("owner_memory_erasure_tombstone_invalid")
                else:
                    atomic_write_json(tombstone, {
                        "owner_key": key, "request_id": request,
                        "status": "erasure_in_progress",
                    })

                # The durable tombstone blocks service-mediated writes/reads
                # before the owner key or any memory bytes are destroyed.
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
                namespace_removed = namespace_fd is None
                if namespace_fd is not None:
                    for name in children:
                        try:
                            info = os.stat(name, dir_fd=namespace_fd, follow_symlinks=False)
                        except FileNotFoundError:
                            continue
                        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                            raise RuntimeError("owner_memory_file_unsafe")
                        # unlinkat semantics: a replacement symlink is unlinked
                        # as a link and is never followed to its target.
                        os.unlink(name, dir_fd=namespace_fd)
                        deleted_files += 1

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
                        else:
                            # A renamed/replaced namespace is not ours to remove.
                            namespace_removed = False

                atomic_write_json(tombstone, {
                    "owner_key": key, "request_id": request, "status": "erased",
                })
                return {
                    "consent_disabled": True,
                    "key_deleted_or_absent": True,
                    "files_unlinked": deleted_files,
                    "namespace_removed": namespace_removed,
                    "tombstone_persisted": self._is_erased(owner),
                    "evidence_ref": "owner-memory-erasure:" + request,
                }
            finally:
                if namespace_fd is not None:
                    os.close(namespace_fd)
                if root_fd is not None:
                    os.close(root_fd)


Owner identifiers are hashed before becoming path or keyring account names.
Memory uses AES-GCM with keys held in a supported OS credential store; there
is deliberately no plaintext fallback.
"""
from __future__ import annotations

import hashlib
import json
import os
import stat
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from companion.memory import MemoryContextAdapter, MemoryStore
from companion.secure_memory import EncryptedMemoryStore, _SERVICE as _MEMORY_KEYRING_SERVICE
from core.json_file_store import atomic_write_json, file_lock
from core.portable_paths import ensure_private_directory
from core.semantic_memory import rank_semantic_memories


# Keep per-turn embedding work bounded until a measured batch-embedding backend
# and retrieval-latency budget are selected.
_SEMANTIC_CANDIDATE_LIMIT = 128


class OwnerMemoryStoreAdapter:
    """Lazy owner-bound memory facade for explicit CLI note operations."""

    def __init__(self, service: "OwnerMemoryService", owner_id: str):
        self._service = service
        self._owner_id = service._validate_owner_id(owner_id)

    def add(self, text: str, *, category: str = "note") -> dict:
        with self._service._owner_lock(self._owner_id):
            with self._service._owner_work_guard(self._owner_id):
                self._service._assert_not_erased(self._owner_id)
                return self._service._store(self._owner_id).add(text, category=category)

    def list(self, limit: int = 50) -> list[dict]:
        with self._service._owner_lock(self._owner_id):
            with self._service._owner_work_guard(self._owner_id):
                self._service._assert_not_erased(self._owner_id)
                return self._service._store(self._owner_id).list(limit=limit)

    def delete(self, memory_id: str) -> bool:
        with self._service._owner_lock(self._owner_id):
            with self._service._owner_work_guard(self._owner_id):
                self._service._assert_not_erased(self._owner_id)
                return self._service._store(self._owner_id).delete(memory_id)

    def clear(self) -> int:
        with self._service._owner_lock(self._owner_id):
            with self._service._owner_work_guard(self._owner_id):
                self._service._assert_not_erased(self._owner_id)
                return self._service._store(self._owner_id).clear()

    def context_entries(self, *, query: str, limit: int = 10) -> list[dict]:
        # Keep the cross-process owner lock through local embedding, but release
        # the SQLite owner-work transaction before invoking an inference backend.
        with self._service._owner_lock(self._owner_id):
            with self._service._owner_work_guard(self._owner_id):
                self._service._assert_not_erased(self._owner_id)
                if not self._service.consent.is_enabled(self._owner_id):
                    return []
                store = self._service._store(self._owner_id)
                lexical = store.context_entries(query=query, limit=limit)
                provider_factory = self._service.semantic_embedder_for_owner
                if provider_factory is None:
                    return lexical
                candidates = store.semantic_candidates(limit=_SEMANTIC_CANDIDATE_LIMIT)
            try:
                embedder = provider_factory(self._owner_id)
                if embedder is None:
                    return lexical
                lexical_scores = {
                    item["id"]: float(len(lexical) - position)
                    for position, item in enumerate(lexical)
                    if isinstance(item.get("id"), str)
                }
                return rank_semantic_memories(
                    query, candidates, embedder=embedder,
                    lexical_scores=lexical_scores, limit=limit,
                )
            except Exception:
                # Semantic ranking is optional; preserve consented lexical
                # results if the local embedding provider is unavailable.
                return lexical


class OwnerMemoryContextAdapter:
    """Re-check consent and erasure tombstones for every model-context read."""

    def __init__(self, service: "OwnerMemoryService", owner_id: str):
        self._service = service
        self._owner_id = service._validate_owner_id(owner_id)
        self.context_enabled = (
            not service._is_erased(self._owner_id)
            and bool(service.consent.is_enabled(self._owner_id))
        )

    def context_entries(self, *, query: str, limit: int = 10) -> list[dict]:
        # Hold the cross-process owner lock through local embedding so erasure
        # cannot remove the encrypted namespace mid-read. Keep the SQLite fence
        # transaction short: never run model inference inside a DB write guard.
        with self._service._owner_lock(self._owner_id):
            with self._service._owner_work_guard(self._owner_id):
                if self._service._is_erased(self._owner_id):
                    return []
                if not self._service.consent.is_enabled(self._owner_id):
                    return []
                store = self._service._store(self._owner_id)
                lexical = store.context_entries(query=query, limit=limit)
                provider_factory = self._service.semantic_embedder_for_owner
                if provider_factory is None:
                    return lexical
                candidates = store.semantic_candidates(limit=_SEMANTIC_CANDIDATE_LIMIT)
            try:
                provider = provider_factory(self._owner_id)
                if provider is None:
                    return lexical
                lexical_scores = {
                    item["id"]: float(len(lexical) - position)
                    for position, item in enumerate(lexical)
                    if isinstance(item.get("id"), str)
                }
                return rank_semantic_memories(
                    query, candidates, embedder=provider,
                    lexical_scores=lexical_scores, limit=limit,
                )
            except Exception:
                # Optional semantic reranking must never remove valid
                # consented lexical context when the local model is unavailable.
                return lexical


class OwnerMemoryService:
    """Expose CRUD and model context over isolated encrypted owner memory files."""

    def __init__(
        self, root: str | Path, consent_store: Any, *,
        keyring_module: Any | None = None, aesgcm_class: Any | None = None,
        legacy_path: str | Path | None = None,
        work_fence_store: Any | None = None,
        semantic_embedder_for_owner: Any | None = None,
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
        if work_fence_store is not None and not callable(
            getattr(work_fence_store, "is_owner_work_fenced", None)
        ):
            raise TypeError("work_fence_store must verify durable owner work fences.")
        self.work_fence_store = work_fence_store
        if semantic_embedder_for_owner is not None and not callable(semantic_embedder_for_owner):
            raise TypeError("semantic_embedder_for_owner_must_be_callable")
        self.semantic_embedder_for_owner = semantic_embedder_for_owner

    def _owner_work_guard(self, owner_id: str):
        """Serialize memory operations with the canonical durable owner fence."""
        store = self.work_fence_store
        if store is None:
            return nullcontext()
        guard = getattr(store, "owner_work_write_guard", None)
        if not callable(guard):
            raise RuntimeError("owner_memory_work_fence_guard_unavailable")
        return guard(owner_id=self._validate_owner_id(owner_id))

    def _owner_key(self, owner_id: str) -> str:
        owner = self._validate_owner_id(owner_id)
        return hashlib.sha256(owner.encode("utf-8")).hexdigest()

    def _tombstone_path(self, owner_id: str) -> Path:
        return self.root / (self._owner_key(owner_id) + ".erased.json")

    def _owner_lock(self, owner_id: str):
        # Keep the lock outside the removable namespace so it survives deletion.
        return file_lock(self.root / (self._owner_key(owner_id) + ".owner"))

    def _is_erased(self, owner_id: str) -> bool:
        path = self._tombstone_path(owner_id)
        if path.is_symlink():
            raise RuntimeError("owner_memory_erasure_tombstone_unsafe")
        if not path.exists():
            return False
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("owner_memory_erasure_tombstone_unreadable") from exc
        if not isinstance(raw, dict) or raw.get("owner_key") != self._owner_key(owner_id):
            raise RuntimeError("owner_memory_erasure_tombstone_invalid")
        request_id = raw.get("request_id")
        if not isinstance(request_id, str) or not request_id:
            raise RuntimeError("owner_memory_erasure_tombstone_invalid")
        return True

    def _assert_not_erased(self, owner_id: str) -> None:
        if self._is_erased(owner_id):
            raise PermissionError("owner_memory_erased")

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
        if (not isinstance(owner_id, str) or not owner_id.strip()
                or len(owner_id) > 256):
            raise PermissionError("verified_authenticated_user_required")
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

    def store_for_owner(self, owner_id: str) -> OwnerMemoryStoreAdapter:
        """Return a lazy encrypted store facade for explicit owner actions."""
        owner = self._validate_owner_id(owner_id)
        return OwnerMemoryStoreAdapter(self, owner)

    def status(self, user: Any) -> dict[str, bool]:
        owner = self._owner_id(user)
        with self._owner_lock(owner):
            with self._owner_work_guard(owner):
                return {"enabled": False if self._is_erased(owner) else bool(self.consent.is_enabled(owner))}

    def set_enabled(self, user: Any, enabled: bool) -> dict[str, bool]:
        if type(enabled) is not bool:
            raise ValueError("memory_consent_must_be_boolean")
        owner = self._owner_id(user)
        with self._owner_lock(owner):
            with self._owner_work_guard(owner):
                self._assert_not_erased(owner)
                self.consent.set_enabled(owner, enabled)
        return {"enabled": enabled}

    def remember(self, user: Any, text: str, *, category: str = "note") -> dict:
        # The caller must be an authenticated owner and the API requires an
        # explicit confirmation field. Saving a note does not enable model context.
        return self.store_for_owner(self._owner_id(user)).add(text, category=category)

    def list(self, user: Any, *, limit: int = 50) -> list[dict]:
        owner_id = self._owner_id(user)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("memory_list_limit_invalid")
        # Listing is an explicit owner action, independent of model-context consent.
        return self.store_for_owner(owner_id).list(limit=limit)

    def forget(self, user: Any, memory_id: str) -> bool:
        # Deletion remains available after consent withdrawal.
        return self.store_for_owner(self._owner_id(user)).delete(memory_id)

    def context_for_owner(self, owner_id: str) -> OwnerMemoryContextAdapter:
        return OwnerMemoryContextAdapter(self, self._validate_owner_id(owner_id))


    def delete_owner(self, owner_id: str, *, request_id: str) -> dict[str, int | bool | str]:
        """Erase local owner memory only after verifying the configured durable work fence.

        A caller-supplied Boolean is deliberately not accepted as proof. The
        verifier must be injected by trusted composition and match this request.
        A durable tombstone prevents stale processes from recreating memory.
        """
        owner = self._validate_owner_id(owner_id)
        if (not isinstance(request_id, str) or not request_id.strip()
                or len(request_id.strip()) > 100):
            raise ValueError("memory_erasure_request_id_invalid")
        request = request_id.strip()
        verifier = self.work_fence_store
        if verifier is None:
            raise PermissionError("owner_memory_erasure_work_fence_verifier_unavailable")
        with self._owner_lock(owner):
            try:
                fenced = verifier.is_owner_work_fenced(owner_id=owner, request_id=request)
            except TypeError:
                raise PermissionError("owner_memory_erasure_matching_work_fence_required")
            if fenced is not True:
                raise PermissionError("owner_memory_erasure_matching_work_fence_required")

            key = self._owner_key(owner)
            namespace = self.root / key
            tombstone = self._tombstone_path(owner)
            if tombstone.is_symlink():
                raise RuntimeError("owner_memory_erasure_tombstone_unsafe")

            # Re-preflight on every retry. Never let an existing tombstone
            # turn a later, unknown file into an implicitly deletable artifact.
            children = []
            if namespace.is_symlink():
                raise RuntimeError("owner_memory_namespace_unsafe")
            if namespace.exists():
                if not namespace.is_dir():
                    raise RuntimeError("owner_memory_namespace_unsafe")
                info = namespace.stat()
                if os.name == "posix" and (
                    info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077
                ):
                    raise RuntimeError("owner_memory_namespace_permissions_unsafe")
                try:
                    children = list(namespace.iterdir())
                except OSError as exc:
                    raise RuntimeError("owner_memory_namespace_unreadable") from exc
                allowed = {"memory.enc.json", "memory.json", "memory.enc.json.lock", "memory.json.lock"}
                if any(child.name not in allowed for child in children):
                    raise RuntimeError("owner_memory_namespace_contains_unmanaged_files")
                for child in children:
                    child_info = child.lstat()
                    if not stat.S_ISREG(child_info.st_mode) or child_info.st_nlink != 1:
                        raise RuntimeError("owner_memory_file_unsafe")

            if tombstone.exists():
                try:
                    existing = json.loads(tombstone.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError) as exc:
                    raise RuntimeError("owner_memory_erasure_tombstone_unreadable") from exc
                if not isinstance(existing, dict) or existing.get("request_id") != request:
                    raise RuntimeError("owner_memory_erasure_request_conflict")
            else:
                atomic_write_json(tombstone, {
                    "owner_key": key, "request_id": request,
                    "status": "erasure_in_progress",
                })
            # The tombstone is now durable: no service-mediated writer/context
            # read can recreate or consume memory, including after a crash.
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
            if namespace.exists():
                for child in list(namespace.iterdir()):
                    child_info = child.lstat()
                    if not stat.S_ISREG(child_info.st_mode) or child_info.st_nlink != 1:
                        raise RuntimeError("owner_memory_file_unsafe")
                    child.unlink()
                    deleted_files += 1
                namespace.rmdir()
            atomic_write_json(tombstone, {
                "owner_key": key, "request_id": request, "status": "erased",
            })
            return {
                "consent_disabled": True,
                "key_deleted_or_absent": True,
                "files_unlinked": deleted_files,
                "namespace_removed": not namespace.exists(),
                "tombstone_persisted": self._is_erased(owner),
                "evidence_ref": "owner-memory-erasure:" + request,
            }

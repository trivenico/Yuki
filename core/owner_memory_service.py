"""Authenticated owner-scoped memory operations for the conversation API.

The API must pass a verified AuthenticatedUser. Consent is separate from
conversation storage, and all saved memory remains untrusted reference data.
"""
from __future__ import annotations

import hashlib
import math
import os
import stat
from pathlib import Path
from contextlib import contextmanager, nullcontext
from typing import Any, Callable, Sequence

from companion.memory import MemoryConsentStore, MemoryStore
from core.portable_paths import ensure_private_directory
from core.json_file_store import file_lock
from core.owner_erasure_fence import OwnerErasureFence


class OwnerMemoryService:
    """Expose explicit CRUD operations over the existing per-owner memory store."""

    def __init__(
        self, root: str | Path, consent_store: MemoryConsentStore, *,
        store_factory: Callable[[Path, str], MemoryStore] | None = None,
        embedding_provider: Callable[[str], Sequence[float]] | None = None,
        erasure_fence: OwnerErasureFence | None = None,
    ):
        if not isinstance(consent_store, MemoryConsentStore):
            raise TypeError("consent_store must be a MemoryConsentStore.")
        requested = Path(root).expanduser()
        if requested.is_symlink():
            raise ValueError("owner_memory_root_must_not_be_symlink")
        # Keep construction side-effect free. In particular, a disabled
        # memory context must not create its storage directory or require a
        # keyring. The directory is created only when an enabled operation
        # actually opens an owner store.
        self.root = requested
        if self.root.exists():
            self._assert_private_directory(self.root, "owner_memory_root_unsafe")
        if store_factory is not None and not callable(store_factory):
            raise TypeError("store_factory must be callable")
        if embedding_provider is not None and not callable(embedding_provider):
            raise TypeError("embedding_provider must be callable or None")
        self.consent = consent_store
        self._store_factory = store_factory
        self._embedding_provider = embedding_provider
        if erasure_fence is not None and not all(
            callable(getattr(erasure_fence, name, None))
            for name in ("owner_read_guard", "owner_write_guard", "owner_cleanup_guard")
        ):
            raise TypeError("erasure_fence must provide owner read, write and cleanup guards")
        self._erasure_fence = erasure_fence

    @staticmethod
    def _assert_private_directory(path: Path, error_code: str) -> None:
        if path.is_symlink() or not path.is_dir():
            raise RuntimeError(error_code)
        if os.name == "posix":
            info = path.stat()
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise RuntimeError(error_code)

    @staticmethod
    def _user_id(user: Any) -> str:
        user_id = getattr(user, "user_id", None)
        if (not isinstance(user_id, str) or not user_id.strip()
                or user_id != user_id.strip() or len(user_id) > 256
                or any(ord(char) < 32 or ord(char) == 127 for char in user_id)):
            raise PermissionError("verified_authenticated_user_required")
        return user_id

    def _store(self, user: Any) -> MemoryStore:
        user_id = self._user_id(user)
        # Lazy root creation preserves the no-storage-side-effects contract
        # while retaining the same private-directory checks before any data
        # is read or written.
        self.root = ensure_private_directory(self.root)
        self._assert_private_directory(self.root, "owner_memory_root_unsafe")
        key = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
        namespace = self.root / key
        if namespace.is_symlink():
            raise RuntimeError("owner_memory_namespace_unsafe")
        namespace = ensure_private_directory(namespace)
        self._assert_private_directory(namespace, "owner_memory_namespace_unsafe")
        if namespace.parent != self.root:
            raise RuntimeError("owner_memory_namespace_unsafe")
        database = namespace / ("memory.enc.json" if self._store_factory is not None else "memory.json")
        if database.is_symlink():
            raise RuntimeError("owner_memory_file_unsafe")
        if database.exists():
            info = database.stat()
            if not database.is_file() or info.st_nlink != 1:
                raise RuntimeError("owner_memory_file_unsafe")
            if os.name == "posix":
                if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                    raise RuntimeError("owner_memory_file_permissions_unsafe")
        store = self._store_factory(database, user_id) if self._store_factory is not None else MemoryStore(database)
        if not isinstance(store, MemoryStore):
            raise TypeError("owner memory store factory must return a MemoryStore")
        return store

    def _owner_guard(self, owner_id: str, operation: str):
        if self._erasure_fence is None:
            return nullcontext()
        if operation not in {"read", "write", "cleanup"}:
            raise ValueError("invalid_owner_memory_guard_operation")
        return getattr(self._erasure_fence, f"owner_{operation}_guard")(owner_id=owner_id)

    def _lifecycle_lock_path(self, owner_id: str) -> Path:
        """Return a stable owner lock outside the lazily-created memory namespace.

        Consent revocation must serialize with enable/read/write operations even
        when an owner has never created a memory namespace. Keeping the lock
        beside the consent store avoids creating that namespace just to disable
        memory, while preserving one cross-process lock identity per owner.
        """
        key = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
        return self.consent.path.parent / ".owner-memory-lifecycle" / key

    def status(self, user: Any) -> dict[str, bool]:
        user_id = self._user_id(user)
        with self._owner_guard(user_id, "read"):
            return {"enabled": self.consent.is_enabled(user_id)}

    def set_enabled(self, user: Any, enabled: bool) -> dict[str, bool]:
        if type(enabled) is not bool:
            raise ValueError("memory_consent_must_be_boolean")
        user_id = self._user_id(user)
        lifecycle_path = self._lifecycle_lock_path(user_id)
        guard = "write" if enabled else "cleanup"
        with file_lock(lifecycle_path):
            with self._owner_guard(user_id, guard):
                # Prepare encrypted storage while holding the same lifecycle
                # lock used by erase(), so an enable cannot recreate a namespace
                # after a concurrent cleanup has completed.
                if enabled:
                    self._store(user)
                self.consent.set_enabled(user_id, enabled)
        return {"enabled": enabled}

    def remember(self, user: Any, text: str, *, category: str = "note") -> dict:
        user_id = self._user_id(user)
        with file_lock(self._lifecycle_lock_path(user_id)):
            with self._owner_guard(user_id, "write"):
                if not self.consent.is_enabled(user_id):
                    raise PermissionError("memory_consent_required")
                store = self._store(user)
                return store.add(text, category=category)

    def list(self, user: Any, *, limit: int = 50) -> list[dict]:
        user_id = self._user_id(user)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("memory_list_limit_invalid")
        with file_lock(self._lifecycle_lock_path(user_id)):
            with self._owner_guard(user_id, "read"):
                if not self.consent.is_enabled(user_id):
                    return []
                store = self._store(user)
                return store.list(limit=limit)

    def insights(self, user: Any, *, limit: int = 50) -> list[dict]:
        """Return advisory duplicate/conflict candidates for this consenting owner."""
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("memory_insight_limit_invalid")
        from companion.memory_intelligence import analyze_memories

        user_id = self._user_id(user)
        with file_lock(self._lifecycle_lock_path(user_id)):
            with self._owner_guard(user_id, "read"):
                if not self.consent.is_enabled(user_id):
                    return []
                store = self._store(user)
                entries = store.list(limit=50)
                if not self.consent.is_enabled(user_id):
                    return []
                return analyze_memories(entries, limit=limit)

    def forget(self, user: Any, memory_id: str) -> bool:
        # Explicit deletion remains available after consent is withdrawn.
        user_id = self._user_id(user)
        with file_lock(self._lifecycle_lock_path(user_id)):
            with self._owner_guard(user_id, "cleanup"):
                store = self._store(user)
                return store.delete(memory_id)

    def erase(self, user: Any) -> dict[str, int]:
        """Revoke memory consent before clearing all saved entries for this owner.

        The owner lifecycle lock serializes this operation with writes, reads,
        and consent changes. If clearing fails, consent remains disabled so
        future writes and retrieval stay blocked; retrying erase is safe.
        """
        user_id = self._user_id(user)
        with file_lock(self._lifecycle_lock_path(user_id)):
            with self._owner_guard(user_id, "cleanup"):
                # Revoke retrieval consent before opening storage. If the
                # encrypted store is unavailable (for example, its key is
                # missing), erasure must still fail closed rather than leave
                # memory consent enabled.
                self.consent.set_enabled(user_id, False)
                store = self._store(user)
                deleted = store.clear()
        return {"deleted": deleted}

    def context_for_owner(self, owner_id: str):
        """Return a lazy consent-gated adapter; disabled memory needs no keyring."""
        owner_id = self._user_id(type("VerifiedOwner", (), {"user_id": owner_id})())
        service = self

        class LazyOwnerMemoryContext:
            @property
            def context_enabled(self) -> bool:
                """Expose live consent state to the shared conversation context builder."""
                with service._owner_guard(owner_id, "read"):
                    return service.consent.is_enabled(owner_id)

            @contextmanager
            def context_guard(self):
                """Serialize one model turn against consent revocation and owner erasure.

                The guard establishes a clear boundary: a turn that has acquired
                consent may finish, while revocation/erasure waits; subsequent
                turns observe the disabled state before dispatch.
                """
                # A disabled context has no memory state to protect. Avoid
                # creating the namespace merely to acquire its lifecycle lock.
                # Enabled consent is established only after _store() has
                # prepared the private namespace, so it can use the normal lock.
                if not service.consent.is_enabled(owner_id):
                    yield False
                    return
                with file_lock(service._lifecycle_lock_path(owner_id)):
                    with service._owner_guard(owner_id, "read"):
                        yield service.consent.is_enabled(owner_id)

            def context_entries(self, *, query: str = "", limit: int = 10) -> list[dict]:
                identity = type("VerifiedOwner", (), {"user_id": owner_id})()
                from companion.memory import MemoryContextAdapter
                with file_lock(service._lifecycle_lock_path(owner_id)):
                    with service._owner_guard(owner_id, "read"):
                        if not service.consent.is_enabled(owner_id):
                            return []
                        store = service._store(identity)
                        adapter = MemoryContextAdapter(
                            store,
                            enabled=lambda: service.consent.is_enabled(owner_id),
                            lifecycle_path=service._lifecycle_lock_path(owner_id),
                            embed=service._embedding_provider,
                        )
                        return adapter.context_entries(query=query, limit=limit)

            def contradiction_candidates(
                self, *, min_overlap: float = 0.5, limit: int = 100
            ) -> list[dict]:
                """Return bounded, structured contradiction candidates for this owner.

                Findings are advisory only. The same lifecycle and erasure guards
                used by memory retrieval protect this read.
                """
                if (isinstance(min_overlap, bool)
                        or not isinstance(min_overlap, (int, float))
                        or not 0.0 <= min_overlap <= 1.0
                        or not math.isfinite(min_overlap)):
                    raise ValueError("memory_contradiction_overlap_invalid")
                if type(limit) is not int or not 1 <= limit <= 100:
                    raise ValueError("memory_contradiction_limit_invalid")
                identity = type("VerifiedOwner", (), {"user_id": owner_id})()
                from companion.memory_intelligence import analyze_memories
                with file_lock(service._lifecycle_lock_path(owner_id)):
                    with service._owner_guard(owner_id, "read"):
                        if not service.consent.is_enabled(owner_id):
                            return []
                        store = service._store(identity)
                        entries = store.list(limit=50)
                        if not service.consent.is_enabled(owner_id):
                            return []
                        findings = analyze_memories(
                            entries, limit=limit, min_overlap=float(min_overlap),
                            contradictions_only=True,
                        )
                        return [
                            {
                                "left_id": item["left_memory_id"],
                                "right_id": item["right_memory_id"],
                                "signals": item["signals"],
                            }
                            for item in findings
                        ]

        return LazyOwnerMemoryContext()

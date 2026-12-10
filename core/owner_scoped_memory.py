"""Owner-isolated persistent memory provider for authenticated conversations.

Each owner gets a separate encrypted file and OS-keyring account. Consent remains
session-scoped in CompanionMemory and is never inferred from persisted entries.
This provider is local single-host storage, not a distributed multi-host backend.
"""
from __future__ import annotations

import hashlib
import os
import stat
import threading
import uuid
from pathlib import Path
from typing import Callable

from companion.memory_consent import CompanionMemory
from companion.secure_memory import EncryptedMemoryStore
from core.profile_identity import load_or_create_profile_id, profile_memory_keyring_account


_NAMESPACE = uuid.UUID("d0d28c92-17a7-4d1f-9d39-6a8e5cdaef20")


class OwnerScopedMemoryProvider:
    """Lazily construct one consent facade and encrypted store per authenticated owner."""

    def __init__(
        self,
        root: str | Path | None = None,
        *,
        store_factory: Callable[[Path, str], EncryptedMemoryStore] | None = None,
        retriever_factory: Callable[[], object] | None = None,
    ) -> None:
        configured = root if root is not None else os.environ.get(
            "YUKI_OWNER_MEMORY_ROOT", str(Path.home() / ".yuki" / "owner-memory")
        )
        self.root = Path(configured).expanduser().absolute()
        self.store_factory = store_factory or self._encrypted_store
        if not callable(self.store_factory):
            raise TypeError("store_factory must be callable.")
        if retriever_factory is not None and not callable(retriever_factory):
            raise TypeError("retriever_factory must be callable when provided.")
        self.retriever_factory = retriever_factory
        self._lock = threading.RLock()
        self._memories: dict[str, CompanionMemory] = {}

    @staticmethod
    def _encrypted_store(path: Path, keyring_account: str) -> EncryptedMemoryStore:
        return EncryptedMemoryStore(path, keyring_account=keyring_account)

    @staticmethod
    def _validate_owner(owner_id: str) -> str:
        if (
            not isinstance(owner_id, str) or not owner_id
            or owner_id != owner_id.strip() or len(owner_id) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in owner_id)
        ):
            raise ValueError("owner_id must be canonical non-empty bounded authenticated identity text.")
        return owner_id

    def _prepare_root(self) -> None:
        if self.root.exists() and (self.root.is_symlink() or not self.root.is_dir()):
            raise RuntimeError("Owner memory root is not a safe directory.")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        info = self.root.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise RuntimeError("Owner memory root is not a safe directory.")
        if os.name == "posix":
            os.chmod(self.root, 0o700)

    def __call__(self, owner_id: str) -> CompanionMemory:
        owner = self._validate_owner(owner_id)
        with self._lock:
            cached = self._memories.get(owner)
            if cached is not None:
                return cached
            self._prepare_root()
            installation_id = load_or_create_profile_id(self.root)
            profile_id = str(uuid.uuid5(_NAMESPACE, installation_id + ":" + owner))
            owner_digest = hashlib.sha256((installation_id + ":" + owner).encode("utf-8")).hexdigest()
            path = self.root / (owner_digest + ".enc.json")
            store = self.store_factory(path, profile_memory_keyring_account(profile_id))
            if not isinstance(store, EncryptedMemoryStore):
                raise TypeError("owner memory store factory must return EncryptedMemoryStore.")
            retriever = self.retriever_factory() if self.retriever_factory is not None else None
            memory = CompanionMemory(store=store, retriever=retriever, owner_id=owner)
            self._memories[owner] = memory
            return memory

    def clear_session(self, owner_id: str) -> bool:
        """Drop only the in-process consent facade; persisted memories are untouched."""
        owner = self._validate_owner(owner_id)
        with self._lock:
            return self._memories.pop(owner, None) is not None

    def close(self) -> None:
        """Clear all session-scoped consent facades without deleting stored data."""
        with self._lock:
            self._memories.clear()

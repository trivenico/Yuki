"""Authenticated, consent-gated memory operations scoped to one owner.

This service deliberately reuses Yuki's atomic JSON MemoryStore and cross-
process file lock. Owner identifiers are never used as path components.
"""
from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import Any

from companion.memory import MemoryContextAdapter, MemoryStore
from core.portable_paths import ensure_private_directory


class OwnerMemoryService:
    """Expose CRUD and model context over isolated per-owner memory files."""

    def __init__(self, root: str | Path, consent_store: Any):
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

    @staticmethod
    def _owner_id(user: Any) -> str:
        owner_id = getattr(user, "user_id", None)
        if (not isinstance(owner_id, str) or not owner_id.strip()
                or len(owner_id) > 256
                or any(ord(char) < 32 or ord(char) == 127 for char in owner_id)):
            raise PermissionError("verified_authenticated_user_required")
        return owner_id

    def _store(self, owner_id: str) -> MemoryStore:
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
        database = namespace / "memory.json"
        if database.is_symlink():
            raise RuntimeError("owner_memory_file_unsafe")
        if database.exists():
            info = database.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise RuntimeError("owner_memory_file_unsafe")
            if os.name == "posix":
                database.chmod(0o600)
        return MemoryStore(database)

    def status(self, user: Any) -> dict[str, bool]:
        return {"enabled": bool(self.consent.is_enabled(self._owner_id(user)))}

    def set_enabled(self, user: Any, enabled: bool) -> dict[str, bool]:
        if type(enabled) is not bool:
            raise ValueError("memory_consent_must_be_boolean")
        self.consent.set_enabled(self._owner_id(user), enabled)
        return {"enabled": enabled}

    def remember(self, user: Any, text: str, *, category: str = "note") -> dict:
        owner_id = self._owner_id(user)
        if not self.consent.is_enabled(owner_id):
            raise PermissionError("memory_consent_required")
        return self._store(owner_id).add(text, category=category)

    def list(self, user: Any, *, limit: int = 50) -> list[dict]:
        owner_id = self._owner_id(user)
        if not self.consent.is_enabled(owner_id):
            return []
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("memory_list_limit_invalid")
        return self._store(owner_id).list(limit=limit)

    def forget(self, user: Any, memory_id: str) -> bool:
        # Deletion is allowed after consent withdrawal so owners can clean up.
        return self._store(self._owner_id(user)).delete(memory_id)

    def context_for_owner(self, owner_id: str) -> MemoryContextAdapter:
        enabled = bool(self.consent.is_enabled(owner_id))
        return MemoryContextAdapter(self._store(owner_id), enabled=enabled)

"""Authenticated owner-scoped memory operations for the conversation API.

The API must pass a verified AuthenticatedUser. Consent is separate from
conversation storage, and all saved memory remains untrusted reference data.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from companion.memory import MemoryConsentStore, MemoryStore
from core.json_file_store import file_lock


class OwnerMemoryService:
    """Expose explicit CRUD operations over the existing per-owner memory store."""

    def __init__(self, root: str | Path, consent_store: MemoryConsentStore):
        if not isinstance(consent_store, MemoryConsentStore):
            raise TypeError("consent_store must be a MemoryConsentStore.")
        requested = Path(root).expanduser()
        if requested.is_symlink():
            raise ValueError("owner_memory_root_must_not_be_symlink")
        self.root = requested.resolve()
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if os.name == "posix":
            self.root.chmod(0o700)
        self.consent = consent_store

    @staticmethod
    def _user_id(user: Any) -> str:
        user_id = getattr(user, "user_id", None)
        if (not isinstance(user_id, str) or not user_id.strip()
                or len(user_id) > 256
                or any(ord(char) < 32 or ord(char) == 127 for char in user_id)):
            raise PermissionError("verified_authenticated_user_required")
        return user_id

    def _store(self, user: Any) -> MemoryStore:
        user_id = self._user_id(user)
        key = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
        namespace = self.root / key
        if namespace.is_symlink():
            raise RuntimeError("owner_memory_namespace_unsafe")
        namespace.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not namespace.is_dir():
            raise RuntimeError("owner_memory_namespace_unsafe")
        if os.name == "posix":
            namespace.chmod(0o700)
        database = namespace / "memory.json"
        if database.is_symlink():
            raise RuntimeError("owner_memory_file_unsafe")
        if database.exists():
            info = database.stat()
            if not database.is_file() or info.st_nlink != 1:
                raise RuntimeError("owner_memory_file_unsafe")
            if os.name == "posix":
                database.chmod(0o600)
        return MemoryStore(database)

    def status(self, user: Any) -> dict[str, bool]:
        return {"enabled": self.consent.is_enabled(self._user_id(user))}

    def set_enabled(self, user: Any, enabled: bool) -> dict[str, bool]:
        if type(enabled) is not bool:
            raise ValueError("memory_consent_must_be_boolean")
        user_id = self._user_id(user)
        store = self._store(user)
        with file_lock(store.path.parent / ".lifecycle"):
            self.consent.set_enabled(user_id, enabled)
        return {"enabled": enabled}

    def remember(self, user: Any, text: str, *, category: str = "note") -> dict:
        user_id = self._user_id(user)
        store = self._store(user)
        with file_lock(store.path.parent / ".lifecycle"):
            if not self.consent.is_enabled(user_id):
                raise PermissionError("memory_consent_required")
            return store.add(text, category=category)

    def list(self, user: Any, *, limit: int = 50) -> list[dict]:
        user_id = self._user_id(user)
        if type(limit) is not int or not 1 <= limit <= 50:
            raise ValueError("memory_list_limit_invalid")
        store = self._store(user)
        with file_lock(store.path.parent / ".lifecycle"):
            if not self.consent.is_enabled(user_id):
                return []
            return store.list(limit=limit)

    def forget(self, user: Any, memory_id: str) -> bool:
        # Explicit deletion remains available after consent is withdrawn.
        store = self._store(user)
        with file_lock(store.path.parent / ".lifecycle"):
            return store.delete(memory_id)

    def context_for_owner(self, owner_id: str):
        """Return the existing consent-gated adapter for a verified owner ID."""
        from companion.memory import MemoryContextAdapter

        identity = type("VerifiedOwner", (), {"user_id": owner_id})()
        owner_id = self._user_id(identity)
        store = self._store(identity)
        return MemoryContextAdapter(
            store,
            enabled=lambda: self.consent.is_enabled(owner_id),
            lifecycle_path=store.path.parent / ".lifecycle",
        )

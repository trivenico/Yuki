"""Owner-isolated companion-memory composition for local Brain runtimes.

This factory never enables memory writes or context consent. Callers must
explicitly enable those session capabilities after the owner has opted in.
Each owner receives a distinct storage path and, when encrypted storage is
selected, a distinct OS-keyring account.
"""
from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path
from typing import Any

from companion.memory import MemoryStore
from companion.memory_consent import CompanionMemory
from companion.hybrid_memory_retrieval import HybridMemoryRetriever


class OwnerMemoryFactory:
    """Lazily create and close one isolated CompanionMemory facade per owner."""

    def __init__(self, config: dict[str, Any], *, embedding_provider: Any = None) -> None:
        if not isinstance(config, dict):
            raise TypeError("config must be a dictionary.")
        for key in ("memory_enabled", "memory_semantic_retrieval", "memory_bm25_retrieval", "memory_encryption"):
            if key in config and type(config[key]) is not bool:
                raise TypeError(f"{key} must be a boolean.")
        self._enabled = config.get("memory_enabled", False)
        self._semantic = config.get("memory_semantic_retrieval", False)
        self._bm25 = config.get("memory_bm25_retrieval", False)
        self._encrypted = config.get(
            "memory_encryption",
            os.environ.get("YUKI_MEMORY_ENCRYPTION", "").strip().lower()
            in {"1", "true", "yes", "on"},
        )
        if type(self._encrypted) is not bool:
            raise TypeError("memory_encryption must be a boolean.")
        self._root = Path(config.get("memory_directory", "~/.yuki/memory")).expanduser()
        if self._semantic:
            if not callable(getattr(embedding_provider, "generate_embeddings", None)):
                raise ValueError(
                    "Semantic memory requires a configured local embedding provider."
                )
        self._embedding_provider = embedding_provider
        self._instances: dict[str, CompanionMemory] = {}
        self._closed = False
        # API requests can arrive concurrently. Serialize lazy construction and
        # shutdown so an owner can never receive competing facades for one store.
        self._lock = threading.RLock()

    @staticmethod
    def _owner_key(owner_id: str) -> str:
        if (
            not isinstance(owner_id, str) or not owner_id
            or owner_id != owner_id.strip() or len(owner_id) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in owner_id)
        ):
            raise ValueError("owner_id must be canonical non-empty bounded authenticated identity text.")
        return hashlib.sha256(owner_id.encode("utf-8")).hexdigest()

    def __call__(self, owner_id: str) -> CompanionMemory | None:
        if not self._enabled:
            return None
        key = self._owner_key(owner_id)
        with self._lock:
            if self._closed:
                raise RuntimeError("owner memory factory is closed.")
            existing = self._instances.get(key)
            if existing is not None:
                return existing

            path = self._root / (key + (".enc.json" if self._encrypted else ".json"))
            if self._encrypted:
                from companion.secure_memory import EncryptedMemoryStore
                store = EncryptedMemoryStore(path, keyring_account="owner-" + key)
            else:
                store = MemoryStore(path)
            if self._semantic:
                lexical_search = None
                if self._bm25:
                    from companion.bm25_memory_retriever import BM25MemoryRetriever
                    lexical_search = BM25MemoryRetriever().search
                retriever = HybridMemoryRetriever(
                    self._embedding_provider,
                    lexical_search=lexical_search,
                )
            elif self._bm25:
                from companion.bm25_memory_retriever import BM25MemoryRetriever
                retriever = BM25MemoryRetriever()
            else:
                retriever = None
            memory = CompanionMemory(store, retriever=retriever, owner_id=owner_id)
            self._instances[key] = memory
            return memory

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            for memory in self._instances.values():
                memory.disable()
            self._instances.clear()
            self._closed = True


__all__ = ["OwnerMemoryFactory"]

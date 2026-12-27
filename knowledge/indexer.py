"""Local, opt-in text knowledge index with bounded, no-follow source reads."""
from __future__ import annotations

import os
import stat
from pathlib import Path

from core.vector_memory import VectorMemory


class KnowledgeIndexer:
    SUPPORTED = {".txt", ".md", ".rst", ".py", ".json", ".yaml", ".yml"}
    MAX_FILE_BYTES = 500_000
    MAX_FILES = 200
    MAX_CHUNKS = 10
    CHUNK_CHARS = 3000

    def __init__(self, memory: VectorMemory):
        self.memory = memory

    @classmethod
    def _read_source(cls, resolved: Path) -> str:
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
        flags |= getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(resolved, flags)
        except OSError as exc:
            raise ValueError("Knowledge source could not be opened safely.") from exc
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("Knowledge source must be a regular file.")
            if info.st_nlink != 1:
                raise ValueError("Knowledge source must not be hard-linked.")
            if info.st_size > cls.MAX_FILE_BYTES:
                raise ValueError("File exceeds the 500 KB indexing limit.")
            with os.fdopen(descriptor, "rb", closefd=False) as stream:
                raw = stream.read(cls.MAX_FILE_BYTES + 1)
            if len(raw) > cls.MAX_FILE_BYTES:
                raise ValueError("File exceeds the 500 KB indexing limit.")
            return raw.decode("utf-8", errors="replace").strip()
        except OSError as exc:
            raise ValueError("Knowledge source could not be read safely.") from exc
        finally:
            os.close(descriptor)

    def index_file(self, path: str | Path, *, workspace: str | Path) -> dict:
        root = Path(workspace).expanduser().resolve(strict=True)
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        if candidate.is_symlink():
            raise ValueError("Knowledge source must not be a symbolic link.")
        try:
            resolved = candidate.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ValueError("Knowledge source does not exist or cannot be resolved.") from exc
        if root not in resolved.parents:
            raise ValueError("Only files inside the configured workspace can be indexed.")
        if resolved.suffix.lower() not in self.SUPPORTED:
            raise ValueError("Unsupported knowledge file type.")
        content = self._read_source(resolved)
        if not content:
            raise ValueError("File is empty.")
        bounded_content = content[: self.MAX_CHUNKS * self.CHUNK_CHARS]
        chunks = [
            bounded_content[i:i + self.CHUNK_CHARS]
            for i in range(0, len(bounded_content), self.CHUNK_CHARS)
        ]
        ids = [
            self.memory.remember(f"Source: {resolved.name}\n{chunk}", category="lesson")["id"]
            for chunk in chunks
        ]
        return {"source": resolved.name, "chunks_indexed": len(ids), "memory_ids": ids}

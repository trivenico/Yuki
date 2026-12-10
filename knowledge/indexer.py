"""Local, opt-in text knowledge index with size limits and explicit source paths."""
from __future__ import annotations

import hashlib
from pathlib import Path

from core.vector_memory import VectorMemory


class KnowledgeIndexer:
    SUPPORTED = {".txt", ".md", ".rst", ".py", ".json", ".yaml", ".yml"}
    MAX_FILE_BYTES = 500_000
    MAX_FILES = 200

    def __init__(self, memory: VectorMemory):
        self.memory = memory

    def index_file(self, path: str | Path, *, workspace: str | Path) -> dict:
        root = Path(workspace).expanduser().resolve()
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        resolved = candidate.resolve(strict=True)
        if root not in resolved.parents or resolved.is_symlink():
            raise ValueError("Only files inside the configured workspace can be indexed.")
        if not resolved.is_file() or resolved.suffix.lower() not in self.SUPPORTED:
            raise ValueError("Unsupported knowledge file type.")
        if resolved.stat().st_size > self.MAX_FILE_BYTES:
            raise ValueError("File exceeds the 500 KB indexing limit.")
        content = resolved.read_text(encoding="utf-8", errors="replace").strip()
        if not content:
            raise ValueError("File is empty.")

        relative_source = resolved.relative_to(root).as_posix()
        chunks = [content[i:i + 3000] for i in range(0, min(len(content), 30000), 3000)]
        records = []
        for chunk in chunks:
            digest = hashlib.sha256(chunk.encode("utf-8")).hexdigest()
            item = self.memory.remember(
                f"Source: {relative_source}\\n{chunk}",
                category="lesson",
                provenance="imported",
                claim_key="knowledge_chunk_sha256",
                claim_value=digest,
            )
            records.append({"memory_id": item["id"], "content_sha256": digest})
        return {
            "source": relative_source,
            "chunks_indexed": len(records),
            "records": records,
        }

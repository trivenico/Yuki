"""Owner-approved local knowledge indexing with versioned source lifecycle."""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from core.json_file_store import atomic_write_json, file_lock
from core.vector_memory import VectorMemory


class KnowledgeIndexer:
    SUPPORTED = {".txt", ".md", ".rst", ".py", ".json", ".yaml", ".yml"}
    MAX_FILE_BYTES = 500_000
    MAX_FILES = 200
    MAX_HISTORY = 5000

    def __init__(self, memory: VectorMemory):
        self.memory = memory

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _paths(workspace: str | Path) -> tuple[Path, Path]:
        root = Path(workspace).expanduser().resolve()
        state_dir = root / ".yuki"
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        if state_dir.is_symlink() or not state_dir.resolve().is_relative_to(root):
            raise ValueError("Knowledge registry must remain inside the workspace.")
        return root, state_dir / "knowledge_sources.json"

    @staticmethod
    def _load_registry(path: Path) -> dict:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"schema_version": 1, "sources": {}, "history": []}
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("Knowledge source registry is unreadable; no changes were made.") from exc
        if (not isinstance(data, dict) or data.get("schema_version") != 1
                or not isinstance(data.get("sources"), dict)
                or not isinstance(data.get("history"), list)
                or len(data["sources"]) > KnowledgeIndexer.MAX_FILES
                or len(data["history"]) > KnowledgeIndexer.MAX_HISTORY\n                or any(not isinstance(key, str) or not isinstance(value, dict) for key, value in data["sources"].items())):
            raise RuntimeError("Knowledge source registry has an invalid structure.")
        return data

    @staticmethod
    def _safe_source(root: Path, path: str | Path) -> tuple[Path, str]:
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = root / candidate
        # Reject symlinks in the lexical path before resolving them.
        try:
            lexical = Path(os.path.abspath(candidate))
            relative = lexical.relative_to(root)
        except ValueError as exc:
            raise ValueError("Only files inside the configured workspace can be indexed.") from exc
        cursor = root
        for part in relative.parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise ValueError("Symbolic links are not eligible knowledge sources.")
        resolved = lexical.resolve(strict=True)
        if root not in resolved.parents or not resolved.is_file():
            raise ValueError("Only regular files inside the configured workspace can be indexed.")
        if resolved.suffix.lower() not in KnowledgeIndexer.SUPPORTED:
            raise ValueError("Unsupported knowledge file type.")
        if resolved.stat().st_size > KnowledgeIndexer.MAX_FILE_BYTES:
            raise ValueError("File exceeds the 500 KB indexing limit.")
        return resolved, resolved.relative_to(root).as_posix()

    def index_file(self, path: str | Path, *, workspace: str | Path) -> dict:
        root, registry_path = self._paths(workspace)
        resolved, relative_source = self._safe_source(root, path)
        raw = resolved.read_bytes()
        source_digest = hashlib.sha256(raw).hexdigest()
        content = raw.decode("utf-8", errors="replace").strip()
        if not content:
            raise ValueError("File is empty.")
        chunks = [content[i:i + 3000] for i in range(0, min(len(content), 30000), 3000)]
        with file_lock(registry_path):
            registry = self._load_registry(registry_path)
            previous = registry["sources"].get(relative_source)
            if previous is None and len(registry["sources"]) >= self.MAX_FILES:
                raise ValueError("Knowledge source registry reached its 200-file limit.")
            if previous and previous.get("status") == "active" and previous.get("source_sha256") == source_digest:
                return {"source": relative_source, "status": "unchanged",
                        "chunks_indexed": 0, "active_record_ids": previous.get("record_ids", [])}
            if previous and previous.get("status") == "active":
                registry["history"].append({
                    "source": relative_source, "event": "superseded",
                    "source_sha256": previous.get("source_sha256"),
                    "record_ids": previous.get("record_ids", []), "recorded_at": self._now(),
                })
            records = []
            for chunk in chunks:
                digest = hashlib.sha256(chunk.encode("utf-8")).hexdigest()
                item = self.memory.remember(
                    f"Source: {relative_source}\n{chunk}", category="lesson",
                    provenance="imported", claim_key="knowledge_chunk_sha256",
                    claim_value=digest,
                )
                records.append({"memory_id": item["id"], "content_sha256": digest})
            registry["sources"][relative_source] = {
                "status": "active", "source_sha256": source_digest,
                "record_ids": [item["memory_id"] for item in records],
                "indexed_at": self._now(), "version": (previous or {}).get("version", 0) + 1,
            }
            registry["history"] = registry["history"][-self.MAX_HISTORY:]
            atomic_write_json(registry_path, registry)
        return {"source": relative_source, "status": "indexed",
                "chunks_indexed": len(records), "records": records}

    def remove_source(self, path: str | Path, *, workspace: str | Path) -> dict:
        root, registry_path = self._paths(workspace)
        candidate = Path(path)
        if candidate.is_absolute():
            try:
                source = candidate.resolve(strict=False).relative_to(root).as_posix()
            except ValueError as exc:
                raise ValueError("Source must be inside the configured workspace.") from exc
        else:
            source = candidate.as_posix()
        if (not source or source.startswith("../") or source == ".."
                or any(part in ("", ".", "..") for part in Path(source).parts)):
            raise ValueError("Provide a canonical workspace-relative source path.")
        with file_lock(registry_path):
            registry = self._load_registry(registry_path)
            previous = registry["sources"].get(source)
            if not previous or previous.get("status") != "active":
                return {"source": source, "status": "not_active", "records_retained": 0}
            previous["status"] = "removed"
            previous["removed_at"] = self._now()
            registry["history"].append({
                "source": source, "event": "removed",
                "source_sha256": previous.get("source_sha256"),
                "record_ids": previous.get("record_ids", []), "recorded_at": previous["removed_at"],
            })
            registry["history"] = registry["history"][-self.MAX_HISTORY:]
            atomic_write_json(registry_path, registry)
        return {"source": source, "status": "removed",
                "records_retained": len(previous.get("record_ids", []))}

    def retrieve_evidence(self, goal: str, *, workspace: str | Path) -> list[dict[str, str]]:
        from core.local_task_plan_handlers import retrieve_indexed_evidence
        root, registry_path = self._paths(workspace)
        with file_lock(registry_path):
            registry = self._load_registry(registry_path)
        active_ids: set[str] = set()
        for source, record in registry["sources"].items():
            if record.get("status") != "active" or not isinstance(record.get("record_ids"), list):
                continue
            try:
                resolved, canonical = self._safe_source(root, source)
                current_digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
            except (OSError, ValueError):
                continue
            if canonical == source and current_digest == record.get("source_sha256"):
                active_ids.update(value for value in record["record_ids"] if isinstance(value, str))
        return retrieve_indexed_evidence(self.memory, goal, allowed_source_ids=active_ids)

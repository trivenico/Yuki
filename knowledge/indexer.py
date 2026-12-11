"""Owner-approved local knowledge indexing with versioned source lifecycle."""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

from core.json_file_store import atomic_write_json, file_lock
from core.vector_memory import VectorMemory
from knowledge.document_extractor import (
    MAX_DOCUMENT_BYTES, MAX_DOCUMENT_TEXT_CHARS, MAX_DOCUMENT_CHUNKS,
    chunk_document_pages, extract_document_bytes,
)


class KnowledgeIndexer:
    SUPPORTED = {".txt", ".md", ".rst", ".py", ".json", ".yaml", ".yml", ".pdf"}
    MAX_FILE_BYTES = MAX_DOCUMENT_BYTES
    MAX_FILES = 200
    MAX_HISTORY = 5000
    MAX_INDEXED_TEXT_CHARS = MAX_DOCUMENT_TEXT_CHARS
    MAX_CHUNKS_PER_SOURCE = MAX_DOCUMENT_CHUNKS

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
        registry_path = state_dir / "knowledge_sources.json"
        if registry_path.is_symlink():
            raise ValueError("Knowledge registry must not be a symbolic link.")
        backup_path = registry_path.with_name(registry_path.name + ".bak")
        if backup_path.is_symlink():
            raise ValueError("Knowledge registry backup must not be a symbolic link.")
        return root, registry_path

    @staticmethod
    def _validate_registry(data: object) -> dict:
        if (not isinstance(data, dict) or type(data.get("schema_version")) is not int or data.get("schema_version") != 1
                or not isinstance(data.get("sources"), dict)
                or not isinstance(data.get("history"), list)
                or len(data["sources"]) > KnowledgeIndexer.MAX_FILES
                or len(data["history"]) > KnowledgeIndexer.MAX_HISTORY):
            raise RuntimeError("Knowledge source registry has an invalid structure.")
        for source, record in data["sources"].items():
            if (not isinstance(source, str) or not source or len(source) > 1024
                    or not isinstance(record, dict)
                    or not isinstance(record.get("status"), str)
                    or record.get("status") not in {"active", "removed", "stale", "recovery_review"}
                    or not isinstance(record.get("source_sha256"), str)
                    or len(record["source_sha256"]) != 64
                    or any(ch not in "0123456789abcdef" for ch in record["source_sha256"])
                    or not isinstance(record.get("record_ids"), list)
                    or not record["record_ids"] or len(record["record_ids"]) > KnowledgeIndexer.MAX_CHUNKS_PER_SOURCE
                    or any(not isinstance(value, str) or not value or len(value) > 128 for value in record["record_ids"])
                    or len(set(record["record_ids"])) != len(record["record_ids"])
                    or isinstance(record.get("version"), bool)
                    or not isinstance(record.get("version"), int) or record["version"] < 1
                    or not isinstance(record.get("indexed_at"), str) or len(record["indexed_at"]) > 64):
                raise RuntimeError("Knowledge source registry contains an invalid source record.")
        for record in data["sources"].values():
            empty_pages = record.get("pages_without_text", [])
            if (not isinstance(empty_pages, list) or len(empty_pages) > 500
                    or any(type(page) is not int or not 1 <= page <= 500 for page in empty_pages)
                    or len(set(empty_pages)) != len(empty_pages)):
                raise RuntimeError("Knowledge source registry contains invalid page extraction metadata.")
        allowed_events = {"superseded", "removed", "stale_detected", "orphaned_records", "registry_recovered"}
        for event in data["history"]:
            if (not isinstance(event, dict) or not isinstance(event.get("event"), str)
                    or event.get("event") not in allowed_events
                    or not isinstance(event.get("source"), str) or len(event["source"]) > 1024
                    or not isinstance(event.get("recorded_at"), str) or len(event["recorded_at"]) > 64
                    or not isinstance(event.get("record_ids", []), list)
                    or len(event.get("record_ids", [])) > 2000
                    or any(not isinstance(value, str) or not value or len(value) > 128 for value in event.get("record_ids", []))):
                raise RuntimeError("Knowledge source registry contains invalid lifecycle history.")
        return data

    @staticmethod
    def _load_registry(path: Path) -> dict:
        try:
            if path.stat().st_size > 10_000_000:
                raise RuntimeError("Knowledge source registry exceeds its size limit.")
            data = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"schema_version": 1, "sources": {}, "history": []}
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise RuntimeError("Knowledge source registry is unreadable; no data was overwritten.") from exc
        return KnowledgeIndexer._validate_registry(data)

    @staticmethod
    def _save_registry(path: Path, data: dict) -> None:
        KnowledgeIndexer._validate_registry(data)
        if path.exists():
            current = KnowledgeIndexer._load_registry(path)
            backup = path.with_name(path.name + ".bak")
            if backup.is_symlink():
                raise RuntimeError("Knowledge registry backup must not be a symbolic link.")
            atomic_write_json(backup, current)
        atomic_write_json(path, data)

    def recover_registry(self, *, workspace: str | Path) -> dict:
        root, registry_path = self._paths(workspace)
        backup_path = registry_path.with_name(registry_path.name + ".bak")
        with file_lock(registry_path):
            if registry_path.exists():
                try:
                    self._load_registry(registry_path)
                except RuntimeError:
                    pass
                else:
                    return {"status": "not_needed", "sources_quarantined": 0}
            elif not backup_path.exists():
                return {"status": "not_needed", "sources_quarantined": 0}
            if backup_path.is_symlink():
                raise RuntimeError("Knowledge registry backup must not be a symbolic link.")
            try:
                if backup_path.stat().st_size > 10_000_000:
                    raise RuntimeError("Knowledge registry backup exceeds its size limit.")
                backup = json.loads(backup_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                raise RuntimeError("No readable knowledge registry backup is available.") from exc
            restored = self._validate_registry(backup)
            for source, record in restored["sources"].items():
                record["status"] = "recovery_review"
                restored["history"].append({
                    "source": source, "event": "registry_recovered",
                    "record_ids": record.get("record_ids", []), "recorded_at": self._now(),
                })
            restored["history"] = restored["history"][-self.MAX_HISTORY:]
            atomic_write_json(registry_path, restored)
            return {"status": "recovered_fail_closed",
                    "sources_quarantined": len(restored["sources"])}

    def reconcile(self, *, workspace: str | Path) -> dict:
        root, registry_path = self._paths(workspace)
        with file_lock(registry_path):
            registry = self._load_registry(registry_path)
            memory_entries = self.memory.store.export_all()
            memory_by_id = {item.get("id"): item for item in memory_entries}
            changed_sources = []
            for source, record in registry["sources"].items():
                if record.get("status") != "active":
                    continue
                try:
                    resolved, canonical = self._safe_source(root, source)
                    digest = hashlib.sha256(self._read_source(resolved)).hexdigest()
                except (OSError, ValueError):
                    digest, canonical = None, None
                memory_complete = True
                for memory_id in record["record_ids"]:
                    item = memory_by_id.get(memory_id)
                    if not isinstance(item, dict):
                        memory_complete = False
                        break
                    text_value = item.get("text")
                    if (item.get("provenance") != "imported"
                            or item.get("claim_key") != "knowledge_chunk_sha256"
                            or not isinstance(text_value, str)
                            or not text_value.startswith("Source: " + source + "\n")):
                        memory_complete = False
                        break
                    chunk = text_value.split("\n", 1)[1]
                    expected = item.get("claim_value")
                    if (not isinstance(expected, str) or len(expected) != 64
                            or hashlib.sha256(chunk.encode("utf-8")).hexdigest() != expected):
                        memory_complete = False
                        break
                if canonical != source or digest != record["source_sha256"] or not memory_complete:
                    record["status"] = "stale"
                    changed_sources.append(source)
                    registry["history"].append({
                        "source": source, "event": "stale_detected",
                        "reason": "source_changed_or_memory_incomplete",
                        "source_sha256": record["source_sha256"],
                        "record_ids": record["record_ids"], "recorded_at": self._now(),
                    })
            registered_ids = {
                memory_id for record in registry["sources"].values()
                for memory_id in record.get("record_ids", [])
            }
            registered_ids.update(
                memory_id for event in registry["history"]
                for memory_id in event.get("record_ids", [])
            )
            recorded_orphans = {
                memory_id for event in registry["history"] if event.get("event") == "orphaned_records"
                for memory_id in event.get("record_ids", [])
            }
            orphan_groups: dict[str, list[str]] = {}
            for item in memory_entries:
                text_value = item.get("text")
                memory_id = item.get("id")
                if (item.get("provenance") != "imported"
                        or item.get("claim_key") != "knowledge_chunk_sha256"
                        or not isinstance(text_value, str) or not text_value.startswith("Source: ")
                        or "\n" not in text_value or not isinstance(memory_id, str)
                        or memory_id in registered_ids or memory_id in recorded_orphans):
                    continue
                source = text_value.split("\n", 1)[0][len("Source: "):].strip()[:1024] or "*"
                orphan_groups.setdefault(source, []).append(memory_id)
            orphan_count = 0
            for source, memory_ids in orphan_groups.items():
                registry["history"].append({
                    "source": source, "event": "orphaned_records",
                    "record_ids": memory_ids[:2000], "recorded_at": self._now(),
                })
                orphan_count += len(memory_ids)
            registry["history"] = registry["history"][-self.MAX_HISTORY:]
            if changed_sources or orphan_count:
                self._save_registry(registry_path, registry)
            return {"status": "reconciled", "stale_sources": changed_sources,
                    "orphaned_records": orphan_count,
                    "active_sources": sum(1 for value in registry["sources"].values()
                                          if value.get("status") == "active")}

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
            raise ValueError("File exceeds the 50 MB indexing limit.")
        return resolved, resolved.relative_to(root).as_posix()

    @staticmethod
    def _read_source(path: Path) -> bytes:
        with path.open("rb") as handle:
            raw = handle.read(KnowledgeIndexer.MAX_FILE_BYTES + 1)
        if len(raw) > KnowledgeIndexer.MAX_FILE_BYTES:
            raise ValueError("File exceeds the 50 MB indexing limit.")
        return raw

    def index_file(self, path: str | Path, *, workspace: str | Path) -> dict:
        root, registry_path = self._paths(workspace)
        resolved, relative_source = self._safe_source(root, path)
        raw = self._read_source(resolved)
        source_digest = hashlib.sha256(raw).hexdigest()
        extracted = extract_document_bytes(raw, suffix=resolved.suffix)
        if extracted.text_chars > self.MAX_INDEXED_TEXT_CHARS:
            raise ValueError("Extracted document text exceeds the indexing limit; nothing was indexed.")
        chunks = chunk_document_pages(extracted.pages, max_chunks=self.MAX_CHUNKS_PER_SOURCE)
        # Retain exact page provenance in each independently hashed chunk.
        chunk_bodies = [
            f"Pages: {chunk.page_start}-{chunk.page_end}\n{chunk.text}"
            for chunk in chunks
        ]
        with file_lock(registry_path):
            registry = self._load_registry(registry_path)
            previous = registry["sources"].get(relative_source)
            if previous is None and len(registry["sources"]) >= self.MAX_FILES:
                raise ValueError("Knowledge source registry reached its 200-file limit.")
            if previous and previous.get("status") == "active" and previous.get("source_sha256") == source_digest:
                return {"source": relative_source, "status": "unchanged",
                        "chunks_indexed": 0, "active_record_ids": previous.get("record_ids", []),
                        "pages_without_text": previous.get("pages_without_text", [])}
            if previous and previous.get("status") == "active":
                registry["history"].append({
                    "source": relative_source, "event": "superseded",
                    "source_sha256": previous.get("source_sha256"),
                    "record_ids": previous.get("record_ids", []), "recorded_at": self._now(),
                })
            existing_entries = self.memory.store.export_all()
            if len(existing_entries) + len(chunk_bodies) > self.memory.store.MAX_ENTRIES:
                raise ValueError(
                    "Knowledge indexing would exceed the shared memory record limit; "
                    "no chunks were written."
                )
            records = []
            for body in chunk_bodies:
                digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
                item = self.memory.remember(
                    f"Source: {relative_source}\n{body}", category="lesson",
                    provenance="imported", claim_key="knowledge_chunk_sha256",
                    claim_value=digest,
                )
                records.append({"memory_id": item["id"], "content_sha256": digest})
            registry["sources"][relative_source] = {
                "status": "active", "source_sha256": source_digest,
                "record_ids": [item["memory_id"] for item in records],
                "indexed_at": self._now(), "version": (previous or {}).get("version", 0) + 1,
                "pages_without_text": list(extracted.pages_without_text),
            }
            registry["history"] = registry["history"][-self.MAX_HISTORY:]
            self._save_registry(registry_path, registry)
        return {"source": relative_source,
                "status": "indexed_with_unreadable_pages" if extracted.pages_without_text else "indexed",
                "chunks_indexed": len(records), "records": records,
                "pages_without_text": list(extracted.pages_without_text)}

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
            self._save_registry(registry_path, registry)
        return {"source": source, "status": "removed",
                "records_retained": len(previous.get("record_ids", []))}

    def health_status(self, *, workspace: str | Path) -> dict:
        """Return bounded, read-only registry and source-integrity diagnostics."""
        root = Path(workspace).expanduser().resolve()
        state_dir = root / ".yuki"
        registry_path = state_dir / "knowledge_sources.json"
        backup_path = state_dir / "knowledge_sources.json.bak"
        if state_dir.is_symlink() or (state_dir.exists() and (
                not state_dir.resolve().is_relative_to(root) or not state_dir.is_dir()
        )):
            return {"status": "unavailable", "registry": "unsafe_path"}
        if registry_path.is_symlink() or backup_path.is_symlink():
            return {"status": "unavailable", "registry": "unsafe_path"}

        memory_entries = self.memory.store.export_all()
        imported_ids = {
            item.get("id") for item in memory_entries
            if isinstance(item, dict) and item.get("provenance") == "imported"
            and item.get("claim_key") == "knowledge_chunk_sha256"
            and isinstance(item.get("id"), str)
        }
        if not registry_path.exists():
            return {
                "status": "degraded" if imported_ids or backup_path.exists() else "healthy",
                "registry": "missing", "backup": "available" if backup_path.is_file() else "missing",
                "sources": {"active": 0, "stale": 0, "removed": 0, "recovery_review": 0},
                "orphaned_records": len(imported_ids), "stale_sources": [],
            }
        try:
            registry = self._load_registry(registry_path)
        except (OSError, RuntimeError, ValueError):
            return {
                "status": "degraded", "registry": "invalid",
                "backup": "available" if backup_path.is_file() else "missing",
                "sources": {"active": 0, "stale": 0, "removed": 0, "recovery_review": 0},
                "orphaned_records": len(imported_ids), "stale_sources": [],
            }

        known_ids = {
            memory_id for record in registry["sources"].values()
            for memory_id in record.get("record_ids", [])
        }
        orphan_history_ids = {
            memory_id for event in registry["history"]
            if event.get("event") == "orphaned_records"
            for memory_id in event.get("record_ids", [])
        }
        known_ids.update(
            memory_id for event in registry["history"]
            if event.get("event") != "orphaned_records"
            for memory_id in event.get("record_ids", [])
        )
        counts = {"active": 0, "stale": 0, "removed": 0, "recovery_review": 0}
        stale_sources = []
        memory_by_id = {item.get("id"): item for item in memory_entries if isinstance(item, dict)}
        for source, record in registry["sources"].items():
            state = record["status"]
            if state == "active":
                try:
                    resolved, canonical = self._safe_source(root, source)
                    digest = hashlib.sha256(self._read_source(resolved)).hexdigest()
                except (OSError, ValueError):
                    canonical, digest = None, None
                complete = True
                for memory_id in record["record_ids"]:
                    item = memory_by_id.get(memory_id)
                    if not isinstance(item, dict):
                        complete = False
                        break
                    text_value = item.get("text")
                    if (item.get("provenance") != "imported"
                            or item.get("claim_key") != "knowledge_chunk_sha256"
                            or not isinstance(text_value, str)
                            or not text_value.startswith("Source: " + source + "\n")):
                        complete = False
                        break
                    chunk = text_value.split("\n", 1)[1]
                    expected = item.get("claim_value")
                    if (not isinstance(expected, str) or len(expected) != 64
                            or hashlib.sha256(chunk.encode("utf-8")).hexdigest() != expected):
                        complete = False
                        break
                if canonical != source or digest != record["source_sha256"] or not complete:
                    state = "stale"
                    stale_sources.append(source[:160])
            counts[state] += 1
        orphaned = len((imported_ids - known_ids) | (imported_ids & orphan_history_ids))
        backup_state = "missing"
        if backup_path.is_file():
            try:
                self._load_registry(backup_path)
                backup_state = "valid"
            except (OSError, RuntimeError, ValueError):
                backup_state = "invalid"
        degraded = bool(stale_sources or counts["stale"] or orphaned or counts["recovery_review"] or backup_state == "invalid")
        return {
            "status": "degraded" if degraded else "healthy",
            "registry": "valid", "backup": backup_state, "sources": counts,
            "orphaned_records": orphaned, "stale_sources": stale_sources[:20],
            "history_events": len(registry["history"]),
        }

    def retrieve_context_result(
        self, query: str, *, workspace: str | Path, max_chars: int = 4_000,
    ):
        """Build bounded, page-cited conversation context from verified active sources."""
        from core.context_provider_result import ContextProviderResult
        if type(max_chars) is not int or not 256 <= max_chars <= 8_000:
            raise ValueError("max_chars must be between 256 and 8000.")
        evidence = self.retrieve_evidence(query, workspace=workspace)
        records: list[dict[str, str | int]] = []
        claims: list[dict[str, str]] = []
        for item in evidence:
            content = item["content"]
            page_match = re.match(r"Pages: (\d+)-(\d+)\n", content)
            if page_match is None:
                continue
            page_start, page_end = int(page_match.group(1)), int(page_match.group(2))
            excerpt = content[page_match.end():].strip()
            record = {
                "source": item["source"],
                "source_record_id": item["source_id"],
                "page_start": page_start,
                "page_end": page_end,
                "content_sha256": item["content_sha256"],
                "content": excerpt,
            }
            candidate = records + [record]
            encoded = json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))
            if len(encoded) > max_chars:
                continue
            records.append(record)
            claims.append({
                "claim_key": "chunk_" + item["content_sha256"][:24],
                "claim_value": item["content_sha256"],
                "text": (
                    f"{item['source']} pages {page_start}-{page_end}; "
                    f"indexed excerpt hash {item['content_sha256']}."
                ),
                "source_record_id": item["source_id"],
            })
            if len(claims) >= 12:
                break
        if not records:
            return None
        return ContextProviderResult(
            source="workspace_knowledge",
            rendered_text=json.dumps(records, ensure_ascii=False, separators=(",", ":")),
            claims=claims,
            metadata={"retrieved_chunks": len(claims), "trust": "unverified_workspace_reference"},
        )

    def retrieve_evidence(self, goal: str, *, workspace: str | Path) -> list[dict[str, str]]:
        from core.local_task_plan_handlers import retrieve_indexed_evidence
        root, registry_path = self._paths(workspace)
        with file_lock(registry_path):
            registry = self._load_registry(registry_path)
        active_ids: set[str] = set()
        memory_by_id = {item.get("id"): item for item in self.memory.store.export_all()}
        for source, record in registry["sources"].items():
            if record.get("status") != "active" or not isinstance(record.get("record_ids"), list):
                continue
            try:
                resolved, canonical = self._safe_source(root, source)
                current_digest = hashlib.sha256(self._read_source(resolved)).hexdigest()
            except (OSError, ValueError):
                continue
            record_ids = record["record_ids"]
            complete = True
            for memory_id in record_ids:
                item = memory_by_id.get(memory_id)
                if not isinstance(item, dict):
                    complete = False
                    break
                text_value = item.get("text")
                if (item.get("provenance") != "imported"
                        or item.get("claim_key") != "knowledge_chunk_sha256"
                        or not isinstance(text_value, str)
                        or not text_value.startswith("Source: " + source + "\n")):
                    complete = False
                    break
                chunk = text_value.split("\n", 1)[1]
                expected = item.get("claim_value")
                if (not isinstance(expected, str) or len(expected) != 64
                        or hashlib.sha256(chunk.encode("utf-8")).hexdigest() != expected):
                    complete = False
                    break
            if canonical == source and current_digest == record.get("source_sha256") and complete:
                active_ids.update(record_ids)
        return retrieve_indexed_evidence(self.memory, goal, allowed_source_ids=active_ids)

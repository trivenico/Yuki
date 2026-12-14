"""Opt-in, privacy-minimizing experience ledger.

Only bounded task metadata is stored. Prompts, responses, transcripts, file
contents and user-provided free text are intentionally outside this schema.
This ledger is not a fine-tuning dataset and cannot modify model weights.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import stat
from datetime import datetime, timezone
from typing import Any

from core.json_file_store import atomic_write_json, file_lock
from core.portable_paths import ensure_private_directory

_SCHEMA_VERSION = 1
_MAX_RECORDS = 10_000
_MAX_FILE_BYTES = 5_000_000
_TASK_TYPES = frozenset({
    "coding", "research", "writing", "planning", "file_management",
    "question_answering", "workflow", "other",
})
_OUTCOMES = frozenset({"success", "partial", "failure", "user_corrected"})
_STRATEGIES = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
)


class ExperienceStoreError(ValueError):
    """Invalid experience data or unsafe store state."""


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ExperienceStoreError("experience store contains duplicate keys")
        result[key] = value
    return result


def _reject_constant(value):
    raise ExperienceStoreError("experience store contains a non-finite number")


class ExperienceStore:
    """Cross-process-safe local store for explicitly opted-in task signals."""

    def __init__(self, path: str | Path):
        if not isinstance(path, (str, Path)) or not str(path).strip():
            raise ExperienceStoreError("experience store path is required")
        requested = Path(path).expanduser().absolute()
        if requested.name in {"", ".", ".."}:
            raise ExperienceStoreError("experience store path is invalid")
        parent = ensure_private_directory(requested.parent)
        self.path = parent / requested.name
        self._validate_existing_file()

    def _validate_existing_file(self) -> None:
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return
        if (not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode)
                or info.st_nlink != 1
                or getattr(info, "st_file_attributes", 0) & 0x400):
            raise ExperienceStoreError("experience store file is unsafe")
        if info.st_size > _MAX_FILE_BYTES:
            raise ExperienceStoreError("experience store exceeds its size limit")

    def _load_unlocked(self) -> dict[str, Any]:
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        if os.name == "posix":
            flags |= getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(self.path, flags)
        except FileNotFoundError:
            return {"schema_version": _SCHEMA_VERSION, "records": []}
        except OSError as exc:
            raise ExperienceStoreError("experience store could not be opened safely") from exc
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ExperienceStoreError("experience store file is unsafe")
            if info.st_size > _MAX_FILE_BYTES:
                raise ExperienceStoreError("experience store exceeds its size limit")
            chunks = []
            remaining = _MAX_FILE_BYTES + 1
            while remaining:
                chunk = os.read(descriptor, min(65536, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            raw_bytes = b"".join(chunks)
            if len(raw_bytes) > _MAX_FILE_BYTES:
                raise ExperienceStoreError("experience store exceeds its size limit")
        finally:
            os.close(descriptor)
        try:
            raw = raw_bytes.decode("utf-8", errors="strict")
            data = json.loads(
                raw, object_pairs_hook=_reject_duplicate_keys,
                parse_constant=_reject_constant,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
            raise ExperienceStoreError("experience store contains invalid JSON") from exc
        if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
                or data.get("schema_version") != _SCHEMA_VERSION
                or not isinstance(data.get("records"), list)
                or len(data["records"]) > _MAX_RECORDS):
            raise ExperienceStoreError("experience store schema is invalid")
        return data

    @staticmethod
    def _validate_record_fields(task_type, outcome, strategy_id, user_rating):
        if not isinstance(task_type, str) or task_type not in _TASK_TYPES:
            raise ExperienceStoreError("unsupported task type")
        if not isinstance(outcome, str) or outcome not in _OUTCOMES:
            raise ExperienceStoreError("unsupported outcome")
        if not isinstance(strategy_id, str) or not _STRATEGIES.fullmatch(strategy_id):
            raise ExperienceStoreError("strategy_id must be a safe identifier")
        if user_rating is not None and (
            type(user_rating) is not int or not 1 <= user_rating <= 5
        ):
            raise ExperienceStoreError("user_rating must be an integer from 1 to 5")

    def record(
        self, *, task_type: str, outcome: str, strategy_id: str,
        allow_local_learning: bool, allow_model_training: bool = False,
        user_rating: int | None = None,
    ) -> bool:
        """Persist a minimal signal only with explicit independent consent."""
        if type(allow_local_learning) is not bool or type(allow_model_training) is not bool:
            raise ExperienceStoreError("learning consent flags must be booleans")
        if not allow_local_learning:
            return False
        self._validate_record_fields(task_type, outcome, strategy_id, user_rating)
        record = {
            "task_type": task_type,
            "outcome": outcome,
            "strategy_id": strategy_id,
            "user_rating": user_rating,
            "model_training_eligible": allow_model_training,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        with file_lock(self.path):
            self._validate_existing_file()
            data = self._load_unlocked()
            if len(data["records"]) >= _MAX_RECORDS:
                raise ExperienceStoreError("experience record limit reached")
            data["records"].append(record)
            atomic_write_json(self.path, data)
        return True

    def summary(self) -> dict[str, Any]:
        """Return aggregate counts only; never exposes individual records."""
        with file_lock(self.path):
            self._validate_existing_file()
            records = self._load_unlocked()["records"]
        by_outcome = {name: 0 for name in sorted(_OUTCOMES)}
        by_task_type: dict[str, dict[str, int]] = {}
        training_eligible = 0
        for item in records:
            if (not isinstance(item, dict)
                    or item.get("outcome") not in by_outcome
                    or item.get("task_type") not in _TASK_TYPES
                    or not isinstance(item.get("strategy_id"), str)
                    or not _STRATEGIES.fullmatch(item["strategy_id"])
                    or type(item.get("model_training_eligible")) is not bool):
                raise ExperienceStoreError("experience record is malformed")
            by_outcome[item["outcome"]] += 1
            task_counts = by_task_type.setdefault(
                item["task_type"], {name: 0 for name in sorted(_OUTCOMES)}
            )
            task_counts[item["outcome"]] += 1
            training_eligible += item["model_training_eligible"]
        return {
            "total": len(records),
            "by_outcome": by_outcome,
            "by_task_type": by_task_type,
            "training_eligible_signals": training_eligible,
            "contains_conversation_content": False,
        }

    def delete_all(self) -> None:
        """Clear the local ledger under the same cross-process lock."""
        with file_lock(self.path):
            self._validate_existing_file()
            atomic_write_json(
                self.path, {"schema_version": _SCHEMA_VERSION, "records": []}
            )

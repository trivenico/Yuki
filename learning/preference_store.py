"""Opt-in pairwise preference signals for offline evaluation.

Only bounded task/strategy identifiers are stored. Prompts, responses, files,
conversation text, and credentials are never accepted by this API. This is a
preference-data ledger, not an RLHF trainer and never updates model weights.
"""
from __future__ import annotations

import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.json_file_store import atomic_write_json, file_lock

_SCHEMA_VERSION = 2
_MAX_RECORDS = 5_000
_TASK_TYPES = frozenset({
    "coding", "research", "writing", "planning", "file_management",
    "question_answering", "workflow", "other",
})
_CRITERIA = frozenset({
    "accuracy", "clarity", "completeness", "privacy", "speed", "other",
})
_STRATEGY_ID = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")


class PreferenceStoreError(ValueError):
    """Invalid preference data or store state."""


class PreferenceStore:
    """Cross-process-safe local ledger for explicitly consented comparisons."""

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser()

    def _validate_path(self) -> None:
        """Validate the destination before a write; reads use an opened descriptor."""
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISLNK(info.st_mode):
            raise PreferenceStoreError("preference store must not be a symlink")
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PreferenceStoreError("preference store must be a regular single-link file")

    def _read_store_text(self) -> str | None:
        """Read through one verified descriptor, never by re-opening a path.

        O_NOFOLLOW closes the final-component symlink race on POSIX. fstat checks
        the opened object itself, so replacing the pathname after open cannot
        redirect this read. The private parent directory remains a prerequisite.
        """
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        if os.name == "posix":
            flags |= getattr(os, "O_NOFOLLOW", 0)
        else:
            flags |= getattr(os, "O_BINARY", 0)
            if self.path.is_symlink():
                raise PreferenceStoreError("preference store must not be a symlink")
        try:
            descriptor = os.open(self.path, flags)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise PreferenceStoreError("preference store could not be opened safely") from exc
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise PreferenceStoreError(
                    "preference store must be a regular single-link file"
                )
            if os.name == "posix":
                if info.st_uid != os.getuid():
                    raise PreferenceStoreError("preference store has an unexpected owner")
                os.fchmod(descriptor, 0o600)
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(descriptor, min(65_536, 2_000_001 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > 2_000_000:
                    raise PreferenceStoreError("preference store exceeds its size limit")
                chunks.append(chunk)
            try:
                return b"".join(chunks).decode("utf-8")
            except UnicodeDecodeError as exc:
                raise PreferenceStoreError("preference store is not valid UTF-8") from exc
        finally:
            os.close(descriptor)

    def _load_unlocked(self) -> dict[str, Any]:
        raw = self._read_store_text()
        if raw is None:
            return {"schema_version": _SCHEMA_VERSION, "records": []}
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise PreferenceStoreError("preference store contains invalid JSON") from exc
        if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
                or data.get("schema_version") not in {1, _SCHEMA_VERSION}
                or not isinstance(data.get("records"), list)
                or len(data["records"]) > _MAX_RECORDS):
            raise PreferenceStoreError("preference store schema is invalid")
        version = data["schema_version"]
        seen_event_ids: set[str] = set()
        for record in data["records"]:
            self._validate_record(record, legacy=(version == 1))
            if version == 1:
                record["source_event_id"] = None
            else:
                event_id = record.get("source_event_id")
                if event_id is not None:
                    if event_id in seen_event_ids:
                        raise PreferenceStoreError(
                            "preference store contains duplicate source event IDs"
                        )
                    seen_event_ids.add(event_id)
        data["schema_version"] = _SCHEMA_VERSION
        return data

    @staticmethod
    def _strategy(value: str, field: str) -> str:
        if not isinstance(value, str) or not _STRATEGY_ID.fullmatch(value):
            raise PreferenceStoreError(f"{field} must be a safe strategy identifier")
        return value

    @classmethod
    def _validate_record(cls, item: Any, *, legacy: bool = False) -> None:
        expected = {
            "task_type", "preferred_strategy", "rejected_strategy",
            "criterion", "model_training_eligible", "created_at",
        }
        if not legacy:
            expected.add("source_event_id")
        if not isinstance(item, dict) or set(item) != expected:
            raise PreferenceStoreError("preference record is malformed")
        if not isinstance(item["task_type"], str) or item["task_type"] not in _TASK_TYPES:
            raise PreferenceStoreError("preference record has an invalid task type")
        if not isinstance(item["criterion"], str) or item["criterion"] not in _CRITERIA:
            raise PreferenceStoreError("preference record has an invalid criterion")
        if type(item["model_training_eligible"]) is not bool:
            raise PreferenceStoreError("preference record has invalid training consent")
        preferred = cls._strategy(item["preferred_strategy"], "preferred_strategy")
        rejected = cls._strategy(item["rejected_strategy"], "rejected_strategy")
        if preferred == rejected:
            raise PreferenceStoreError("preference record contains identical strategies")
        created_at = item["created_at"]
        if not isinstance(created_at, str) or not created_at or len(created_at) > 64:
            raise PreferenceStoreError("preference record has an invalid timestamp")
        try:
            timestamp = datetime.fromisoformat(created_at)
        except ValueError as exc:
            raise PreferenceStoreError("preference record has an invalid timestamp") from exc
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise PreferenceStoreError("preference timestamp must include a timezone")
        event_id = item.get("source_event_id")
        if event_id is not None:
            if (not isinstance(event_id, str) or not event_id.strip()
                    or len(event_id) > 256
                    or any(ord(char) < 33 or ord(char) > 126 for char in event_id)):
                raise PreferenceStoreError("preference source event ID is malformed")

    def record(
        self, *, task_type: str, preferred_strategy: str,
        rejected_strategy: str, allow_local_learning: bool,
        allow_model_training: bool = False, criterion: str = "other",
        source_event_id: str | None = None,
    ) -> bool:
        """Store one comparison only when local-learning consent is explicit.

        Model-training eligibility requires a second explicit consent. It is
        metadata for a future reviewed export pipeline, not permission to train.
        """
        if type(allow_local_learning) is not bool:
            raise PreferenceStoreError("allow_local_learning must be boolean")
        if not allow_local_learning:
            return False
        if type(allow_model_training) is not bool:
            raise PreferenceStoreError("allow_model_training must be boolean")
        if not isinstance(task_type, str) or task_type not in _TASK_TYPES:
            raise PreferenceStoreError("unsupported task type")
        if not isinstance(criterion, str) or criterion not in _CRITERIA:
            raise PreferenceStoreError("unsupported comparison criterion")
        preferred = self._strategy(preferred_strategy, "preferred_strategy")
        rejected = self._strategy(rejected_strategy, "rejected_strategy")
        if preferred == rejected:
            raise PreferenceStoreError("preferred and rejected strategies must differ")
        if source_event_id is not None and (
            not isinstance(source_event_id, str) or not source_event_id.strip()
            or len(source_event_id) > 256
            or any(ord(char) < 33 or ord(char) > 126 for char in source_event_id)
        ):
            raise PreferenceStoreError("preference source event ID is malformed")
        record = {
            "task_type": task_type,
            "preferred_strategy": preferred,
            "rejected_strategy": rejected,
            "criterion": criterion,
            "model_training_eligible": allow_model_training,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_event_id": source_event_id,
        }
        with file_lock(self.path):
            self._validate_path()
            data = self._load_unlocked()
            if source_event_id is not None:
                existing = next((
                    item for item in data["records"]
                    if item.get("source_event_id") == source_event_id
                ), None)
                if existing is not None:
                    comparable = (
                        "task_type", "preferred_strategy", "rejected_strategy",
                        "criterion", "model_training_eligible",
                    )
                    if any(existing.get(key) != record[key] for key in comparable):
                        raise PreferenceStoreError(
                            "source_event_id_conflicts_with_existing_comparison"
                        )
                    return True
            if len(data["records"]) >= _MAX_RECORDS:
                raise PreferenceStoreError("preference record limit reached")
            data["records"].append(record)
            atomic_write_json(self.path, data)
        return True

    def summary(self) -> dict[str, Any]:
        """Return aggregate counts only; never expose raw comparison records."""
        with file_lock(self.path):
            records = self._load_unlocked()["records"]
        by_task_type: dict[str, int] = {}
        wins: dict[str, int] = {}
        eligible = 0
        for item in records:
            self._validate_record(item)
            preferred = item["preferred_strategy"]
            by_task_type[item["task_type"]] = by_task_type.get(item["task_type"], 0) + 1
            wins[preferred] = wins.get(preferred, 0) + 1
            eligible += item["model_training_eligible"] is True
        return {
            "total_comparisons": len(records),
            "by_task_type": dict(sorted(by_task_type.items())),
            "preferred_strategy_counts": dict(sorted(wins.items())),
            "training_eligible_comparisons": eligible,
            "contains_conversation_content": False,
            "trains_models": False,
        }

    def strategy_performance(self, task_type: str) -> list[dict[str, Any]]:
        """Return aggregate pairwise outcomes for one task family.

        A preferred strategy receives one win and a rejected strategy one loss
        per comparison. Only identifiers and counts leave this method; no raw
        comparison records or user content are returned.
        """
        if not isinstance(task_type, str) or task_type not in _TASK_TYPES:
            raise PreferenceStoreError("unsupported task type")
        with file_lock(self.path):
            records = self._load_unlocked()["records"]
        totals: dict[str, dict[str, int]] = {}
        for item in records:
            if item["task_type"] != task_type:
                continue
            preferred = item["preferred_strategy"]
            rejected = item["rejected_strategy"]
            totals.setdefault(preferred, {"wins": 0, "losses": 0})
            totals.setdefault(rejected, {"wins": 0, "losses": 0})
            totals[preferred]["wins"] += 1
            totals[rejected]["losses"] += 1
        result = []
        for strategy_id, counts in totals.items():
            samples = counts["wins"] + counts["losses"]
            result.append({
                "strategy_id": strategy_id,
                "wins": counts["wins"],
                "losses": counts["losses"],
                "sample_count": samples,
                "score": counts["wins"] / samples if samples else 0.0,
            })
        return sorted(result, key=lambda item: item["strategy_id"])

    def delete_all(self) -> None:
        """Erase all local preference records; call when consent is revoked."""
        with file_lock(self.path):
            self._validate_path()
            atomic_write_json(self.path, {"schema_version": _SCHEMA_VERSION, "records": []})

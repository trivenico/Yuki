"""Opt-in, privacy-minimizing experience ledger.

This records structured task outcomes, not conversation transcripts. It is a
learning signal for retrieval/strategy analysis, not a model-training dataset.
"""
from __future__ import annotations

import re
import os
import stat
from pathlib import Path
from typing import Any

from core.json_file_store import atomic_write_json, file_lock, strict_json_loads

_SCHEMA_VERSION = 2
_MAX_RECORDS = 10_000
_TASK_TYPES = frozenset({
    "coding", "research", "writing", "planning", "file_management",
    "question_answering", "workflow", "other",
})
_OUTCOMES = frozenset({"success", "partial", "failure", "user_corrected"})
_STRATEGIES = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
_SECRET_PATTERNS = (
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"(?i)\b(password|api[_-]?key|access[_-]?token)\s*[:=]"),
)


class ExperienceStoreError(ValueError):
    """Invalid experience data or store state."""


class ExperienceStore:
    """Cross-process-safe local store for explicitly opted-in task signals."""

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser()

    def _validate_store_path(self) -> None:
        if self.path.is_symlink():
            raise ExperienceStoreError("experience store must not be a symlink")
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ExperienceStoreError("experience store must be a regular single-link file")
        if os.name == "posix":
            os.chmod(self.path, 0o600)

    def _load_unlocked(self) -> dict[str, Any]:
        self._validate_store_path()
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {"schema_version": _SCHEMA_VERSION, "records": []}
        except OSError as exc:
            raise ExperienceStoreError("experience store could not be read") from exc
        if len(raw.encode("utf-8")) > 5_000_000:
            raise ExperienceStoreError("experience store exceeds its size limit")
        try:
            data = strict_json_loads(raw)
        except (ValueError, RecursionError) as exc:
            raise ExperienceStoreError("experience store contains invalid JSON") from exc
        if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
                or data.get("schema_version") not in {1, _SCHEMA_VERSION}
                or not isinstance(data.get("records"), list)
                or len(data["records"]) > _MAX_RECORDS):
            raise ExperienceStoreError("experience store schema is invalid")
        version = data["schema_version"]
        seen_event_ids: set[str] = set()
        for item in data["records"]:
            if not isinstance(item, dict):
                raise ExperienceStoreError("experience record is malformed")
            if version == 1:
                item["source_event_id"] = None
            event_id = item.get("source_event_id")
            if event_id is not None:
                if (not isinstance(event_id, str) or not event_id
                        or len(event_id) > 256
                        or any(ord(char) < 33 or ord(char) > 126 for char in event_id)
                        or event_id in seen_event_ids):
                    raise ExperienceStoreError("experience source event ID is malformed or duplicated")
                seen_event_ids.add(event_id)
        data["schema_version"] = _SCHEMA_VERSION
        return data

    @staticmethod
    def _validate_text(value: str, field: str, maximum: int) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > maximum:
            raise ExperienceStoreError(f"{field} must be non-empty and bounded")
        value = value.strip()
        if any(pattern.search(value) for pattern in _SECRET_PATTERNS):
            raise ExperienceStoreError(f"{field} appears to contain a secret")
        return value

    def record(
        self, *, task_type: str, outcome: str, strategy_id: str,
        allow_local_learning: bool, allow_model_training: bool = False,
        user_rating: int | None = None, source_event_id: str | None = None,
    ) -> bool:
        """Persist a minimal signal only under explicit local-learning consent.

        Model-training eligibility is recorded only when both local-learning
        and model-training consent are explicitly true. No prompt, response,
        file content, conversation, or task result is copied.
        """
        if type(allow_local_learning) is not bool:
            raise ExperienceStoreError("allow_local_learning must be boolean")
        if not allow_local_learning:
            return False
        if type(allow_model_training) is not bool:
            raise ExperienceStoreError("allow_model_training must be boolean")
        if (not isinstance(task_type, str) or task_type not in _TASK_TYPES
                or not isinstance(outcome, str) or outcome not in _OUTCOMES):
            raise ExperienceStoreError("unsupported task type or outcome")
        if not isinstance(strategy_id, str) or not _STRATEGIES.fullmatch(strategy_id):
            raise ExperienceStoreError("strategy_id must be a safe identifier")
        if user_rating is not None and (
            isinstance(user_rating, bool) or not isinstance(user_rating, int)
            or not 1 <= user_rating <= 5
        ):
            raise ExperienceStoreError("user_rating must be an integer from 1 to 5")
        if source_event_id is not None:
            if (not isinstance(source_event_id, str) or not source_event_id.strip()
                    or len(source_event_id) > 256
                    or any(ord(char) < 33 or ord(char) > 126 for char in source_event_id.strip())):
                raise ExperienceStoreError("source_event_id must be a bounded printable identifier")
            source_event_id = source_event_id.strip()
        from datetime import datetime, timezone
        record = {
            "task_type": task_type,
            "outcome": outcome,
            "strategy_id": strategy_id,
            "user_rating": user_rating,
            "model_training_eligible": allow_model_training,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_event_id": source_event_id,
        }
        with file_lock(self.path):
            self._validate_store_path()
            data = self._load_unlocked()
            if source_event_id is not None:
                existing = next(
                    (item for item in data["records"]
                     if item.get("source_event_id") == source_event_id),
                    None,
                )
                if existing is not None:
                    comparable = (
                        "task_type", "outcome", "strategy_id", "user_rating",
                        "model_training_eligible",
                    )
                    if any(existing.get(key) != record[key] for key in comparable):
                        raise ExperienceStoreError(
                            "source_event_id_conflicts_with_existing_signal"
                        )
                    return True
            if len(data["records"]) >= _MAX_RECORDS:
                raise ExperienceStoreError("experience record limit reached")
            data["records"].append(record)
            atomic_write_json(self.path, data)
        return True

    def summary(self) -> dict[str, Any]:
        """Return validated aggregate counts only; never expose underlying records."""
        with file_lock(self.path):
            records = self._load_unlocked()["records"]
        by_outcome = {name: 0 for name in sorted(_OUTCOMES)}
        by_task_type: dict[str, dict[str, int]] = {}
        training_eligible = 0
        rating_distribution = {str(value): 0 for value in range(1, 6)}
        rating_sum = 0
        expected_fields = {
            "task_type", "outcome", "strategy_id", "user_rating",
            "model_training_eligible", "created_at", "source_event_id",
        }
        for item in records:
            if (not isinstance(item, dict) or set(item) != expected_fields
                    or item.get("outcome") not in by_outcome
                    or item.get("task_type") not in _TASK_TYPES
                    or not isinstance(item.get("strategy_id"), str)
                    or not _STRATEGIES.fullmatch(item["strategy_id"])
                    or type(item.get("model_training_eligible")) is not bool
                    or not isinstance(item.get("created_at"), str)
                    or not item["created_at"] or len(item["created_at"]) > 64):
                raise ExperienceStoreError("experience record is malformed")
            event_id = item.get("source_event_id")
            if event_id is not None and (
                not isinstance(event_id, str) or not event_id
                or len(event_id) > 256
                or any(ord(char) < 33 or ord(char) > 126 for char in event_id)
            ):
                raise ExperienceStoreError("experience source event ID is malformed")
            rating = item.get("user_rating")
            if rating is not None and (
                type(rating) is not int or not 1 <= rating <= 5
            ):
                raise ExperienceStoreError("experience record rating is malformed")
            if rating is not None:
                rating_distribution[str(rating)] += 1
                rating_sum += rating
            by_outcome[item["outcome"]] += 1
            task_counts = by_task_type.setdefault(
                item["task_type"], {name: 0 for name in sorted(_OUTCOMES)}
            )
            task_counts[item["outcome"]] += 1
            training_eligible += item.get("model_training_eligible") is True
        return {
            "total": len(records),
            "by_outcome": by_outcome,
            "by_task_type": by_task_type,
            "training_eligible_signals": training_eligible,
            "human_feedback": {
                "rating_count": sum(rating_distribution.values()),
                "average_rating": (
                    round(rating_sum / sum(rating_distribution.values()), 2)
                    if rating_sum else None
                ),
                "rating_distribution": rating_distribution,
            },
            "contains_conversation_content": False,
        }

    def strategy_performance(self, task_type: str) -> list[dict[str, Any]]:
        """Return aggregate strategy outcomes for one bounded task family."""
        if not isinstance(task_type, str) or task_type not in _TASK_TYPES:
            raise ExperienceStoreError("unsupported task type")
        with file_lock(self.path):
            records = self._load_unlocked()["records"]
        totals: dict[str, dict[str, int]] = {}
        for item in records:
            if item["task_type"] != task_type or item["strategy_id"] == "user_feedback_v1":
                continue
            strategy = item["strategy_id"]
            counts = totals.setdefault(
                strategy, {name: 0 for name in sorted(_OUTCOMES)},
            )
            counts[item["outcome"]] += 1
        results = []
        for strategy, counts in sorted(totals.items()):
            sample_count = sum(counts.values())
            score = (
                counts["success"] + 0.5 * counts["partial"]
            ) / max(1, sample_count)
            # Conservative uncertainty penalty is a ranking heuristic, not a
            # calibrated confidence interval or guarantee of future success.
            uncertainty = 1.96 * (
                score * (1.0 - score) / max(1, sample_count)
            ) ** 0.5
            results.append({
                "strategy_id": strategy,
                "outcomes": counts,
                "sample_count": sample_count,
                "score": round(score, 4),
                "conservative_score": round(max(0.0, score - uncertainty), 4),
            })
        return results

    def delete_all(self) -> None:
        """Delete the local ledger under the same cross-process lock."""
        with file_lock(self.path):
            self._validate_store_path()
            atomic_write_json(self.path, {"schema_version": _SCHEMA_VERSION, "records": []})

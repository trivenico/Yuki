"""Explicit, separate owner consent for local adaptation and model training."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from core.json_file_store import atomic_write_json, file_lock

_SCHEMA_VERSION = 1


class LearningConsentError(ValueError):
    """Invalid or unavailable learning-consent state."""


class LearningConsentStore:
    """Cross-process-safe consent flags keyed by a one-way owner digest."""

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser()

    @staticmethod
    def _owner_key(owner_id: str) -> str:
        if (not isinstance(owner_id, str) or not owner_id.strip()
                or len(owner_id) > 256
                or any(ord(char) < 32 or ord(char) == 127 for char in owner_id)):
            raise LearningConsentError("owner_id_invalid")
        return hashlib.sha256(owner_id.encode("utf-8")).hexdigest()

    def _load_unlocked(self) -> dict[str, Any]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {"schema_version": _SCHEMA_VERSION, "owners": {}}
        except OSError as exc:
            raise LearningConsentError("learning_consent_unavailable") from exc
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise LearningConsentError("learning_consent_invalid") from exc
        if (not isinstance(data, dict) or data.get("schema_version") != _SCHEMA_VERSION
                or not isinstance(data.get("owners"), dict)):
            raise LearningConsentError("learning_consent_invalid")
        for key, value in data["owners"].items():
            if (not isinstance(key, str) or len(key) != 64
                    or not isinstance(value, dict)
                    or set(value) != {"local_learning", "model_training"}
                    or type(value["local_learning"]) is not bool
                    or type(value["model_training"]) is not bool
                    or value["model_training"] and not value["local_learning"]):
                raise LearningConsentError("learning_consent_invalid")
        return data

    def get(self, owner_id: str) -> tuple[bool, bool]:
        key = self._owner_key(owner_id)
        with file_lock(self.path):
            value = self._load_unlocked()["owners"].get(key, {})
        return value.get("local_learning", False), value.get("model_training", False)

    def set(
        self, owner_id: str, *, local_learning: bool,
        model_training: bool, confirm: bool,
    ) -> tuple[bool, bool]:
        if (type(local_learning) is not bool or type(model_training) is not bool
                or confirm is not True):
            raise LearningConsentError("explicit_learning_consent_required")
        if model_training and not local_learning:
            raise LearningConsentError("model_training_requires_local_learning")
        key = self._owner_key(owner_id)
        with file_lock(self.path):
            data = self._load_unlocked()
            data["owners"][key] = {
                "local_learning": local_learning,
                "model_training": model_training,
            }
            atomic_write_json(self.path, data)
        return local_learning, model_training

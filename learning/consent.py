"""Explicit, separate owner consent for local adaptation and model training."""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any

from core.json_file_store import atomic_write_json, file_lock

_SCHEMA_VERSION = 2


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

    def _validate_path(self) -> None:
        if self.path.is_symlink():
            raise LearningConsentError("learning_consent_path_unsafe")
        try:
            info = self.path.lstat()
        except FileNotFoundError:
            return
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise LearningConsentError("learning_consent_path_unsafe")
        if os.name == "posix":
            os.chmod(self.path, 0o600)

    def _read_store_text(self) -> str | None:
        """Read one opened object and validate it before consuming bytes."""
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        if os.name == "posix":
            flags |= getattr(os, "O_NOFOLLOW", 0)
        else:
            flags |= getattr(os, "O_BINARY", 0)
            if self.path.is_symlink():
                raise LearningConsentError("learning_consent_path_unsafe")
        try:
            descriptor = os.open(self.path, flags)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise LearningConsentError("learning_consent_unavailable") from exc
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise LearningConsentError("learning_consent_path_unsafe")
            if os.name == "posix":
                if info.st_uid != os.getuid():
                    raise LearningConsentError("learning_consent_path_unsafe")
                os.fchmod(descriptor, 0o600)
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = os.read(descriptor, min(65_536, 1000000+1-total))
                if not chunk:
                    break
                total += len(chunk)
                if total > 1000000:
                    raise LearningConsentError("learning_consent_size_limit")
                chunks.append(chunk)
            try:
                return b"".join(chunks).decode("utf-8")
            except UnicodeDecodeError as exc:
                raise LearningConsentError("learning_consent_invalid") from exc
        finally:
            os.close(descriptor)

    def _load_unlocked(self) -> dict[str, Any]:
        raw = self._read_store_text()
        if raw is None:
            return {"schema_version": _SCHEMA_VERSION, "owners": {}}
        if len(raw.encode("utf-8")) > 1_000_000:
            raise LearningConsentError("learning_consent_size_limit")
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise LearningConsentError("learning_consent_invalid") from exc
        if (not isinstance(data, dict) or type(data.get("schema_version")) is not int
                or data.get("schema_version") not in {1, _SCHEMA_VERSION}
                or not isinstance(data.get("owners"), dict)):
            raise LearningConsentError("learning_consent_invalid")
        legacy_schema = data["schema_version"] == 1
        if len(data["owners"]) > 100_000:
            raise LearningConsentError("learning_consent_size_limit")
        for key, value in data["owners"].items():
            if (not isinstance(key, str) or len(key) != 64
                    or not re.fullmatch(r"[0-9a-f]{64}", key)
                or not isinstance(value, dict)
                    or set(value) != ({"local_learning", "model_training"} if legacy_schema else
                                      {"local_learning", "model_training", "consent_epoch"})
                    or type(value["local_learning"]) is not bool
                    or type(value["model_training"]) is not bool
                    or value["model_training"] and not value["local_learning"]
                    or (not legacy_schema and (type(value["consent_epoch"]) is not int
                                               or value["consent_epoch"] < 0))):
                raise LearningConsentError("learning_consent_invalid")
            if legacy_schema:
                value["consent_epoch"] = 0
        data["schema_version"] = _SCHEMA_VERSION
        return data

    def get_state(self, owner_id: str) -> tuple[bool, bool, int]:
        key = self._owner_key(owner_id)
        with file_lock(self.path):
            value = self._load_unlocked()["owners"].get(key, {})
        return (
            value.get("local_learning", False),
            value.get("model_training", False),
            value.get("consent_epoch", 0),
        )

    def get(self, owner_id: str) -> tuple[bool, bool]:
        local, training, _epoch = self.get_state(owner_id)
        return local, training

    def delete(self, owner_id: str) -> bool:
        """Revoke one owner while retaining a minimal epoch tombstone to block stale replay."""
        key = self._owner_key(owner_id)
        with file_lock(self.path):
            data = self._load_unlocked()
            previous = data["owners"].get(key, {})
            epoch = previous.get("consent_epoch", 0) + 1
            data["owners"][key] = {
                "local_learning": False,
                "model_training": False,
                "consent_epoch": epoch,
            }
            atomic_write_json(self.path, data)
        return True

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
            previous = data["owners"].get(key, {})
            data["owners"][key] = {
                "local_learning": local_learning,
                "model_training": model_training,
                "consent_epoch": previous.get("consent_epoch", 0) + 1,
            }
            data["schema_version"] = _SCHEMA_VERSION
            atomic_write_json(self.path, data)
        return local_learning, model_training

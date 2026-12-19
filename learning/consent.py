"""Persistent, owner-scoped consent for local learning and model training.

The two permissions are independent and default to disabled. This store never
infers consent from activity, memory settings, provider settings or task outcomes.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from threading import RLock
from typing import Any

from core.json_file_store import atomic_write_json, file_lock
from core.secure_local_files import LocalFileTooLargeError, read_bounded_regular_file

_MAX_BYTES = 1024 * 1024
_SCOPES = frozenset({"local_learning", "model_training"})
_OWNER_KEY_LENGTH = 64


class LearningConsentError(ValueError):
    """Invalid or unreadable learning consent state."""


class LearningConsentStore:
    """Store separate owner permissions; absent state always means disabled."""

    def __init__(self, path: str | Path):
        if not isinstance(path, (str, Path)) or not str(path).strip():
            raise LearningConsentError("learning consent path is required")
        self.path = Path(path).expanduser().absolute()
        self._lock = RLock()

    @staticmethod
    def _owner_key(owner_id: str) -> str:
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
            raise LearningConsentError("valid owner identity is required")
        return hashlib.sha256(owner_id.encode("utf-8")).hexdigest()

    def _load(self) -> dict[str, dict[str, bool]]:
        try:
            payload = read_bounded_regular_file(
                self.path, max_bytes=_MAX_BYTES, missing_ok=True
            )
        except LocalFileTooLargeError as exc:
            raise LearningConsentError("learning consent state exceeds its size limit") from exc
        except OSError as exc:
            raise LearningConsentError("learning consent state cannot be read safely") from exc
        if payload is None:
            return {}

        def reject_duplicates(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise LearningConsentError("duplicate consent key")
                result[key] = value
            return result

        def reject_constant(_value):
            raise LearningConsentError("non-finite consent value")

        try:
            state = json.loads(
                payload.decode("utf-8", errors="strict"),
                object_pairs_hook=reject_duplicates,
                parse_constant=reject_constant,
            )
        except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, LearningConsentError) as exc:
            raise LearningConsentError("learning consent state is corrupt") from exc

        if not isinstance(state, dict):
            raise LearningConsentError("learning consent state has invalid structure")
        for owner_key, permissions in state.items():
            if (not isinstance(owner_key, str) or len(owner_key) != _OWNER_KEY_LENGTH
                    or any(char not in "0123456789abcdef" for char in owner_key)
                    or not isinstance(permissions, dict)
                    or set(permissions) != _SCOPES
                    or any(type(value) is not bool for value in permissions.values())):
                raise LearningConsentError("learning consent state has invalid structure")
        return state

    def status(self, owner_id: str) -> dict[str, bool]:
        key = self._owner_key(owner_id)
        with self._lock, file_lock(self.path):
            permissions = self._load().get(key, {})
            return {
                "local_learning": permissions.get("local_learning", False),
                "model_training": permissions.get("model_training", False),
            }

    def set_enabled(self, owner_id: str, scope: str, enabled: bool) -> dict[str, bool]:
        if scope not in _SCOPES:
            raise LearningConsentError("unsupported learning consent scope")
        if type(enabled) is not bool:
            raise LearningConsentError("consent decision must be an exact boolean")
        key = self._owner_key(owner_id)
        with self._lock, file_lock(self.path):
            state = self._load()
            current = state.get(key, {
                "local_learning": False, "model_training": False,
            })
            current[scope] = enabled
            state[key] = current
            atomic_write_json(self.path, state)
            return dict(current)

    def record_if_enabled(self, owner_id: str, recorder: Any) -> bool:
        """Run one bounded ledger write while holding the cross-process consent lock.

        This serializes recording with consent changes: if revocation commits first,
        no new record is written; if the record commits first, it was authorized by
        the consent state that preceded revocation.
        """
        if not callable(recorder):
            raise LearningConsentError("recorder must be callable")
        key = self._owner_key(owner_id)
        with self._lock, file_lock(self.path):
            permissions = self._load().get(key, {})
            if permissions.get("local_learning", False) is not True:
                return False
            return recorder(
                allow_local_learning=True,
                allow_model_training=permissions.get("model_training", False) is True,
            )

    def revoke_all(self, owner_id: str) -> dict[str, bool]:
        key = self._owner_key(owner_id)
        with self._lock, file_lock(self.path):
            state = self._load()
            state[key] = {"local_learning": False, "model_training": False}
            atomic_write_json(self.path, state)
            return dict(state[key])


class OwnerLearningService:
    """Owner-bound facade that always reads current consent before recording."""

    def __init__(self, root: str | Path, owner_id: str):
        if not isinstance(owner_id, str) or not owner_id.strip() or len(owner_id) > 256:
            raise LearningConsentError("valid owner identity is required")
        from core.portable_paths import ensure_private_directory

        owner_namespace = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
        self.root = ensure_private_directory(
            Path(root).expanduser().absolute() / owner_namespace
        )
        self.owner_id = owner_id
        self.consent = LearningConsentStore(self.root / "consent.json")
        from learning.experience_store import ExperienceStore
        self.experiences = ExperienceStore(self.root / "experiences.json")

    def status(self) -> dict[str, bool]:
        return self.consent.status(self.owner_id)

    def set_consent(self, scope: str, enabled: bool) -> dict[str, bool]:
        return self.consent.set_enabled(self.owner_id, scope, enabled)

    def record(self, *, task_type: str, outcome: str, strategy_id: str,
               user_rating: int | None = None) -> bool:
        return self.consent.record_if_enabled(
            self.owner_id,
            lambda allow_local_learning, allow_model_training: self.experiences.record(
                task_type=task_type,
                outcome=outcome,
                strategy_id=strategy_id,
                user_rating=user_rating,
                allow_local_learning=allow_local_learning,
                allow_model_training=allow_model_training,
            ),
        )

    def summary(self) -> dict[str, Any]:
        result = self.experiences.summary()
        result["consent"] = self.status()
        return result

    def delete_history(self) -> None:
        self.experiences.delete_all()

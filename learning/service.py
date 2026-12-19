"""Owner-isolated consent and experience ledger composition."""
from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import Any

from core.portable_paths import ensure_private_directory
from learning.consent import LearningConsentStore
from learning.experience_store import ExperienceStore
from learning.insight_engine import analyze_experience_summary


class OwnerLearningService:
    """Keep consent and structured task signals isolated by authenticated owner."""

    def __init__(self, root: str | Path, consent_store: LearningConsentStore | None = None):
        requested = Path(root).expanduser()
        if requested.is_symlink():
            raise ValueError("learning_root_must_not_be_symlink")
        self.root = ensure_private_directory(requested)
        if self.root.is_symlink() or not self.root.is_dir():
            raise ValueError("learning_root_unsafe")
        if os.name == "posix":
            self.root.chmod(0o700)
            info = self.root.stat()
            if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise ValueError("learning_root_permissions_unsafe")
        self.consent_store = consent_store or LearningConsentStore(self.root / "consent.json")

    @staticmethod
    def _owner_id(owner: Any) -> str:
        value = getattr(owner, "user_id", owner)
        if (not isinstance(value, str) or not value.strip() or len(value) > 256
                or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError("learning_owner_invalid")
        return value

    def consent_for_owner(self, owner_id: str) -> tuple[bool, bool]:
        return self.consent_store.get(self._owner_id(owner_id))

    def get_consent(self, owner: Any) -> dict[str, bool]:
        local, training = self.consent_for_owner(self._owner_id(owner))
        return {"local_learning": local, "model_training": training}

    def set_consent(
        self, owner: Any, *, local_learning: bool,
        model_training: bool, confirm: bool,
    ) -> dict[str, bool]:
        local, training = self.consent_store.set(
            self._owner_id(owner), local_learning=local_learning,
            model_training=model_training, confirm=confirm,
        )
        return {"local_learning": local, "model_training": training}

    def experience_store_for_owner(self, owner_id: str) -> ExperienceStore:
        key = hashlib.sha256(self._owner_id(owner_id).encode("utf-8")).hexdigest()
        requested = self.root / "owners" / key
        if requested.is_symlink():
            raise RuntimeError("learning_owner_namespace_unsafe")
        namespace = ensure_private_directory(requested)
        if namespace.is_symlink() or not namespace.is_dir():
            raise RuntimeError("learning_owner_namespace_unsafe")
        if os.name == "posix":
            namespace.chmod(0o700)
        return ExperienceStore(namespace / "experiences.json")

    def record_task_outcome(self, owner_id: str, outcome: str) -> bool:
        local, training = self.consent_for_owner(owner_id)
        if not local:
            return False
        return self.experience_store_for_owner(owner_id).record(
            task_type="workflow", outcome=outcome,
            strategy_id="task_runtime_v1",
            allow_local_learning=local,
            allow_model_training=training,
        )

    def record_user_feedback(
        self, owner: Any, *, task_type: str, outcome: str, rating: int,
    ) -> bool:
        """Record an explicit, content-free human rating under owner consent."""
        owner_id = self._owner_id(owner)
        local, training = self.consent_for_owner(owner_id)
        if not local:
            return False
        return self.experience_store_for_owner(owner_id).record(
            task_type=task_type, outcome=outcome,
            strategy_id="user_feedback_v1",
            allow_local_learning=True,
            allow_model_training=training,
            user_rating=rating,
        )

    def summary(self, owner: Any) -> dict[str, Any]:
        return self.experience_store_for_owner(self._owner_id(owner)).summary()

    def insights(
        self, owner: Any, *, min_samples: int = 5,
        failure_threshold: float = 0.4,
    ) -> list[dict[str, Any]]:
        insights = analyze_experience_summary(
            self.summary(owner), min_samples=min_samples,
            failure_threshold=failure_threshold,
        )
        return [
            {
                "task_type": item.task_type,
                "sample_count": item.sample_count,
                "failure_count": item.failure_count,
                "failure_rate": item.failure_rate,
                "recommendation": item.recommendation,
            }
            for item in insights
        ]

    def delete_all(self, owner: Any) -> None:
        self.experience_store_for_owner(self._owner_id(owner)).delete_all()

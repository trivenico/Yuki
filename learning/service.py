"""Owner-isolated consent and experience ledger composition."""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from core.portable_paths import ensure_private_directory
from learning.consent import LearningConsentStore
from learning.experience_store import ExperienceStore


class OwnerLearningService:
    """Keep consent and structured task signals isolated by authenticated owner."""

    def __init__(self, root: str | Path, consent_store: LearningConsentStore | None = None):
        self.root = ensure_private_directory(Path(root).expanduser())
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
        namespace = ensure_private_directory(self.root / "owners" / key)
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

    def summary(self, owner: Any) -> dict[str, Any]:
        return self.experience_store_for_owner(self._owner_id(owner)).summary()

    def delete_all(self, owner: Any) -> None:
        self.experience_store_for_owner(self._owner_id(owner)).delete_all()

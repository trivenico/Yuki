"""Owner-isolated consent and experience ledger composition."""
from __future__ import annotations

import hashlib
from contextlib import nullcontext
import os
import stat
from pathlib import Path
from typing import Any

from core.portable_paths import ensure_private_directory
from core.json_file_store import atomic_write_json, file_lock
from learning.consent import LearningConsentStore
from learning.experience_store import ExperienceStore
from learning.preference_store import PreferenceStore
from learning.insight_engine import analyze_experience_summary


class OwnerLearningService:
    """Keep consent and structured task signals isolated by authenticated owner."""

    def __init__(self, root: str | Path, consent_store: LearningConsentStore | None = None, *, work_fence_store: Any | None = None):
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
        if work_fence_store is not None and not callable(getattr(work_fence_store, "is_owner_work_fenced", None)):
            raise TypeError("work_fence_store_must_verify_durable_owner_fences")
        self.work_fence_store = work_fence_store

    def _owner_work_guard(self, owner_id: str):
        """Serialize bounded learning operations against the canonical erasure fence."""
        store = self.work_fence_store
        if store is None:
            return nullcontext()
        guard = getattr(store, "owner_work_write_guard", None)
        if not callable(guard):
            raise RuntimeError("learning_work_fence_guard_unavailable")
        return guard(owner_id=self._owner_id(owner_id))

    @staticmethod
    def _owner_id(owner: Any) -> str:
        value = getattr(owner, "user_id", owner)
        if (not isinstance(value, str) or not value.strip() or len(value) > 256
                or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError("learning_owner_invalid")
        return value

    def _tombstone_path(self, owner_id: str) -> Path:
        return self._owner_namespace(owner_id) / ".erased.json"

    def _is_erased(self, owner_id: str) -> bool:
        path = self._tombstone_path(owner_id)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return False
        except OSError as exc:
            raise RuntimeError("learning_erasure_tombstone_unreadable") from exc
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_size > 4096):
            raise RuntimeError("learning_erasure_tombstone_unsafe")
        if os.name == "posix":
            os.chmod(path, 0o600)
        flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
        if os.name == "posix":
            flags |= getattr(os, "O_NOFOLLOW", 0)
        try:
            descriptor = os.open(path, flags)
            with os.fdopen(descriptor, "rb") as stream:
                opened = os.fstat(stream.fileno())
                if not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1:
                    raise RuntimeError("learning_erasure_tombstone_unsafe")
                raw_bytes = stream.read(4097)
            if len(raw_bytes) > 4096:
                raise RuntimeError("learning_erasure_tombstone_unsafe")
            raw = raw_bytes.decode("utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise RuntimeError("learning_erasure_tombstone_unreadable") from exc
        import json
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, RecursionError) as exc:
            raise RuntimeError("learning_erasure_tombstone_invalid") from exc
        key = hashlib.sha256(self._owner_id(owner_id).encode("utf-8")).hexdigest()
        if (not isinstance(data, dict) or data.get("owner_key") != key
                or not isinstance(data.get("request_id"), str) or not data["request_id"]):
            raise RuntimeError("learning_erasure_tombstone_invalid")
        return True

    def _assert_not_erased(self, owner_id: str) -> None:
        if self._is_erased(owner_id):
            raise PermissionError("owner_learning_erased")

    def consent_for_owner(self, owner_id: str) -> tuple[bool, bool]:
        owner_id = self._owner_id(owner_id)
        if self._is_erased(owner_id):
            return False, False
        return self.consent_store.get(owner_id)

    def get_consent(self, owner: Any) -> dict[str, bool]:
        owner_id = self._owner_id(owner)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            with self._owner_work_guard(owner_id):
                local, training = self.consent_for_owner(owner_id)
                return {"local_learning": local, "model_training": training}

    def set_consent(
        self, owner: Any, *, local_learning: bool,
        model_training: bool, confirm: bool,
    ) -> dict[str, bool]:
        owner_id = self._owner_id(owner)
        # Serialize consent transitions with every learning write for this owner.
        # Without this lifecycle lock, a writer could pass its consent check,
        # race with revocation + erasure, and recreate a signal after deletion.
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            with self._owner_work_guard(owner_id):
                self._assert_not_erased(owner_id)
                previous = self.consent_store.get(owner_id)
                local, training = self.consent_store.set(
                    owner_id, local_learning=local_learning,
                    model_training=model_training, confirm=confirm,
                )
                if ((previous[0] and not local_learning)
                        or (previous[1] and not model_training)):
                    # Revoke first so subsequent writes are denied even if erasure fails.
                    self._delete_all_unlocked(owner_id)
            return {"local_learning": local, "model_training": training}

    def _owner_namespace(self, owner_id: str) -> Path:
        key = hashlib.sha256(self._owner_id(owner_id).encode("utf-8")).hexdigest()
        requested = self.root / "owners" / key
        if requested.is_symlink():
            raise RuntimeError("learning_owner_namespace_unsafe")
        namespace = ensure_private_directory(requested)
        if namespace.is_symlink() or not namespace.is_dir():
            raise RuntimeError("learning_owner_namespace_unsafe")
        if os.name == "posix":
            namespace.chmod(0o700)
        return namespace

    def _experience_store_for_owner(self, owner_id: str) -> ExperienceStore:
        return ExperienceStore(self._owner_namespace(owner_id) / "experiences.json")

    def _preference_store_for_owner(self, owner_id: str) -> PreferenceStore:
        return PreferenceStore(self._owner_namespace(owner_id) / "preferences.json")

    def record_task_outcome(
        self, owner_id: str, outcome: str, *, source_event_id: str | None = None,
    ) -> bool:
        owner_id = self._owner_id(owner_id)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            with self._owner_work_guard(owner_id):
                self._assert_not_erased(owner_id)
                local, training = self.consent_store.get(owner_id)
                if not local:
                    return False
                return self._experience_store_for_owner(owner_id).record(
                    task_type="workflow", outcome=outcome,
                    strategy_id="task_runtime_v1",
                    allow_local_learning=local,
                    allow_model_training=training,
                    source_event_id=source_event_id,
                )

    def record_user_feedback(
        self, owner: Any, *, task_type: str, outcome: str, rating: int,
        source_event_id: str | None = None,
    ) -> bool:
        """Record an explicit, content-free human rating under owner consent."""
        owner_id = self._owner_id(owner)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            with self._owner_work_guard(owner_id):
                self._assert_not_erased(owner_id)
                local, training = self.consent_for_owner(owner_id)
                if not local:
                    return False
                return self._experience_store_for_owner(owner_id).record(
                    task_type=task_type, outcome=outcome,
                    strategy_id="user_feedback_v1",
                    allow_local_learning=True,
                    allow_model_training=training,
                    user_rating=rating,
                    source_event_id=source_event_id,
                )

    def summary(self, owner: Any) -> dict[str, Any]:
        owner_id = self._owner_id(owner)
        # Make aggregate reads linearizable with consent revocation and erasure.
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            with self._owner_work_guard(owner_id):
                if self._is_erased(owner_id) or not self.consent_store.get(owner_id)[0]:
                    return {
                        "total": 0,
                        "by_outcome": {"failure": 0, "partial": 0, "success": 0, "user_corrected": 0},
                        "by_task_type": {},
                        "training_eligible_signals": 0,
                        "contains_conversation_content": False,
                    }
                return self._experience_store_for_owner(owner_id).summary()

    def record_preference(
        self, owner_id: str, *, task_type: str, preferred_strategy: str,
        rejected_strategy: str, criterion: str = "other",
        source_event_id: str | None = None,
    ) -> bool:
        owner_id = self._owner_id(owner_id)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            with self._owner_work_guard(owner_id):
                self._assert_not_erased(owner_id)
                local, training = self.consent_for_owner(owner_id)
                if not local:
                    return False
                return self._preference_store_for_owner(owner_id).record(
                    task_type=task_type, preferred_strategy=preferred_strategy,
                    rejected_strategy=rejected_strategy, criterion=criterion,
                    allow_local_learning=local, allow_model_training=training,
                    source_event_id=source_event_id,
                )

    def record_strategy_outcome(
        self, owner: Any, *, task_type: str, strategy_id: str, outcome: str,
        source_event_id: str | None = None,
    ) -> bool:
        """Record bounded strategy performance only after task commit."""
        owner_id = self._owner_id(owner)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            with self._owner_work_guard(owner_id):
                self._assert_not_erased(owner_id)
                local, training = self.consent_for_owner(owner_id)
                if not local:
                    return False
                return self._experience_store_for_owner(owner_id).record(
                    task_type=task_type, outcome=outcome, strategy_id=strategy_id,
                    allow_local_learning=local, allow_model_training=training,
                    source_event_id=source_event_id,
                )

    def strategy_recommendation(
        self, owner: Any, *, task_type: str, min_samples: int = 5,
    ) -> dict[str, Any] | None:
        """Suggest a strategy from owner-scoped evidence; never dispatch it."""
        if type(min_samples) is not int or not 2 <= min_samples <= 1000:
            raise ValueError("min_samples_must_be_between_2_and_1000")
        owner_id = self._owner_id(owner)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            with self._owner_work_guard(owner_id):
                if self._is_erased(owner_id) or not self.consent_store.get(owner_id)[0]:
                    return None
                results = self._experience_store_for_owner(owner_id).strategy_performance(task_type)
        eligible = [item for item in results if item["sample_count"] >= min_samples]
        if not eligible:
            return None
        best = sorted(
            eligible,
            key=lambda item: (
                -item["conservative_score"], -item["score"],
                -item["sample_count"], item["strategy_id"],
            ),
        )[0]
        return {
            "task_type": task_type, **best,
            "recommendation_only": True,
            "auto_applied": False,
            "model_weights_changed": False,
        }

    def preference_summary(self, owner: Any) -> dict[str, Any]:
        owner_id = self._owner_id(owner)
        # Do not expose stale aggregate counts after a concurrent revocation.
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            with self._owner_work_guard(owner_id):
                if self._is_erased(owner_id) or not self.consent_store.get(owner_id)[0]:
                    return {
                        "total_comparisons": 0,
                        "by_task_type": {},
                        "preferred_strategy_counts": {},
                        "training_eligible_comparisons": 0,
                        "contains_conversation_content": False,
                        "trains_models": False,
                    }
                return self._preference_store_for_owner(owner_id).summary()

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

    def _delete_all_unlocked(self, owner_id: str) -> None:
        self._experience_store_for_owner(owner_id).delete_all()
        self._preference_store_for_owner(owner_id).delete_all()

    def delete_all(self, owner: Any) -> None:
        owner_id = self._owner_id(owner)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            with self._owner_work_guard(owner_id):
                self._assert_not_erased(owner_id)
                self._delete_all_unlocked(owner_id)

    def delete_owner(self, owner: Any) -> None:
        """Erase one owner's learning signals and consent; not account-wide deletion."""
        owner_id = self._owner_id(owner)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            with self._owner_work_guard(owner_id):
                self._assert_not_erased(owner_id)
                self._delete_all_unlocked(owner_id)
                self.consent_store.delete(owner_id)


    def erase_owner(self, owner: Any, *, request_id: str) -> dict[str, Any]:
        """Permanently tombstone learning data after the exact durable work fence."""
        owner_id = self._owner_id(owner)
        if (not isinstance(request_id, str) or not request_id.strip()
                or len(request_id) > 100
                or any(ord(char) < 32 or ord(char) == 127 for char in request_id)):
            raise ValueError("learning_erasure_request_id_invalid")
        if self.work_fence_store is None or not self.work_fence_store.is_owner_work_fenced(
            owner_id=owner_id, request_id=request_id,
        ):
            raise PermissionError("matching_owner_work_fence_required")
        namespace = self._owner_namespace(owner_id)
        with file_lock(namespace / ".lifecycle"):
            if not self.work_fence_store.is_owner_work_fenced(
                owner_id=owner_id, request_id=request_id,
            ):
                raise PermissionError("matching_owner_work_fence_required")
            tombstone = self._tombstone_path(owner_id)
            if tombstone.is_symlink():
                raise RuntimeError("learning_erasure_tombstone_unsafe")
            allowed = {
                ".lifecycle", ".lifecycle.lock",
                "experiences.json", "experiences.json.lock",
                "preferences.json", "preferences.json.lock",
                ".erased.json", ".erased.json.lock",
            }
            for child in namespace.iterdir():
                if child.name not in allowed:
                    raise RuntimeError("learning_namespace_contains_unmanaged_files")
                info = child.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise RuntimeError("learning_namespace_file_unsafe")
            if tombstone.exists():
                import json
                existing = json.loads(tombstone.read_text(encoding="utf-8"))
                if existing.get("request_id") != request_id:
                    raise PermissionError("learning_owner_already_erased")
            else:
                key = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
                atomic_write_json(tombstone, {
                    "schema_version": 1, "owner_key": key, "request_id": request_id,
                })
            # Tombstone first so stale service instances cannot recreate data.
            self._delete_all_unlocked(owner_id)
            self.consent_store.delete(owner_id)
            experience = self._experience_store_for_owner(owner_id).summary()
            preferences = self._preference_store_for_owner(owner_id).summary()
            consent = self.consent_store.get(owner_id)
            if (experience.get("total") != 0
                    or preferences.get("total_comparisons") != 0
                    or consent != (False, False) or not self._is_erased(owner_id)):
                raise RuntimeError("learning_erasure_verification_failed")
            key = hashlib.sha256(owner_id.encode("utf-8")).hexdigest()
            return {
                "consent_disabled": True,
                "experience_records_deleted": True,
                "preference_records_deleted": True,
                "tombstone_persisted": True,
                "verified": True,
                "evidence_ref": f"owner-learning-erasure:{key[:16]}:{request_id}",
            }

"""Owner-isolated consent and experience ledger composition."""
from __future__ import annotations

import hashlib
import os
import stat
from pathlib import Path
from typing import Any
from functools import wraps

from core.portable_paths import ensure_private_directory
from core.json_file_store import file_lock
from learning.consent import LearningConsentStore
from learning.experience_store import ExperienceStore
from learning.preference_store import PreferenceStore
from learning.insight_engine import analyze_experience_summary
from learning.improvement_proposals import ImprovementProposal, ImprovementProposalStore


def _erasure_fenced(mode: str):
    if mode not in {"read", "write", "cleanup"}:
        raise ValueError("learning_erasure_guard_mode_invalid")
    def decorate(method):
        @wraps(method)
        def guarded(self, *args, **kwargs):
            if args:
                owner, method_args = args[0], args[1:]
                method_kwargs = kwargs
            else:
                owner_key = "owner_id" if "owner_id" in kwargs else "owner"
                if owner_key not in kwargs:
                    raise TypeError("learning_owner_required")
                owner = kwargs[owner_key]
                method_args = ()
                method_kwargs = {key: value for key, value in kwargs.items() if key != owner_key}
            owner_id = self._owner_id(owner)
            fence = self._erasure_fence
            if fence is None:
                return method(self, owner_id, *method_args, **method_kwargs)
            guard_name = {"read": "owner_read_guard", "write": "owner_write_guard", "cleanup": "owner_cleanup_guard"}[mode]
            with getattr(fence, guard_name)(owner_id=owner_id):
                return method(self, owner_id, *method_args, **method_kwargs)
        return guarded
    return decorate


class OwnerLearningService:
    """Keep consent and structured task signals isolated by authenticated owner."""

    def __init__(
        self, root: str | Path, consent_store: LearningConsentStore | None = None,
        *, erasure_fence=None,
    ):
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
        if erasure_fence is not None and any(
            not callable(getattr(erasure_fence, name, None))
            for name in ("owner_read_guard", "owner_write_guard", "owner_cleanup_guard")
        ):
            raise ValueError("erasure_fence_invalid")
        self._erasure_fence = erasure_fence
        self.consent_store = consent_store or LearningConsentStore(self.root / "consent.json")

    @staticmethod
    def _owner_id(owner: Any) -> str:
        value = getattr(owner, "user_id", owner)
        if (not isinstance(value, str) or not value.strip() or len(value) > 256
                or any(ord(char) < 32 or ord(char) == 127 for char in value)):
            raise ValueError("learning_owner_invalid")
        return value.strip()

    @_erasure_fenced("read")
    def consent_for_owner(self, owner_id: str) -> tuple[bool, bool]:
        return self._consent_for_owner_unfenced(owner_id)

    def _consent_for_owner_unfenced(self, owner_id: str) -> tuple[bool, bool]:
        return self.consent_store.get(self._owner_id(owner_id))

    @_erasure_fenced("read")
    def consent_state_for_owner(self, owner_id: str) -> dict[str, Any]:
        """Return the current flags and generation for race-safe task attribution."""
        local, training, epoch = self.consent_store.get_state(self._owner_id(owner_id))
        return {
            "local_learning": local,
            "model_training": training,
            "consent_epoch": epoch,
        }

    @_erasure_fenced("read")
    def get_consent(self, owner: Any) -> dict[str, bool]:
        local, training = self._consent_for_owner_unfenced(self._owner_id(owner))
        return {"local_learning": local, "model_training": training}

    @_erasure_fenced("write")
    def set_consent(
        self, owner: Any, *, local_learning: bool,
        model_training: bool, confirm: bool,
    ) -> dict[str, bool]:
        owner_id = self._owner_id(owner)
        # Serialize consent transitions with every learning write for this owner.
        # Without this lifecycle lock, a writer could pass its consent check,
        # race with revocation + erasure, and recreate a signal after deletion.
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            previous = self._consent_for_owner_unfenced(owner_id)
            local, training = self.consent_store.set(
                owner_id, local_learning=local_learning,
                model_training=model_training, confirm=confirm,
            )
            if ((previous[0] and not local_learning)
                    or (previous[1] and not model_training)
                    or not local_learning):
                # Revoke first so subsequent writes are denied even if erasure fails.
                # Retry cleanup on every disabled-consent update: a prior cleanup
                # may have failed after consent was already persisted as revoked.
                self._delete_all_unlocked(owner_id)
        return {"local_learning": local, "model_training": training}

    def _owner_namespace(self, owner_id: str) -> Path:
        key = hashlib.sha256(self._owner_id(owner_id).encode("utf-8")).hexdigest()
        owners_root = self.root / "owners"
        # Check the intermediate component before resolve(): resolve() follows
        # symlinks, so checking only the final owner directory would miss an
        # owners/ link redirected outside the private learning root.
        if owners_root.is_symlink():
            raise RuntimeError("learning_owner_namespace_unsafe")
        owners_root = ensure_private_directory(owners_root)
        if (owners_root.is_symlink() or not owners_root.is_dir()
                or owners_root.parent != self.root):
            raise RuntimeError("learning_owner_namespace_unsafe")
        if os.name == "posix":
            owners_root.chmod(0o700)
        requested = owners_root / key
        if requested.is_symlink():
            raise RuntimeError("learning_owner_namespace_unsafe")
        namespace = ensure_private_directory(requested)
        if (namespace.is_symlink() or not namespace.is_dir()
                or namespace.parent != owners_root):
            raise RuntimeError("learning_owner_namespace_unsafe")
        if os.name == "posix":
            namespace.chmod(0o700)
        return namespace

    def experience_store_for_owner(self, owner_id: str) -> ExperienceStore:
        return ExperienceStore(self._owner_namespace(owner_id) / "experiences.json")

    def preference_store_for_owner(self, owner_id: str) -> PreferenceStore:
        return PreferenceStore(self._owner_namespace(owner_id) / "preferences.json")

    def improvement_proposal_store_for_owner(self, owner_id: str) -> ImprovementProposalStore:
        return ImprovementProposalStore(
            self._owner_namespace(owner_id) / "improvement-proposals.json"
        )

    @_erasure_fenced("write")
    def generate_improvement_proposals(
        self, owner: Any, *, min_samples: int = 5,
        failure_threshold: float = 0.4,
    ) -> list[ImprovementProposal]:
        """Persist advisory proposals from this owner's consented aggregate signals."""
        owner_id = self._owner_id(owner)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            if not self._consent_for_owner_unfenced(owner_id)[0]:
                return []
            summary = self.experience_store_for_owner(owner_id).summary()
            return self.improvement_proposal_store_for_owner(owner_id).generate(
                summary, min_samples=min_samples,
                failure_threshold=failure_threshold,
            )

    @_erasure_fenced("read")
    def list_improvement_proposals(
        self, owner: Any, *, status: str = "proposed", limit: int = 100,
    ) -> list[ImprovementProposal]:
        owner_id = self._owner_id(owner)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            if not self._consent_for_owner_unfenced(owner_id)[0]:
                return []
            return self.improvement_proposal_store_for_owner(owner_id).list_proposals(
                status=status, limit=limit,
            )

    @_erasure_fenced("write")
    def dismiss_improvement_proposal(
        self, owner: Any, proposal_id: str,
    ) -> ImprovementProposal:
        owner_id = self._owner_id(owner)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            if not self._consent_for_owner_unfenced(owner_id)[0]:
                raise PermissionError("local_learning_consent_required")
            return self.improvement_proposal_store_for_owner(owner_id).dismiss(
                proposal_id, actor_id=owner_id,
            )

    @_erasure_fenced("write")
    def record_task_outcome(
        self, owner_id: str, outcome: str, *, source_event_id: str | None = None,
        expected_consent_epoch: int | None = None,
    ) -> bool:
        owner_id = self._owner_id(owner_id)
        if expected_consent_epoch is not None and (
            type(expected_consent_epoch) is not int or expected_consent_epoch < 0
        ):
            raise ValueError("learning_consent_epoch_invalid")
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            local, training, current_epoch = self.consent_store.get_state(owner_id)
            if not local or (
                expected_consent_epoch is not None
                and current_epoch != expected_consent_epoch
            ):
                return False
            return self.experience_store_for_owner(owner_id).record(
                task_type="workflow", outcome=outcome,
                strategy_id="task_runtime_v1",
                allow_local_learning=local,
                allow_model_training=training, source_event_id=source_event_id,
            )

    @_erasure_fenced("write")
    def record_user_feedback(
        self, owner: Any, *, task_type: str, outcome: str, rating: int,
        expected_consent_epoch: int, source_event_id: str | None = None,
    ) -> bool:
        """Record explicit feedback only in the consent generation observed by its author."""
        owner_id = self._owner_id(owner)
        if type(expected_consent_epoch) is not int or expected_consent_epoch < 0:
            raise ValueError("learning_consent_epoch_invalid")
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            local, training, current_epoch = self.consent_store.get_state(owner_id)
            if not local or current_epoch != expected_consent_epoch:
                return False
            return self.experience_store_for_owner(owner_id).record(
                task_type=task_type, outcome=outcome,
                strategy_id="user_feedback_v1",
                allow_local_learning=True,
                allow_model_training=training,
                user_rating=rating, source_event_id=source_event_id,
            )

    @_erasure_fenced("read")
    def summary(self, owner: Any) -> dict[str, Any]:
        owner_id = self._owner_id(owner)
        # Make aggregate reads linearizable with consent revocation and erasure.
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            if not self._consent_for_owner_unfenced(owner_id)[0]:
                return {
                    "total": 0,
                    "by_outcome": {"failure": 0, "partial": 0, "success": 0, "user_corrected": 0},
                    "by_task_type": {},
                    "training_eligible_signals": 0,
                    "contains_conversation_content": False,
                }
            return self.experience_store_for_owner(owner_id).summary()

    @_erasure_fenced("write")
    def record_preference(
        self, owner_id: str, *, task_type: str, preferred_strategy: str,
        rejected_strategy: str, criterion: str = "other",
        source_event_id: str | None = None,
    ) -> bool:
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            local, training = self._consent_for_owner_unfenced(owner_id)
            if not local:
                return False
            return self.preference_store_for_owner(owner_id).record(
                task_type=task_type, preferred_strategy=preferred_strategy,
                rejected_strategy=rejected_strategy, criterion=criterion,
                allow_local_learning=local, allow_model_training=training,
                source_event_id=source_event_id,
            )


    @_erasure_fenced("write")
    def record_strategy_outcome(
        self, owner: Any, *, task_type: str, strategy_id: str, outcome: str,
        source_event_id: str | None = None,
    ) -> bool:
        """Record a bounded strategy result after its task has committed."""
        owner_id = self._owner_id(owner)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            local, training = self._consent_for_owner_unfenced(owner_id)
            if not local:
                return False
            return self.experience_store_for_owner(owner_id).record(
                task_type=task_type, outcome=outcome, strategy_id=strategy_id,
                allow_local_learning=local, allow_model_training=training,
                source_event_id=source_event_id,
            )

    @_erasure_fenced("read")
    def strategy_recommendation(
        self, owner: Any, *, task_type: str, min_samples: int = 5,
    ) -> dict[str, Any] | None:
        """Suggest a historically stronger strategy; never dispatch it."""
        if type(min_samples) is not int or not 2 <= min_samples <= 1000:
            raise ValueError("min_samples_must_be_between_2_and_1000")
        owner_id = self._owner_id(owner)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            if not self._consent_for_owner_unfenced(owner_id)[0]:
                return None
            results = self.experience_store_for_owner(owner_id).strategy_performance(task_type)
        eligible = [item for item in results if item["sample_count"] >= min_samples]
        if not eligible:
            return None
        # Stable deterministic tie-break; minimum evidence avoids reacting to
        # one-off wins. The result is advisory and has no permission semantics.
        best = sorted(
            eligible,
            key=lambda item: (
                -item["conservative_score"], -item["score"],
                -item["sample_count"], item["strategy_id"],
            ),
        )[0]
        return {"task_type": task_type, **best, "recommendation_only": True,
                "auto_applied": False, "model_weights_changed": False}

    @_erasure_fenced("read")
    def preference_recommendation(
        self, owner: Any, *, task_type: str, min_samples: int = 5,
    ) -> dict[str, Any] | None:
        """Suggest a strategy from consented pairwise feedback; never dispatch it."""
        if type(min_samples) is not int or not 2 <= min_samples <= 1000:
            raise ValueError("min_samples_must_be_between_2_and_1000")
        owner_id = self._owner_id(owner)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            if not self._consent_for_owner_unfenced(owner_id)[0]:
                return None
            results = self.preference_store_for_owner(owner_id).strategy_performance(task_type)
        eligible = [item for item in results if item["sample_count"] >= min_samples]
        if not eligible:
            return None
        best = sorted(
            eligible,
            key=lambda item: (-item["score"], -item["sample_count"], item["strategy_id"]),
        )[0]
        return {
            "task_type": task_type,
            **best,
            "recommendation_only": True,
            "auto_applied": False,
            "model_weights_changed": False,
        }

    @_erasure_fenced("read")
    def preference_summary(self, owner: Any) -> dict[str, Any]:
        owner_id = self._owner_id(owner)
        # Do not expose stale aggregate counts after a concurrent revocation.
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            if not self._consent_for_owner_unfenced(owner_id)[0]:
                return {
                    "total_comparisons": 0,
                    "by_task_type": {},
                    "preferred_strategy_counts": {},
                    "training_eligible_comparisons": 0,
                    "contains_conversation_content": False,
                    "trains_models": False,
                }
            return self.preference_store_for_owner(owner_id).summary()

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
        self.experience_store_for_owner(owner_id).delete_all()
        self.preference_store_for_owner(owner_id).delete_all()
        self.improvement_proposal_store_for_owner(owner_id).delete_all()

    @_erasure_fenced("cleanup")
    def delete_all(self, owner: Any) -> None:
        owner_id = self._owner_id(owner)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            self._delete_all_unlocked(owner_id)

    @_erasure_fenced("cleanup")
    def delete_owner(self, owner: Any) -> None:
        """Erase one owner's learning signals and revoke consent with a minimal epoch tombstone."""
        owner_id = self._owner_id(owner)
        with file_lock(self._owner_namespace(owner_id) / ".lifecycle"):
            # Disable collection before attempting erasure. If either ledger
            # cannot be cleared, future writes still fail closed on consent.
            self.consent_store.set(
                owner_id, local_learning=False, model_training=False, confirm=True,
            )
            self._delete_all_unlocked(owner_id)
            self.consent_store.delete(owner_id)

"""Guarded runtime facade for explicitly approved, registered skills.

Discovery/registration approval and invocation approval are separate controls.
This facade never imports entrypoints and routes every invocation through the
shared guarded skill runtime. A persistent manifest approval is required in
addition to the exact-argument, one-shot invocation approval.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from core.approved_skill_wiring import ApprovedSkillWiringService, SkillApprovalStore
from core.guarded_skill_runtime import (
    OneShotSkillApprovals,
    SkillInvocationResult,
    invoke_registered_skill,
)
from skills.metadata_discovery import SkillCandidate, discover_skill_manifests


class ApprovedSkillRuntime:
    def __init__(
        self,
        registry: Any,
        approval_store: SkillApprovalStore,
        invocation_approvals: OneShotSkillApprovals | None = None,
        audit: Callable[[str, str], Any] | None = None,
        require_audit: bool = False,
    ):
        self.registry = registry
        self.approval_store = approval_store
        self.invocation_approvals = invocation_approvals or OneShotSkillApprovals()
        if type(require_audit) is not bool:
            raise TypeError("require_audit must be a boolean")
        self.audit = audit
        self.require_audit = require_audit
        self.wiring = ApprovedSkillWiringService(registry, approval_store)
        self._discovery_root: Path | None = None
        self._approved_instances: dict[str, tuple[SkillCandidate, Any]] = {}

    def discover(self, root):
        """Remember the discovery boundary and return metadata-only candidates."""
        self._discovery_root = Path(root).resolve()
        self._approved_instances.clear()
        return self.wiring.discover(self._discovery_root)

    def wire_approved(self, candidates: tuple[SkillCandidate, ...], trusted_instances: dict[str, Any]) -> tuple[str, ...]:
        # A caller cannot substitute a candidate from another discovery root.
        if self._discovery_root is None:
            return ()
        try:
            current = {item.name: item for item in discover_skill_manifests(self._discovery_root)}
        except Exception:
            return ()
        eligible = []
        instances: dict[str, Any] = {}
        for candidate in candidates:
            if not isinstance(candidate, SkillCandidate) or current.get(candidate.name) != candidate:
                continue
            instance = trusted_instances.get(candidate.name)
            if instance is None or getattr(instance, "name", None) != candidate.name:
                continue
            instance_risk = getattr(instance, "risk", "high")
            if not isinstance(instance_risk, str) or instance_risk.lower() != candidate.risk:
                continue
            eligible.append(candidate)
            instances[candidate.name] = instance

        wired = self.wiring.wire_approved(tuple(eligible), instances)
        for name in wired:
            candidate = current[name]
            instance = instances[name]
            if self.registry.get(name) is instance and self.approval_store.is_approved(candidate):
                self._approved_instances[name] = (candidate, instance)
        return tuple(name for name in wired if name in self._approved_instances)

    def _current_approved_instance(self, skill_name: str) -> tuple[SkillCandidate, Any] | None:
        tracked = self._approved_instances.get(skill_name)
        if tracked is None or self._discovery_root is None:
            return None
        candidate, instance = tracked
        try:
            current = {
                item.name: item
                for item in discover_skill_manifests(self._discovery_root)
            }.get(skill_name)
        except Exception:
            return None
        if current != candidate or not self.approval_store.is_approved(candidate):
            return None
        try:
            registered = self.registry.get(skill_name)
        except Exception:
            return None
        if registered is not instance:
            return None
        return candidate, instance

    def approve_invocation(self, skill_name: str, argument: str = "") -> None:
        if not isinstance(skill_name, str) or not skill_name or len(skill_name) > 128:
            raise ValueError("A non-empty bounded skill name is required.")
        if not isinstance(argument, str) or len(argument) > 20000:
            raise ValueError("Approval argument must be text no longer than 20000 characters.")
        try:
            argument.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError("Approval argument must be valid UTF-8 text.") from exc
        if self._current_approved_instance(skill_name) is None:
            raise ValueError("Cannot approve invocation without a current persistent skill review.")
        self.invocation_approvals.approve(skill_name, argument)

    def invoke(self, skill_name: str, argument: str = "") -> SkillInvocationResult:
        if not isinstance(skill_name, str) or not skill_name or len(skill_name) > 128:
            return SkillInvocationResult(False, "Invalid skill name.", str(skill_name)[:128], "invalid_name")
        if not isinstance(argument, str) or len(argument) > 20000:
            return SkillInvocationResult(False, "Argument must be text no longer than 20000 characters.", skill_name, "invalid_argument")
        try:
            argument.encode("utf-8")
        except UnicodeEncodeError:
            return SkillInvocationResult(False, "Argument must be valid UTF-8 text.", skill_name, "invalid_argument")

        if self._current_approved_instance(skill_name) is None:
            # Burn any pending one-shot token when persistent review is missing,
            # revoked, stale, or the registered object has been replaced.
            self.invocation_approvals.consume(skill_name, argument)
            try:
                registered = self.registry.get(skill_name)
            except Exception:
                registered = None
            status = "persistent_approval_required" if registered is not None else "not_found"
            if self.audit is not None:
                try:
                    self.audit("skill:invoke", status)
                except Exception:
                    pass
            message = (
                "Current persistent skill review is required."
                if registered is not None else "Skill is not registered."
            )
            return SkillInvocationResult(False, message, skill_name, status)

        return invoke_registered_skill(
            self.registry,
            skill_name,
            argument,
            approvals=self.invocation_approvals,
            audit=self.audit,
            expected_skill=self._approved_instances[skill_name][1],
            require_audit=self.require_audit,
        )

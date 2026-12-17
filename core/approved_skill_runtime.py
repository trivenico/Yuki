"""Guarded runtime facade for explicitly approved, registered skills.

Discovery/registration approval and invocation approval are separate controls.
This facade never imports entrypoints and routes every invocation through the
shared guarded skill runtime. A one-shot approval cannot replace persistent
review approval for a skill registered outside this facade.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from core.approved_skill_wiring import ApprovedSkillWiringService, SkillApprovalStore
from core.guarded_skill_runtime import OneShotSkillApprovals, SkillInvocationResult, invoke_registered_skill
from skills.metadata_discovery import SkillCandidate


class ApprovedSkillRuntime:
    def __init__(
        self,
        registry: Any,
        approval_store: SkillApprovalStore,
        invocation_approvals: OneShotSkillApprovals | None = None,
        audit: Callable[[str, str], None] | None = None,
        trusted_builtin_instances: dict[str, Any] | None = None,
    ):
        self.registry = registry
        self.approval_store = approval_store
        self.invocation_approvals = invocation_approvals or OneShotSkillApprovals()
        self.audit = audit
        if trusted_builtin_instances is None:
            trusted_builtin_instances = {}
        if not isinstance(trusted_builtin_instances, dict) or any(
            not isinstance(name, str) or not name or instance is None
            for name, instance in trusted_builtin_instances.items()
        ):
            raise TypeError("trusted_builtin_instances must map names to skill instances.")
        self._trusted_builtin_instances = dict(trusted_builtin_instances)
        self.wiring = ApprovedSkillWiringService(registry, approval_store)
        self._approved_candidates: dict[str, SkillCandidate] = {}
        self._approved_instances: dict[str, Any] = {}
        # A candidate is eligible for wiring only if this runtime discovered it.
        # Keep the root so its bytes can be re-read immediately before registration.
        self._discovery_roots: dict[SkillCandidate, Path] = {}

    def discover(self, root):
        root_path = Path(root).expanduser().resolve()
        candidates = self.wiring.discover(root_path)
        for candidate in candidates:
            self._discovery_roots[candidate] = root_path
        return candidates

    def wire_approved(self, candidates: tuple[SkillCandidate, ...], trusted_instances: dict[str, Any]) -> tuple[str, ...]:
        # Re-discover from disk: a caller-supplied/stale dataclass is not proof
        # that the currently present manifest still matches the reviewed digest.
        eligible = []
        for candidate in candidates:
            root = self._discovery_roots.get(candidate)
            if root is None:
                continue
            try:
                current = {
                    item.name: item
                    for item in self.wiring.discover(root)
                }.get(candidate.name)
            except (OSError, ValueError):
                continue
            if current != candidate:
                continue
            instance = trusted_instances.get(candidate.name)
            if instance is None:
                continue
            instance_risk = getattr(instance, "risk", "high")
            if not isinstance(instance_risk, str) or instance_risk.lower() != candidate.risk:
                continue
            eligible.append(candidate)
        wired = self.wiring.wire_approved(tuple(eligible), trusted_instances)
        for candidate in eligible:
            if candidate.name in wired:
                self._approved_candidates[candidate.name] = candidate
                self._approved_instances[candidate.name] = trusted_instances[candidate.name]
        return wired

    def manages(self, skill_name: str) -> bool:
        """Require persistent review for every registered non-built-in skill."""
        if not isinstance(skill_name, str) or not skill_name:
            return False
        registered = self.registry.get(skill_name)
        # Trust is tied to the exact first-party object captured during registry
        # construction, never to a reusable name that could later be replaced.
        if self._trusted_builtin_instances.get(skill_name) is registered and registered is not None:
            return False
        return registered is not None

    def approve_invocation(self, skill_name: str, argument: str = "") -> None:
        candidate = self._approved_candidates.get(skill_name)
        if candidate is None:
            skill = self.registry.get(skill_name)
            if skill is None or self._trusted_builtin_instances.get(skill_name) is not skill:
                raise ValueError("Cannot approve invocation without current persistent skill approval.")
            self.invocation_approvals.approve(skill_name, argument)
            return
        if not self.approval_store.is_approved(candidate):
            raise ValueError("Cannot approve invocation without current persistent skill approval.")
        skill = self.registry.get(skill_name)
        if skill is None or skill is not self._approved_instances.get(skill_name):
            raise ValueError("Registered skill identity changed after persistent review.")
        self.invocation_approvals.approve(skill_name, argument)

    def invoke(self, skill_name: str, argument: str = "") -> SkillInvocationResult:
        if not isinstance(skill_name, str) or not skill_name or len(skill_name) > 128:
            return SkillInvocationResult(False, "Invalid skill name.", str(skill_name)[:128], "invalid_name")
        if not isinstance(argument, str) or len(argument) > 20000:
            return SkillInvocationResult(
                False, "Argument must be text no longer than 20000 characters.",
                skill_name, "invalid_argument",
            )
        try:
            argument.encode("utf-8")
        except UnicodeEncodeError:
            return SkillInvocationResult(
                False, "Argument must be valid UTF-8 text.", skill_name, "invalid_argument",
            )
        candidate = self._approved_candidates.get(skill_name)
        if candidate is None:
            try:
                registered = self.registry.get(skill_name)
            except Exception:
                if self.audit is not None:
                    try:
                        self.audit("skill:invoke", "registry_failed")
                    except Exception:
                        pass
                return SkillInvocationResult(False, "Skill registry is unavailable.", skill_name, "registry_failed")
            if registered is None:
                return invoke_registered_skill(
                    self.registry, skill_name, argument,
                    approvals=self.invocation_approvals, audit=self.audit,
                )
            if self._trusted_builtin_instances.get(skill_name) is registered:
                risk = str(getattr(registered, "risk", "high")).lower()
                needs_approval = (
                    bool(getattr(registered, "requires_approval", True))
                    or risk not in {"low", "medium", "high", "critical"}
                    or risk in {"high", "critical"}
                )
                if needs_approval and not self.invocation_approvals.consume(skill_name, argument):
                    if self.audit is not None:
                        try:
                            self.audit("skill:invoke", "invocation_approval_required")
                        except Exception:
                            pass
                    return SkillInvocationResult(
                        False, "Fresh explicit invocation approval is required.",
                        skill_name, "approval_required",
                    )
                dispatch_approvals = OneShotSkillApprovals()
                if needs_approval:
                    dispatch_approvals.approve(skill_name, argument)
                return invoke_registered_skill(
                    self.registry, skill_name, argument,
                    approvals=dispatch_approvals, audit=self.audit,
                    expected_skill=registered,
                )
            self.invocation_approvals.consume(skill_name, argument)
            if self.audit is not None:
                try:
                    self.audit("skill:invoke", "persistent_approval_required")
                except Exception:
                    pass
            return SkillInvocationResult(
                False,
                "Skill has not been approved through the persistent review workflow.",
                skill_name,
                "persistent_approval_required",
            )
        try:
            persistently_approved = self.approval_store.is_approved(candidate)
        except Exception:
            persistently_approved = False
        if not persistently_approved:
            self.invocation_approvals.consume(skill_name, argument)
            if self.audit is not None:
                try:
                    self.audit("skill:invoke", "approval_revoked")
                except Exception:
                    pass
            return SkillInvocationResult(
                False, "Skill approval has been revoked; invocation was blocked.",
                skill_name, "approval_revoked",
            )
        # Persistent review is necessary but not sufficient: every invocation,
        # including low-risk skills, also needs a fresh one-shot human approval.
        # Consume it here before dispatch so direct callers cannot bypass the
        # PermissionGate by invoking this facade directly.
        if not self.invocation_approvals.consume(skill_name, argument):
            if self.audit is not None:
                try:
                    self.audit("skill:invoke", "invocation_approval_required")
                except Exception:
                    pass
            return SkillInvocationResult(
                False, "Fresh explicit invocation approval is required.",
                skill_name, "approval_required",
            )
        # The shared guard still enforces risk-specific one-shot semantics. Use a
        # private ephemeral approval after consuming the public authorization so
        # high-risk execution remains guarded without making low-risk approvals
        # reusable.
        # Recheck persistent approval after consuming the one-shot grant. This
        # closes the avoidable window where a revocation racing with approval
        # consumption could otherwise dispatch once more.
        try:
            still_approved = self.approval_store.is_approved(candidate)
        except Exception:
            still_approved = False
        if not still_approved:
            if self.audit is not None:
                try:
                    self.audit("skill:invoke", "approval_revoked")
                except Exception:
                    pass
            return SkillInvocationResult(
                False, "Skill approval was revoked before dispatch.",
                skill_name, "approval_revoked",
            )
        dispatch_approvals = OneShotSkillApprovals()
        dispatch_approvals.approve(skill_name, argument)
        return invoke_registered_skill(
            self.registry,
            skill_name,
            argument,
            approvals=dispatch_approvals,
            audit=self.audit,
            expected_skill=self._approved_instances.get(skill_name),
        )

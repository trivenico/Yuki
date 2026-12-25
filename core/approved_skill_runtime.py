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
        trusted_builtin_names: frozenset[str] | set[str] | tuple[str, ...] | None = None,
    ):
        self.registry = registry
        self.approval_store = approval_store
        self.invocation_approvals = invocation_approvals or OneShotSkillApprovals()
        if type(require_audit) is not bool:
            raise TypeError("require_audit must be a boolean")
        self.audit = audit
        self.require_audit = require_audit
        if trusted_builtin_names is None:
            trusted_builtin_names = getattr(registry, "trusted_builtin_names", ())
        if not isinstance(trusted_builtin_names, (frozenset, set, tuple)) or any(
            not isinstance(name, str) or not name for name in trusted_builtin_names
        ):
            raise TypeError("trusted_builtin_names must contain non-empty skill names.")
        self.trusted_builtin_names = frozenset(trusted_builtin_names)
        trusted_instances = getattr(registry, "trusted_builtin_instances", {})
        self.trusted_builtin_instances = (
            dict(trusted_instances) if isinstance(trusted_instances, dict) else {}
        )
        self.wiring = ApprovedSkillWiringService(registry, approval_store)
        # Track each candidate against the exact root that produced it. A
        # runtime may safely manage multiple independent skill roots.
        self._discovery_roots: dict[tuple[Path, SkillCandidate], None] = {}
        self._approved_instances: dict[str, tuple[SkillCandidate, Any, Path]] = {}

    def manages(self, skill_name: str) -> bool:
        """Return whether this registered skill requires persistent review."""
        if not isinstance(skill_name, str) or not skill_name or len(skill_name) > 128:
            return False
        try:
            registered = self.registry.get(skill_name)
        except Exception:
            return False
        if registered is None:
            return False
        # A familiar name is not a trust credential. Exempt only the exact
        # constructor-time object captured by the registry.
        if (
            skill_name in self.trusted_builtin_names
            and self.trusted_builtin_instances.get(skill_name) is registered
        ):
            return False
        return True

    def discover(self, root):
        """Remember one discovery boundary without invalidating other roots."""
        root_path = Path(root).expanduser().resolve()
        # Re-discovery replaces only this root's snapshot. Previously approved
        # instances from this root must be re-wired against the new manifest.
        self._discovery_roots = {
            key: value
            for key, value in self._discovery_roots.items()
            if key[0] != root_path
        }
        self._approved_instances = {
            name: tracked
            for name, tracked in self._approved_instances.items()
            if tracked[2] != root_path
        }
        candidates = self.wiring.discover(root_path)
        for candidate in candidates:
            self._discovery_roots[(root_path, candidate)] = None
        return candidates

    def wire_approved(self, candidates: tuple[SkillCandidate, ...], trusted_instances: dict[str, Any]) -> tuple[str, ...]:
        # Resolve every candidate to the root that discovered it. If multiple
        # roots claim the same skill name, fail closed rather than choosing one.
        roots_by_name: dict[str, set[Path]] = {}
        for root, discovered in self._discovery_roots:
            roots_by_name.setdefault(discovered.name, set()).add(root)
        current_by_root: dict[Path, dict[str, SkillCandidate] | None] = {}
        eligible = []
        instances: dict[str, Any] = {}
        roots_for_eligible: dict[str, Path] = {}
        for candidate in candidates:
            if not isinstance(candidate, SkillCandidate):
                continue
            matching_roots = [
                root for root, discovered in self._discovery_roots
                if discovered == candidate
            ]
            if len(matching_roots) != 1:
                continue
            root = matching_roots[0]
            if len(roots_by_name.get(candidate.name, ())) != 1:
                continue
            if root not in current_by_root:
                try:
                    current_by_root[root] = {
                        item.name: item
                        for item in discover_skill_manifests(root)
                    }
                except Exception:
                    current_by_root[root] = None
            current = current_by_root[root]
            if current is None or current.get(candidate.name) != candidate:
                continue
            instance = trusted_instances.get(candidate.name)
            if instance is None or getattr(instance, "name", None) != candidate.name:
                continue
            instance_risk = getattr(instance, "risk", "high")
            if not isinstance(instance_risk, str) or instance_risk.lower() != candidate.risk:
                continue
            eligible.append(candidate)
            instances[candidate.name] = instance
            roots_for_eligible[candidate.name] = root

        wired = self.wiring.wire_approved(tuple(eligible), instances)
        for name in wired:
            root = roots_for_eligible[name]
            candidate = current_by_root[root][name]
            instance = instances[name]
            if self.registry.get(name) is instance and self.approval_store.is_approved(candidate):
                self._approved_instances[name] = (candidate, instance, root)
        return tuple(name for name in wired if name in self._approved_instances)

    def _current_approved_instance(self, skill_name: str) -> tuple[SkillCandidate, Any] | None:
        tracked = self._approved_instances.get(skill_name)
        if tracked is None:
            return None
        candidate, instance, root = tracked
        try:
            current = {
                item.name: item
                for item in discover_skill_manifests(root)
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
        try:
            registered = self.registry.get(skill_name)
        except Exception:
            registered = None
        if (
            skill_name in self.trusted_builtin_names
            and registered is not None
            and self.trusted_builtin_instances.get(skill_name) is registered
        ):
            self.invocation_approvals.approve(skill_name, argument)
            return
        # First-party built-ins are trusted only by exact constructor-time
        # object identity. Their risk policy is still enforced by the shared
        # dispatcher; high/critical skills require a fresh argument-bound grant.
        try:
            registered_builtin = self.registry.get(skill_name)
        except Exception:
            registered_builtin = None
        if (
            skill_name in self.trusted_builtin_names
            and registered_builtin is not None
            and self.trusted_builtin_instances.get(skill_name) is registered_builtin
        ):
            risk = getattr(registered_builtin, "risk", "high")
            if not isinstance(risk, str):
                risk = "unknown"
            risk = risk.lower()
            needs_approval = (
                bool(getattr(registered_builtin, "requires_approval", True))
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
                expected_skill=registered_builtin,
                require_audit=self.require_audit,
            )

        # Trusted first-party skills are exempt from imported-manifest review
        # only when the exact constructor-time object is still registered.
        # The shared dispatcher remains the authority for risk and execution.
        try:
            registered_builtin = self.registry.get(skill_name)
        except Exception:
            registered_builtin = None
        if (
            skill_name in self.trusted_builtin_names
            and registered_builtin is not None
            and self.trusted_builtin_instances.get(skill_name) is registered_builtin
        ):
            risk = getattr(registered_builtin, "risk", "high")
            if not isinstance(risk, str):
                risk = "unknown"
            risk = risk.lower()
            needs_approval = (
                bool(getattr(registered_builtin, "requires_approval", True))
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
                expected_skill=registered_builtin,
                require_audit=self.require_audit,
            )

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

        # Persistent manifest review is necessary but not sufficient.
        # Third-party skills retain the stricter explicit one-shot approval
        # requirement, independent of their self-declared risk metadata.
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
        # The public approval has been consumed. Give the shared dispatcher a
        # private ephemeral token so its risk-aware guard remains intact.
        dispatch_approvals = OneShotSkillApprovals()
        dispatch_approvals.approve(skill_name, argument)
        return invoke_registered_skill(
            self.registry,
            skill_name,
            argument,
            approvals=dispatch_approvals,
            audit=self.audit,
            expected_skill=self._approved_instances[skill_name][1],
            require_audit=self.require_audit,
        )

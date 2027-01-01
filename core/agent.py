"""Bounded, permission-gated tool loop; never exposes arbitrary shell execution."""
from dataclasses import dataclass
import hashlib
from typing import Iterable, Optional

from companion import DEFAULT_PERSONA, EmotionState
from core.permissions import PermissionGate
from core.approved_skill_runtime import ApprovedSkillRuntime
from core.guarded_skill_runtime import OneShotSkillApprovals, invoke_registered_skill
from skills import FileSkill, Skill, SystemSkill, TimeSkill
from skills.registry import SkillRegistry
from skills.catalog import SkillCatalog


@dataclass(frozen=True)
class AgentResponse:
    ok: bool
    message: str
    tool_name: Optional[str] = None
    data: object = None
    stage: str = "report"


class YukiCoreAgent:
    """One intent -> registered skill -> explicit approval -> observed result."""

    def __init__(self, skills: Optional[Iterable[Skill]] = None,
                 permission_gate: Optional[PermissionGate] = None,
                 registry: Optional[SkillRegistry] = None,
                 approved_skill_runtime: Optional[ApprovedSkillRuntime] = None):
        if registry is not None and skills is not None:
            raise ValueError("Pass either skills or registry, not both.")
        if registry is not None:
            self.registry = registry
        else:
            available = list(skills) if skills is not None else [TimeSkill(), SystemSkill(), FileSkill()]
            self.registry = SkillRegistry(available)
        if approved_skill_runtime is not None and approved_skill_runtime.registry is not self.registry:
            raise ValueError("ApprovedSkillRuntime must use the agent's exact skill registry.")
        self.approved_skill_runtime = approved_skill_runtime
        self.permission_gate = permission_gate or PermissionGate()
        self.invocation_approvals = OneShotSkillApprovals()
        self.persona = DEFAULT_PERSONA
        self.emotion = EmotionState()
        self.max_steps = 3

    @property
    def closed(self) -> bool:
        return self.registry.closed

    def close(self) -> None:
        """Release registry-owned skills and discard pending approvals."""
        self.invocation_approvals.clear()
        self.registry.close()

    def __enter__(self):
        if self.closed:
            raise RuntimeError("YukiCoreAgent is closed.")
        return self

    def __exit__(self, exc_type, exc, traceback):
        self.close()
        return False

    @property
    def skills(self):
        return {name: self.registry.get(name) for name in self.registry.names()}

    def available_skills(self):
        return self.registry.describe()

    def discover_skills(self, task_query: str, *, limit: int = 5):
        """Find relevant registered skills without executing or authorizing them."""
        return SkillCatalog(self.registry).search(task_query, limit=limit)

    def run_skill_for_task(self, task_query: str, argument: str = "") -> AgentResponse:
        """Select the best catalog match, then use the normal approval-gated path.

        Empty queries and missing matches fail closed. Catalog ranking is discovery,
        not authorization; PermissionGate remains the final approval boundary.
        """
        cards = self.discover_skills(task_query, limit=5)
        if not cards:
            return AgentResponse(
                False,
                "No registered skill matches this task; clarify the request or choose a skill.",
                stage="skill_not_found",
            )
        selected = cards[0]
        return self.run_skill(selected.name, argument)

    def run_skill(self, name: str, argument: str = "") -> AgentResponse:
        if not isinstance(argument, str) or len(argument) > 20000:
            return AgentResponse(
                False,
                "Blocked: skill arguments must be text no longer than 20000 characters.",
                name if isinstance(name, str) else None,
                stage="invalid_argument",
            )
        try:
            argument_bytes = argument.encode("utf-8")
        except UnicodeEncodeError:
            return AgentResponse(
                False, "Blocked: skill arguments must be valid UTF-8 text.",
                name if isinstance(name, str) else None, stage="invalid_argument",
            )
        skill = self.registry.get(name)
        if skill is None:
            return AgentResponse(False, "Blocked: that skill is not registered.", name, stage="blocked")
        if self.approved_skill_runtime is None:
            trusted_instances = getattr(self.registry, "trusted_builtin_instances", {})
            if not isinstance(trusted_instances, dict) or trusted_instances.get(name) is not skill:
                return AgentResponse(
                    False,
                    "Blocked: persistent skill authorization is unavailable for this skill.",
                    name,
                    stage="persistent_approval_unavailable",
                )
        # Strict policy: request fresh approval for every skill invocation. This is
        # intentionally stricter than per-skill defaults so model output cannot
        # invoke a state-changing or external capability without human confirmation.
        argument_fingerprint = hashlib.sha256(argument_bytes).hexdigest()
        approved = self.permission_gate.request(
            action=f"skill:{skill.name}:sha256:{argument_fingerprint}",
            reason=(
                f"Invoke {skill.name} ({skill.description}); arguments are redacted. "
                f"Argument SHA-256: {argument_fingerprint}."
            ),
            risk=skill.risk,
        )
        if not approved:
            return AgentResponse(False, "Not executed: explicit human approval was not granted.",
                                 name, stage="permission_denied")
        risk = str(getattr(skill, "risk", "high")).lower()
        needs_guard_approval = (
            bool(getattr(skill, "requires_approval", True))
            or risk not in {"low", "medium", "high", "critical"}
            or risk in {"high", "critical"}
        )
        if self.approved_skill_runtime is not None:
            try:
                persistently_managed = self.approved_skill_runtime.manages(name)
            except Exception:
                return AgentResponse(
                    False,
                    "Blocked: persistent skill authorization is unavailable.",
                    name,
                    stage="persistent_approval_unavailable",
                )
            if persistently_managed or needs_guard_approval:
                try:
                    # PermissionGate above is the human approval. Persist a
                    # second, exact-argument one-shot token for the runtime.
                    # Reviewed third-party skills always require this token;
                    # trusted built-ins require it when their risk policy does.
                    self.approved_skill_runtime.approve_invocation(name, argument)
                except (ValueError, TypeError):
                    return AgentResponse(
                        False,
                        "Not executed: current persistent skill review is required.",
                        name,
                        stage="persistent_approval_required",
                    )
            # Once configured, the shared runtime is the sole dispatch path for
            # both trusted built-ins and reviewed external skills. This keeps
            # required audit receipts and exact-instance checks authoritative.
            result = self.approved_skill_runtime.invoke(name, argument)
            return AgentResponse(
                result.ok,
                result.message,
                name,
                result.data,
                stage="report" if result.ok else result.status,
            )
        if needs_guard_approval:
            self.invocation_approvals.approve(name, argument)
        result = invoke_registered_skill(
            self.registry,
            name,
            argument,
            approvals=self.invocation_approvals,
            expected_skill=skill,
        )
        return AgentResponse(
            result.ok,
            result.message,
            name,
            result.data,
            stage="report" if result.ok else "observe",
        )

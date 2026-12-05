"""Truthful execution contracts for Yuki's specialist roles.

A role name or system prompt is not an executable capability. Contracts describe
the tools and evidence a role must have before it may be advertised as operational.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RoleExecutionContract:
    role_id: str
    display_name: str
    implementation_state: str
    required_capabilities: tuple[str, ...]
    required_evidence: tuple[str, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.role_id, str) or not self.role_id or len(self.role_id) > 80:
            raise ValueError("role_id must be bounded non-empty text")
        if self.implementation_state not in {"text_only", "not_integrated", "tool_enabled"}:
            raise ValueError("unsupported implementation_state")
        if not self.required_capabilities or len(set(self.required_capabilities)) != len(self.required_capabilities):
            raise ValueError("required_capabilities must be non-empty and unique")
        if not self.required_evidence or len(set(self.required_evidence)) != len(self.required_evidence):
            raise ValueError("required_evidence must be non-empty and unique")


ROLE_EXECUTION_CONTRACTS: tuple[RoleExecutionContract, ...] = (
    RoleExecutionContract("research-analyst", "Research Analyst", "text_only",
        ("web.search", "source.open", "source.cite", "claim.verify"),
        ("source_references", "claim_to_source_map", "unknowns_and_assumptions")),
    RoleExecutionContract("code-reviewer", "Code Reviewer", "text_only",
        ("repository.read", "diff.inspect", "test_results.read", "security.findings.read"),
        ("reviewed_commit_sha", "file_line_findings", "test_and_security_evidence")),
    RoleExecutionContract("test-engineer", "Test Engineer", "text_only",
        ("repository.read", "test.author", "test.execute", "test_results.read"),
        ("test_run_id", "executed_command_or_workflow", "pass_fail_summary")),
    RoleExecutionContract("security-architect", "Security Architect", "text_only",
        ("repository.read", "diff.inspect", "dependency.audit", "secret.scan"),
        ("reviewed_commit_sha", "scanner_versions", "findings_and_severity")),
    RoleExecutionContract("software-engineer", "Software Engineer", "not_integrated",
        ("repository.read", "repository.write", "branch.create", "diff.inspect",
         "test.execute", "lint.execute", "security.scan", "change.rollback"),
        ("changed_commit_sha", "changed_file_list", "test_run_id",
         "security_and_compatibility_results", "rollback_reference")),
    RoleExecutionContract("content-creator", "Content Creator", "not_integrated",
        ("research.verify", "content.write", "media.create", "license.verify",
         "fact_check", "platform.export"),
        ("source_references", "originality_and_fact_check_report",
         "asset_and_license_manifest", "platform_ready_artifacts")),
)

_CONTRACTS_BY_ID = {contract.role_id: contract for contract in ROLE_EXECUTION_CONTRACTS}


def get_role_execution_contract(role_id: str) -> RoleExecutionContract:
    """Return the immutable contract for a known role."""
    if not isinstance(role_id, str) or role_id not in _CONTRACTS_BY_ID:
        raise KeyError("unknown specialist role")
    return _CONTRACTS_BY_ID[role_id]


def evaluate_role_readiness(
    role_id: str, available_capabilities: frozenset[str] | set[str]
) -> tuple[bool, tuple[str, ...]]:
    """Fail closed unless the role is integrated and every required tool exists."""
    contract = get_role_execution_contract(role_id)
    if not isinstance(available_capabilities, (set, frozenset)):
        raise TypeError("available_capabilities must be a set or frozenset")
    missing = tuple(
        capability for capability in contract.required_capabilities
        if capability not in available_capabilities
    )
    ready = contract.implementation_state == "tool_enabled" and not missing
    return ready, missing

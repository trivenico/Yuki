from __future__ import annotations

import pytest

from automation.role_execution_contracts import (
    ROLE_EXECUTION_CONTRACTS,
    evaluate_role_readiness,
    get_role_execution_contract,
)


def test_existing_prompt_only_roles_are_not_misrepresented_as_executable():
    for role_id in ("research-analyst", "code-reviewer", "test-engineer", "security-architect"):
        contract = get_role_execution_contract(role_id)
        assert contract.implementation_state == "text_only"
        ready, _missing = evaluate_role_readiness(role_id, set(contract.required_capabilities))
        assert ready is False


def test_real_software_engineer_contract_requires_repository_and_test_tools():
    contract = get_role_execution_contract("software-engineer")
    assert contract.implementation_state == "not_integrated"
    assert {"repository.read", "repository.write", "test.execute", "security.scan"}.issubset(
        set(contract.required_capabilities)
    )
    ready, missing = evaluate_role_readiness("software-engineer", set(contract.required_capabilities))
    assert ready is False
    assert missing == ()


def test_content_creator_contract_requires_original_assets_and_verification():
    contract = get_role_execution_contract("content-creator")
    assert contract.implementation_state == "not_integrated"
    assert {"content.write", "media.create", "license.verify", "fact_check", "platform.export"}.issubset(
        set(contract.required_capabilities)
    )
    assert "asset_and_license_manifest" in contract.required_evidence


def test_readiness_fails_closed_when_tools_are_missing():
    ready, missing = evaluate_role_readiness("software-engineer", {"repository.read"})
    assert ready is False
    assert "repository.write" in missing
    assert "test.execute" in missing


def test_unknown_role_is_rejected():
    with pytest.raises(KeyError):
        get_role_execution_contract("fictional-super-agent")


def test_contract_catalog_is_unique():
    ids = [contract.role_id for contract in ROLE_EXECUTION_CONTRACTS]
    assert len(ids) == len(set(ids))
